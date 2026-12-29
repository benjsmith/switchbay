"""HTTP handlers for Live Preview daemon routes.

Handlers stay here so ``daemon.py`` only registers them. Unapproved
starts return 403 and never spawn a process.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from aiohttp import web

from . import (
    preview_approval, preview_detect, preview_errors, preview_manifest, protocol,
)
from .httpapi.sheets import _workspace_from_request
from .preview_labels import DEFAULT_PREVIEW_PORT, preview_label_for_workspace
from .preview_origin_auth import PreviewOriginAuthError, mint
from .preview_runtime import runtime_of
from .tailscale_identity import decide_identity, request_via_trusted_proxy
from .tailscale_serve import config_from_app, host_is_ui
from .preview_types import DEFAULT_LOG_TAIL_LINES

log = logging.getLogger("switchbay.preview_routes")


def register_preview_routes(app: web.Application) -> None:
    app.router.add_get("/api/preview/servers", handle_preview_servers)
    app.router.add_get("/api/preview/logs", handle_preview_logs)
    app.router.add_post("/api/preview/detect", handle_preview_detect)
    app.router.add_post("/api/preview/declare", handle_preview_declare)
    app.router.add_post("/api/preview/approve", handle_preview_approve)
    app.router.add_post("/api/preview/origin-token", handle_preview_origin_token)
    app.router.add_post("/api/preview/start", handle_preview_start)
    app.router.add_post("/api/preview/stop", handle_preview_stop)
    app.router.add_post("/api/preview/restart", handle_preview_restart)
    app.router.add_post("/api/preview/open", handle_preview_open)
    app.router.add_post("/api/preview/share", handle_preview_share)
    app.router.add_get("/api/preview/errors", handle_preview_errors)
    app.router.add_post("/api/preview/errors/toggle", handle_preview_errors_toggle)
    app.router.add_delete("/api/preview/errors", handle_preview_errors_clear)


async def handle_preview_servers(request: web.Request) -> web.Response:
    workspace = _workspace_from_request(request)
    if isinstance(workspace, web.Response):
        return workspace
    runtime = runtime_of(request.app)
    runtime.remember_workspace(workspace)
    loaded = preview_manifest.load_preview_manifest(workspace)
    servers = [
        runtime.snapshot_server(workspace, entry) for entry in loaded.servers
    ]
    remote = runtime.remote_catalog()
    return web.json_response({
        "workspace_label": runtime.remember_workspace(workspace),
        "preview_port": runtime.bound_port,
        "default_url": _default_url(runtime, workspace, loaded.default_server_id),
        "remote_default_url": _remote_default_url(
            runtime, workspace, loaded.default_server_id,
        ),
        "remote_ui_origin": remote["remote_ui_origin"],
        "remote_preview_origin": remote["remote_preview_origin"],
        "servers": servers,
        "tabs": list(loaded.tabs),
        "validation_issues": [issue.as_dict() for issue in loaded.issues],
    })


async def handle_preview_detect(request: web.Request) -> web.Response:
    body = await _json_body(request)
    if isinstance(body, web.Response):
        return body
    workspace = _workspace_from_request(request, body)
    if isinstance(workspace, web.Response):
        return workspace
    detected = preview_detect.detect_preview_setup(workspace)
    if detected is None:
        return web.json_response(None)
    return web.json_response(detected.as_dict())


async def handle_preview_declare(request: web.Request) -> web.Response:
    body = await _json_body(request)
    if isinstance(body, web.Response):
        return body
    workspace = _workspace_from_request(request, body)
    if isinstance(workspace, web.Response):
        return workspace
    declared: dict[str, Any] = {}
    try:
        server = body.get("server")
        tab = body.get("tab")
        if isinstance(server, dict):
            declared["server"] = preview_manifest.declare_preview_server(
                workspace, server, declared_by={"kind": "user"},
            )
        if isinstance(tab, dict):
            declared["tab"] = preview_manifest.declare_custom_tab(
                workspace, tab, declared_by={"kind": "user"},
            )
        if not declared:
            return web.json_response(
                {"error": "server or tab is required"}, status=400,
            )
    except preview_manifest.PreviewManifestError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    runtime_of(request.app).remember_workspace(workspace)
    return web.json_response({"ok": True, **declared})


async def handle_preview_approve(request: web.Request) -> web.Response:
    body = await _json_body(request)
    if isinstance(body, web.Response):
        return body
    workspace = _workspace_from_request(request, body)
    if isinstance(workspace, web.Response):
        return workspace
    hidden = _preview_hidden(workspace)
    if hidden is not None:
        return hidden
    server_id = str(body.get("server_id") or "").strip()
    decision = str(body.get("decision") or "").strip()
    runtime = runtime_of(request.app)
    entry = runtime.server_entry(workspace, server_id)
    if entry is None:
        return web.json_response({"error": "preview server not found"}, status=404)
    expected = str(body.get("expected_fingerprint") or "").strip()
    if not expected:
        return web.json_response(
            {"error": "expected_fingerprint required"}, status=400,
        )
    current = preview_approval.check_approval(workspace, entry)
    if expected != current.fingerprint:
        snapshot = runtime.snapshot_server(workspace, entry)
        return web.json_response(
            {
                "error": "preview command changed",
                "fingerprint": current.fingerprint,
                "needs_approval": True,
                "status": current.status,
                "changes": list(current.changes),
                "resolved_scripts": dict(current.resolved_scripts),
                "server": snapshot,
            },
            status=409,
        )
    try:
        result = preview_approval.record_approval(
            workspace, entry, decision, actor="user",  # type: ignore[arg-type]
        )
    except preview_approval.PreviewApprovalError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response({
        "ok": True,
        "server_id": entry["id"],
        **result.as_dict(),
        "server": runtime.snapshot_server(workspace, entry),
    })


def _preview_hidden(workspace: Path) -> web.Response | None:
    """Science and other profiles that hide Live Preview refuse start and approval."""
    from . import product_filter, product_resolve
    resolved = product_resolve.resolve(workspace)
    if "live-preview" in product_filter.hidden_tab_ids(resolved):
        return web.json_response(
            {"error": "Live Preview is hidden by this product profile."},
            status=403,
        )
    return None


def _request_is_remote_ui(request: web.Request) -> bool:
    cfg = config_from_app(request.app)
    return cfg is not None and host_is_ui(request.headers.get("Host"), cfg)


def _preview_actor(request: web.Request) -> str:
    """Tailnet login when the UI request is a trusted Serve request."""
    cfg = config_from_app(request.app)
    if cfg is None or not host_is_ui(request.headers.get("Host"), cfg):
        return "local"
    decision = decide_identity(
        request.headers,
        remote_request=True,
        via_trusted_proxy=request_via_trusted_proxy(request, cfg.trusted_proxy),
        allowed_users=cfg.allowed_users,
    )
    if decision.kind == "trusted" and decision.login:
        return decision.login
    return "local"


async def handle_preview_origin_token(request: web.Request) -> web.Response:
    """Mint a short-lived token bound to one preview origin and workspace.

    The daemon origin guard is the local session. The actor is ``local``
    when the request carries no authenticated identity. A preview
    session cookie is rejected by daemon middleware before this runs.
    """
    body = await _json_body(request)
    if isinstance(body, web.Response):
        return body
    workspace = _workspace_from_request(request, body)
    if isinstance(workspace, web.Response):
        return workspace
    origin = str(body.get("origin") or "").strip()
    shared_origins: tuple[str, ...] = ()
    try:
        remote_origin = runtime_of(request.app).remote_catalog().get(
            "remote_preview_origin",
        )
    except RuntimeError:
        remote_origin = None
    if isinstance(remote_origin, str) and remote_origin:
        shared_origins = (remote_origin,)
    if not origin:
        if shared_origins and _request_is_remote_ui(request):
            origin = shared_origins[0]
        else:
            port = DEFAULT_PREVIEW_PORT
            try:
                port = runtime_of(request.app).bound_port
            except RuntimeError:
                port = DEFAULT_PREVIEW_PORT
            label = preview_label_for_workspace(workspace)
            origin = f"http://{label}.localhost:{port}"
    path = str(body.get("path") or "/")
    ttl_raw = body.get("ttl_seconds")
    ttl: int | None
    if ttl_raw is None:
        ttl = None
    else:
        try:
            ttl = int(ttl_raw)
        except (TypeError, ValueError):
            return web.json_response({"error": "ttl_seconds must be an integer"}, status=400)
    try:
        minted = mint(
            workspace=workspace,
            origin=origin,
            actor=_preview_actor(request),
            path=path,
            ttl_seconds=ttl,
            shared_origins=shared_origins,
        )
    except PreviewOriginAuthError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response({"ok": True, **minted.as_dict()})


async def handle_preview_start(request: web.Request) -> web.Response:
    return await _start_or_restart(request, restart=False)


async def handle_preview_restart(request: web.Request) -> web.Response:
    return await _start_or_restart(request, restart=True)


async def handle_preview_stop(request: web.Request) -> web.Response:
    body = await _json_body(request)
    if isinstance(body, web.Response):
        return body
    workspace = _workspace_from_request(request, body)
    if isinstance(workspace, web.Response):
        return workspace
    runtime = runtime_of(request.app)
    entry = runtime.server_entry(workspace, str(body.get("server_id") or "") or None)
    if entry is None:
        return web.json_response({"error": "preview server not found"}, status=404)
    snapshot = await runtime.stop_server(workspace, entry)
    return web.json_response({"ok": True, "server": snapshot})


async def handle_preview_open(request: web.Request) -> web.Response:
    body = await _json_body(request)
    if isinstance(body, web.Response):
        return body
    workspace = _workspace_from_request(request, body)
    if isinstance(workspace, web.Response):
        return workspace
    runtime = runtime_of(request.app)
    server_id = str(body.get("server_id") or "").strip() or None
    entry = runtime.server_entry(workspace, server_id)
    payload = {
        "type": "preview_open",
        "workspace": str(workspace),
        "server_id": None if entry is None else entry["id"],
    }
    from .httpapi.events import _broadcast
    await _broadcast(request.app, protocol.custom(payload))
    return web.json_response({"ok": True, **payload})


async def handle_preview_logs(request: web.Request) -> web.Response:
    workspace = _workspace_from_request(request)
    if isinstance(workspace, web.Response):
        return workspace
    server_id = str(request.query.get("server_id") or "").strip()
    if not server_id:
        runtime = runtime_of(request.app)
        entry = runtime.server_entry(workspace, None)
        if entry is None:
            return web.json_response({"error": "server_id required"}, status=400)
        server_id = str(entry["id"])
    try:
        lines = int(request.query.get("lines") or DEFAULT_LOG_TAIL_LINES)
    except ValueError:
        lines = DEFAULT_LOG_TAIL_LINES
    text = runtime_of(request.app).log_tail(workspace, server_id, lines=lines)
    return web.json_response({
        "workspace": str(workspace),
        "server_id": server_id,
        "lines": lines,
        "log": text,
    })


async def handle_preview_share(request: web.Request) -> web.Response:
    body = await _json_body(request)
    if isinstance(body, web.Response):
        return body
    workspace = _workspace_from_request(request, body)
    if isinstance(workspace, web.Response):
        return workspace
    try:
        path = preview_manifest.share_preview_manifest_with_team(workspace)
    except preview_manifest.PreviewManifestError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response({"ok": True, "path": str(path)})


async def _start_or_restart(
    request: web.Request, *, restart: bool,
) -> web.Response:
    body = await _json_body(request)
    if isinstance(body, web.Response):
        return body
    workspace = _workspace_from_request(request, body)
    if isinstance(workspace, web.Response):
        return workspace
    hidden = _preview_hidden(workspace)
    if hidden is not None:
        return hidden
    runtime = runtime_of(request.app)
    runtime.remember_workspace(workspace)
    if not runtime._started:
        await runtime.start(request.app)
    entry = runtime.server_entry(
        workspace, str(body.get("server_id") or "") or None,
    )
    if entry is None:
        return web.json_response({"error": "preview server not found"}, status=404)
    approval = preview_approval.check_approval(workspace, entry)
    if approval.status in {"needs_approval", "denied"}:
        if approval.status == "denied":
            from . import preview_audit
            preview_audit.record_server_event(
                workspace,
                entry,
                "denied",
                actor="local",
                policy_decision=approval.policy_decision,
                reason=approval.reason,
            )
        snapshot = runtime.snapshot_server(workspace, entry)
        return web.json_response(
            {
                "needs_approval": True,
                "status": approval.status,
                "changes": list(approval.changes),
                "resolved_scripts": dict(approval.resolved_scripts),
                "fingerprint": approval.fingerprint,
                "policy_decision": approval.policy_decision,
                "reason": approval.reason,
                "server": snapshot,
            },
            status=403,
        )
    try:
        if restart:
            snapshot = await runtime.restart_server(workspace, entry)
        else:
            snapshot = await runtime.start_server(workspace, entry)
    except Exception as exc:  # noqa: BLE001
        log.exception("preview %s failed", "restart" if restart else "start")
        snapshot = runtime.snapshot_server(workspace, entry)
        return web.json_response(
            {"error": str(exc), "server": snapshot}, status=500,
        )
    return web.json_response({"ok": True, "server": snapshot})


async def _json_body(request: web.Request) -> dict[str, Any] | web.Response:
    if request.can_read_body:
        try:
            body = await request.json()
        except json.JSONDecodeError:
            return web.json_response({"error": "invalid json"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "invalid json"}, status=400)
        return body
    return {}


async def handle_preview_errors(request: web.Request) -> web.Response:
    workspace = _workspace_from_request(request)
    if isinstance(workspace, web.Response):
        return workspace
    kind = str(request.query.get("kind") or "").strip() or None
    try:
        limit = int(request.query.get("limit") or 50)
    except ValueError:
        limit = 50
    listed = preview_errors.list_preview_errors(workspace, limit=limit, kind=kind)
    errors = [
        preview_errors.public_preview_error(row)
        for row in listed.get("errors") or []
        if isinstance(row, dict)
    ]
    return web.json_response({
        "enabled": preview_errors.is_error_bridge_enabled(workspace),
        "errors": errors,
        "limit": listed.get("limit"),
        "kind": listed.get("kind"),
        "count": len(errors),
    })


async def handle_preview_errors_toggle(request: web.Request) -> web.Response:
    body = await _json_body(request)
    if isinstance(body, web.Response):
        return body
    workspace = _workspace_from_request(request, body)
    if isinstance(workspace, web.Response):
        return workspace
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        return web.json_response({"error": "enabled must be a boolean"}, status=400)
    preview_errors.set_error_bridge_enabled(workspace, enabled)
    return web.json_response({
        "ok": True,
        "enabled": preview_errors.is_error_bridge_enabled(workspace),
    })


async def handle_preview_errors_clear(request: web.Request) -> web.Response:
    workspace = _workspace_from_request(request)
    if isinstance(workspace, web.Response):
        return workspace
    preview_errors.clear_preview_errors(workspace)
    return web.json_response({"ok": True, "count": 0})


def _default_url(runtime: Any, workspace: Path, default_id: str | None) -> str | None:
    entry = _default_entry(runtime, workspace, default_id)
    if entry is None:
        return None
    return runtime.public_url(workspace, entry)


def _remote_default_url(
    runtime: Any, workspace: Path, default_id: str | None,
) -> str | None:
    entry = _default_entry(runtime, workspace, default_id)
    if entry is None:
        return None
    return runtime.remote_public_url(workspace, entry)


def _default_entry(
    runtime: Any, workspace: Path, default_id: str | None,
) -> dict[str, Any] | None:
    if not default_id:
        return None
    return runtime.server_entry(workspace, default_id)
