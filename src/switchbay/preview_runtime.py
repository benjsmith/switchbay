"""Daemon-owned Live Preview runtime: supervisor, proxy, and resolver.

The Switchbay daemon stays on :8765. This module starts the isolated
preview listener, maps workspace labels onto declared servers, and
registers loopback upstreams after a server is approved and started.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from aiohttp import web

from . import preview_approval, preview_manifest, workspaces
from .preview_labels import (
    DEFAULT_DAEMON_PORT,
    DEFAULT_PREVIEW_PORT,
    DEFAULT_SERVER_ID,
    companion_preview_url,
    default_preview_url,
    preview_label_for_workspace,
)
from .preview_logs import read_log_tail
from .preview_manifest import resolve_inside_workspace
from .preview_proxy import PreviewProxy, PreviewProxyConfig, StaticPreviewServer
from .preview_proxy_types import CONFIG_KEY, PreviewTarget
from .preview_supervisor import PreviewSupervisor
from .preview_types import PreviewServerSpec, ServerState, workspace_key_for
from .tailscale_serve import TailscaleServeConfig

log = logging.getLogger("switchbay.preview_runtime")

PREVIEW_RUNTIME_KEY = "preview_runtime"
PREVIEW_PORT_ENV = "SWITCHBAY_PREVIEW_PORT"


def configured_preview_port() -> int:
    """Preview listener port from ``SWITCHBAY_PREVIEW_PORT`` or 8769."""
    raw = (os.environ.get(PREVIEW_PORT_ENV) or "").strip()
    if not raw:
        return DEFAULT_PREVIEW_PORT
    try:
        port = int(raw)
    except ValueError:
        return DEFAULT_PREVIEW_PORT
    if port < 0 or port > 65535:
        return DEFAULT_PREVIEW_PORT
    return port


def runtime_of(app: web.Application) -> PreviewRuntime:
    runtime = app.get(PREVIEW_RUNTIME_KEY)
    if not isinstance(runtime, PreviewRuntime):
        raise RuntimeError("preview runtime is not attached")
    return runtime


class LivePreviewResolver:
    """Resolve ``<label>.localhost`` requests onto daemon preview state."""

    def __init__(self, runtime: PreviewRuntime) -> None:
        self.runtime = runtime

    def workspace_known(self, workspace_label: str) -> bool:
        return self.runtime.workspace_for_label(workspace_label) is not None

    def resolve(self, workspace_label: str, server_id: str) -> PreviewTarget | None:
        workspace = self.runtime.workspace_for_label(workspace_label)
        if workspace is None:
            return None
        entry = self.runtime.entry_for_route(workspace, server_id)
        if entry is None:
            return None
        return self.runtime.target_for(workspace, entry)


class PreviewRuntime:
    """Supervisor + proxy + static servers for one daemon process."""

    def __init__(
        self,
        *,
        preview_port: int | None = None,
        daemon_port: int = DEFAULT_DAEMON_PORT,
        tailscale: TailscaleServeConfig | None = None,
    ) -> None:
        self.preview_port = (
            configured_preview_port() if preview_port is None else int(preview_port)
        )
        self.daemon_port = int(daemon_port)
        self.tailscale = tailscale if _active_tailscale(tailscale) else None
        self.supervisor = PreviewSupervisor()
        self.resolver = LivePreviewResolver(self)
        self._workspaces: dict[str, Path] = {}
        self.proxy = PreviewProxy(
            self.resolver,
            self._proxy_config(),
        )
        self._static: dict[tuple[str, str], StaticPreviewServer] = {}
        self._static_state: dict[tuple[str, str], str] = {}
        self._static_error: dict[tuple[str, str], str] = {}
        self._started = False

    @property
    def bound_port(self) -> int:
        if self.proxy.bound_port:
            return int(self.proxy.bound_port)
        return self.preview_port or DEFAULT_PREVIEW_PORT

    def _proxy_config(self) -> PreviewProxyConfig:
        ts = self.tailscale if _active_tailscale(self.tailscale) else None
        return PreviewProxyConfig(
            port=self.preview_port,
            daemon_port=self.daemon_port,
            workspace_lookup=self.workspace_for_label,
            remote_path_hosts=(ts.magic_dns_host,) if ts is not None else (),
            remote_path_port=ts.preview_serve_port if ts is not None else 0,
            remote_preview_origins=(ts.preview_origin,) if ts is not None else (),
            remote_switchbay_origins=(ts.ui_origin,) if ts is not None else (),
            trusted_proxy=ts.trusted_proxy if ts is not None else None,
            allowed_tailscale_users=ts.allowed_users if ts is not None else (),
        )

    def remember_workspace(self, workspace: Path) -> str:
        resolved = Path(workspace).expanduser()
        try:
            resolved = resolved.resolve()
        except OSError:
            pass
        label = preview_label_for_workspace(resolved)
        self._workspaces[label] = resolved
        return label

    def workspace_for_label(self, label: str) -> Path | None:
        found = self._workspaces.get(label)
        if found is not None:
            return found
        for candidate in self._candidate_workspaces():
            if preview_label_for_workspace(candidate) == label:
                self.remember_workspace(candidate)
                return self._workspaces.get(label)
        return None

    def entry_for_route(
        self, workspace: Path, server_id: str,
    ) -> dict[str, Any] | None:
        loaded = preview_manifest.load_preview_manifest(workspace)
        wanted = server_id
        if server_id == DEFAULT_SERVER_ID:
            wanted = loaded.default_server_id or ""
            if not wanted:
                return None
        for row in loaded.servers:
            if row.get("id") == wanted:
                return row
        return None

    def server_entry(
        self, workspace: Path, server_id: str | None,
    ) -> dict[str, Any] | None:
        loaded = preview_manifest.load_preview_manifest(workspace)
        wanted = (server_id or "").strip() or (loaded.default_server_id or "")
        if not wanted:
            return None
        for row in loaded.servers:
            if row.get("id") == wanted:
                return row
        return None

    def _is_default_server(self, workspace: Path, entry: dict[str, Any]) -> bool:
        if entry.get("default") is True:
            return True
        loaded = preview_manifest.load_preview_manifest(workspace)
        return loaded.default_server_id == entry.get("id")

    def public_url(self, workspace: Path, entry: dict[str, Any]) -> str:
        port = self.bound_port
        if self._is_default_server(workspace, entry):
            return default_preview_url(workspace, port=port)
        return companion_preview_url(workspace, str(entry["id"]), port=port)

    def remote_public_url(self, workspace: Path, entry: dict[str, Any]) -> str | None:
        ts = self.tailscale if _active_tailscale(self.tailscale) else None
        if ts is None:
            return None
        label = preview_label_for_workspace(workspace)
        server_id = None if self._is_default_server(workspace, entry) else str(entry["id"])
        return ts.preview_url(label, server_id)

    def remote_catalog(self) -> dict[str, str | None]:
        ts = self.tailscale if _active_tailscale(self.tailscale) else None
        if ts is None:
            return {"remote_ui_origin": None, "remote_preview_origin": None}
        return {
            "remote_ui_origin": ts.ui_origin,
            "remote_preview_origin": ts.preview_origin,
        }

    def target_for(
        self, workspace: Path, entry: dict[str, Any],
    ) -> PreviewTarget:
        state, upstream, error = self._live_state(workspace, entry)
        policy = None
        raw_policy = entry.get("permissions_policy")
        if isinstance(raw_policy, dict) and raw_policy:
            policy = "; ".join(f"{k}={v}" for k, v in raw_policy.items())
        mapped = state if state in {
            "running", "stopped", "starting", "failed", "not_approved",
        } else "stopped"
        return PreviewTarget(
            upstream_url=upstream if mapped == "running" else None,
            state=mapped,  # type: ignore[arg-type]
            permissions_policy=policy,
        )

    def snapshot_server(
        self, workspace: Path, entry: dict[str, Any],
    ) -> dict[str, Any]:
        approval = preview_approval.check_approval(workspace, entry)
        state, _upstream, error = self._live_state(workspace, entry)
        log_tail = self._log_tail(workspace, entry)
        loaded = preview_manifest.load_preview_manifest(workspace)
        is_default = (
            entry.get("default") is True
            or loaded.default_server_id == entry.get("id")
        )
        ui_state = state
        if approval.status != "approved" and state in {"stopped", "failed"}:
            ui_state = "not_approved"
        return {
            "id": entry["id"],
            "title": entry.get("title") or entry["id"],
            "url": self.public_url(workspace, entry),
            "remote_url": self.remote_public_url(workspace, entry),
            "default": bool(is_default),
            "state": ui_state,
            "approval_status": approval.status,
            "approval_changes": list(approval.changes),
            "resolved_scripts": dict(approval.resolved_scripts),
            "declared_by": entry.get("declared_by") or {"kind": "user"},
            "error": error,
            "log_tail": log_tail,
            "command": list(entry.get("command") or []),
            "cwd": entry.get("cwd") or ".",
            "env": dict(entry.get("env") or {}),
            "env_files": list(entry.get("env_files") or []),
            "static_dir": entry.get("static_dir"),
            "ready_path": entry.get("ready_path") or "/",
            "permissions_policy": dict(entry.get("permissions_policy") or {}),
            "resolvable": approval.resolvable,
            "allow_always_permitted": approval.allow_always_permitted,
            "fingerprint": approval.fingerprint,
            "policy_decision": approval.policy_decision,
            "policy_reason": approval.reason,
        }

    async def start(self, app: web.Application | None = None) -> int:
        if self._started:
            return self.bound_port
        if app is not None:
            ts = app.get("tailscale_serve")
            if _active_tailscale(ts):
                self.tailscale = ts
            daemon_port = app.get("daemon_port")
            if isinstance(daemon_port, int) and daemon_port > 0:
                self.daemon_port = daemon_port
            self.proxy.config = self._proxy_config()
            self.proxy.app[CONFIG_KEY] = self.proxy.config
            workspace = app.get("workspace")
            if workspace is not None:
                self.remember_workspace(Path(workspace))
                self.supervisor.set_active_workspace(workspace)
        await self.supervisor.reap_orphaned_servers()
        port = await self.proxy.start()
        self.preview_port = port
        self._started = True
        if app is not None:
            app["preview_port"] = port
        log.info("preview runtime listening on 127.0.0.1:%s", port)
        return port

    async def stop(self) -> None:
        await self._stop_all_static()
        await self.supervisor.stop_all()
        if self._started:
            await self.proxy.stop()
            self._started = False

    def set_active_workspace(self, workspace: Path | str) -> None:
        self.remember_workspace(Path(workspace))
        self.supervisor.set_active_workspace(workspace)
        try:
            loaded = preview_manifest.load_preview_manifest(Path(workspace))
            self.supervisor.idle_timeout_minutes = float(loaded.idle_timeout_minutes)
        except Exception:  # noqa: BLE001
            log.exception("preview idle timeout refresh failed")

    async def start_server(
        self, workspace: Path, entry: dict[str, Any], *, record: bool = True,
    ) -> dict[str, Any]:
        self.remember_workspace(workspace)
        if record:
            self._audit_lifecycle(workspace, entry, "started")
        if entry.get("static_dir") and not entry.get("command"):
            await self._start_static(workspace, entry)
        else:
            spec = self._spec_for(workspace, entry)
            await self.supervisor.start(workspace, spec)
        if preview_approval.check_approval(workspace, entry).status == "approved":
            preview_approval.consume_once_approval(workspace, entry)
        self.remember_workspace(workspace)
        return self.snapshot_server(workspace, entry)

    async def stop_server(
        self, workspace: Path, entry: dict[str, Any], *, record: bool = True,
    ) -> dict[str, Any]:
        key = (workspace_key_for(workspace), str(entry["id"]))
        static = self._static.get(key)
        if record and static is not None:
            try:
                self._audit_lifecycle(workspace, entry, "stopped")
            except Exception:  # noqa: BLE001 — a stop must still proceed
                log.exception("static preview stop audit failed for %s", entry.get("id"))
        static = self._static.pop(key, None)
        if static is not None:
            await static.stop()
            self._static_state[key] = "stopped"
            self._static_error.pop(key, None)
        else:
            await self.supervisor.stop(workspace, str(entry["id"]))
        self.remember_workspace(workspace)
        return self.snapshot_server(workspace, entry)

    async def restart_server(
        self, workspace: Path, entry: dict[str, Any],
    ) -> dict[str, Any]:
        self._audit_lifecycle(workspace, entry, "restarted")
        server_id = str(entry["id"])
        self.supervisor.suppress_stop_audit(workspace, server_id)
        try:
            await self.stop_server(workspace, entry, record=False)
            return await self.start_server(workspace, entry, record=False)
        finally:
            self.supervisor.clear_stop_audit_suppression(workspace, server_id)

    def _audit_lifecycle(
        self, workspace: Path, entry: dict[str, Any], event: str,
    ) -> None:
        from . import preview_audit
        approval = preview_approval.check_approval(workspace, entry)
        preview_audit.record_server_event(
            workspace,
            entry,
            event,
            actor="local",
            policy_decision=approval.policy_decision,
            reason=approval.reason,
        )

    def log_tail(
        self, workspace: Path, server_id: str, lines: int = 200,
    ) -> str:
        return read_log_tail(workspace, server_id, lines=lines)

    def _spec_for(
        self, workspace: Path, entry: dict[str, Any],
    ) -> PreviewServerSpec:
        loaded = preview_manifest.load_preview_manifest(workspace)
        default = (
            entry.get("default") is True
            or loaded.default_server_id == entry.get("id")
        )
        payload = dict(entry)
        payload["default"] = default
        payload["argv"] = list(entry.get("command") or [])
        return PreviewServerSpec.from_mapping(payload)

    def _live_state(
        self, workspace: Path, entry: dict[str, Any],
    ) -> tuple[str, str | None, str | None]:
        approval = preview_approval.check_approval(workspace, entry)
        key = (workspace_key_for(workspace), str(entry["id"]))
        if entry.get("static_dir") and not entry.get("command"):
            state = self._static_state.get(key, "stopped")
            static = self._static.get(key)
            upstream = None
            if static is not None and static.bound_port:
                upstream = static.origin
            error = self._static_error.get(key)
            if approval.status != "approved" and state != "running":
                return "not_approved", None, error
            return state, upstream, error
        status = self.supervisor.status(workspace, str(entry["id"]))
        state = status.state.value if isinstance(status.state, ServerState) else str(status.state)
        if state == "stopping":
            state = "starting"
        upstream = None
        if status.port:
            upstream = f"http://127.0.0.1:{status.port}"
        if approval.status != "approved" and state in {"stopped", "failed"}:
            return "not_approved", None, status.error
        return state, upstream, status.error

    def _log_tail(self, workspace: Path, entry: dict[str, Any]) -> str | None:
        if entry.get("static_dir") and not entry.get("command"):
            return None
        status = self.supervisor.status(workspace, str(entry["id"]))
        if status.log_tail:
            return status.log_tail
        tail = read_log_tail(workspace, str(entry["id"]))
        return tail or None

    async def _start_static(
        self, workspace: Path, entry: dict[str, Any],
    ) -> None:
        key = (workspace_key_for(workspace), str(entry["id"]))
        existing = self._static.get(key)
        if existing is not None and existing.bound_port:
            self._static_state[key] = "running"
            return
        root = resolve_inside_workspace(
            workspace, str(entry.get("static_dir") or "."), allow_root=True,
        )
        server = StaticPreviewServer(root)
        self._static_state[key] = "starting"
        try:
            await server.start()
        except Exception as exc:
            self._static_state[key] = "failed"
            self._static_error[key] = str(exc)
            raise
        self._static[key] = server
        self._static_state[key] = "running"
        self._static_error.pop(key, None)

    async def _stop_all_static(self) -> None:
        items = list(self._static.items())
        self._static.clear()
        for key, server in items:
            workspace = self._workspace_for_key(key[0])
            if workspace is not None:
                entry = self.server_entry(workspace, key[1])
                if entry is not None:
                    try:
                        self._audit_lifecycle(workspace, entry, "stopped")
                    except Exception:  # noqa: BLE001 — shutdown must still stop
                        log.exception("static preview stop audit failed for %s", key)
            try:
                await server.stop()
            except Exception:  # noqa: BLE001
                log.exception("static preview stop failed for %s", key)
            self._static_state[key] = "stopped"

    def _workspace_for_key(self, key: str) -> Path | None:
        for path in list(self._workspaces.values()):
            if workspace_key_for(path) == key:
                return path
        return None

    def _candidate_workspaces(self) -> list[Path]:
        out: list[Path] = []
        seen: set[str] = set()
        try:
            registry = workspaces.load()
        except Exception:  # noqa: BLE001
            registry = {}
        for raw in list(registry.get("paths") or []) + [registry.get("active")]:
            if not raw:
                continue
            try:
                path = Path(str(raw)).expanduser().resolve()
            except OSError:
                continue
            key = str(path)
            if key in seen or not path.is_dir():
                continue
            seen.add(key)
            out.append(path)
        for path in self._workspaces.values():
            key = str(path)
            if key not in seen:
                seen.add(key)
                out.append(path)
        return out


def _active_tailscale(value: object) -> TailscaleServeConfig | None:
    if isinstance(value, TailscaleServeConfig) and value.active:
        return value
    return None


def attach_preview_runtime(
    app: web.Application,
    *,
    preview_port: int | None = None,
    tailscale: TailscaleServeConfig | None = None,
) -> PreviewRuntime:
    runtime = PreviewRuntime(preview_port=preview_port, tailscale=tailscale)
    app[PREVIEW_RUNTIME_KEY] = runtime
    app["preview_port"] = runtime.preview_port or DEFAULT_PREVIEW_PORT
    workspace = app.get("workspace")
    if workspace is not None:
        runtime.remember_workspace(Path(workspace))
    return runtime
