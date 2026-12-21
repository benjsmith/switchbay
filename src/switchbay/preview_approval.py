"""Exact-command approval for Live Preview servers.

Approvals live strictly outside the workspace:

    statedir.workspace_state_dir(workspace) / "preview" / "approvals.json"

A cloned repository or a checked-in team manifest therefore cannot
approve its own commands. The fingerprint is the exact argv template
(``{port}`` and ``{base_path}`` kept verbatim — never a prefix match),
the resolved cwd, explicit env keys and values, sha256 of every
referenced env file, permissions-policy overrides, and namespaced
script hashes from ``preview_scripts``.

Resolvable commands are limited to:

  * a static-server entry (``static_dir`` set, no argv);
  * a recognized runner whose scripts/files were hashed
    (npm/pnpm/yarn/bun package scripts, make targets,
    ``node`` / ``python`` / ``python3`` / ``python3.x`` / ``bash`` / ``sh``
    files, or an executable path that resolves inside the workspace).

Any other binary (``npx``, ``vite``, ``deno``, …) is unresolvable.
If a script cannot be resolved, ``allow_always`` is refused; the user
may still ``allow_once``.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from . import atomicio, preview_lock, preview_manifest, preview_scripts, statedir

ApprovalStatus = Literal["approved", "needs_approval", "denied"]
ApprovalDecisionName = Literal["allow_once", "allow_always", "deny"]


class PreviewApprovalError(ValueError):
    """Raised when an approval decision cannot be recorded."""


@dataclass
class ApprovalDecision:
    """Result of ``check_approval`` for one declared server."""

    status: ApprovalStatus
    changes: list[str] = field(default_factory=list)
    resolved_scripts: dict[str, str] = field(default_factory=dict)
    resolvable: bool = True
    fingerprint: str = ""
    policy_decision: str | None = None
    reason: str | None = None

    @property
    def allow_always_permitted(self) -> bool:
        return self.resolvable

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "changes": list(self.changes),
            "resolved_scripts": dict(self.resolved_scripts),
            "resolvable": self.resolvable,
            "fingerprint": self.fingerprint,
            "allow_always_permitted": self.resolvable,
            "policy_decision": self.policy_decision,
            "reason": self.reason,
        }


@dataclass
class ResolvedCommand:
    """Fingerprint inputs derived from a server entry."""

    argv: list[str]
    cwd: str
    env: dict[str, str]
    env_files: list[dict[str, str]]
    permissions_policy: dict[str, str]
    static_dir: str | None
    script_hashes: dict[str, str]
    resolved_scripts: dict[str, str]
    resolvable: bool
    fingerprint: str


def approvals_path(workspace: Path) -> Path:
    """Machine-local approval store, outside the workspace tree."""
    return statedir.workspace_state_dir(workspace) / "preview" / "approvals.json"


def resolve_command(workspace: Path, server_entry: dict[str, Any]) -> ResolvedCommand:
    """Build the exact-command fingerprint inputs for ``server_entry``."""
    workspace = Path(workspace)
    argv = _argv_of(server_entry)
    cwd_raw = str(server_entry.get("cwd") or ".")
    try:
        cwd_path = preview_manifest.resolve_inside_workspace(
            workspace, cwd_raw, allow_root=True,
        )
    except preview_manifest.PreviewManifestError as exc:
        raise PreviewApprovalError(str(exc)) from exc
    env = _str_map(server_entry.get("env") or {}, "env")
    env_files = _hash_env_files(workspace, server_entry.get("env_files") or [])
    policy = _str_map(server_entry.get("permissions_policy") or {}, "permissions_policy")
    static_dir = server_entry.get("static_dir")
    static_text = str(static_dir) if isinstance(static_dir, str) and static_dir else None

    resolved_scripts: dict[str, str] = {}
    script_hashes: dict[str, str] = {}
    if argv:
        nested = preview_scripts.resolve_argv_scripts(workspace, cwd_path, argv)
        script_hashes = dict(nested.hashes)
        resolved_scripts = dict(nested.display)
        resolvable = nested.resolvable
    elif static_text:
        resolvable = True
    else:
        resolvable = False

    payload = {
        "argv": argv,
        "cwd": str(cwd_path),
        "env": env,
        "env_files": env_files,
        "permissions_policy": policy,
        "static_dir": static_text,
        "script_hashes": script_hashes,
        "resolvable": resolvable,
    }
    fingerprint = _sha256_json(payload)
    return ResolvedCommand(
        argv=argv,
        cwd=str(cwd_path),
        env=env,
        env_files=env_files,
        permissions_policy=policy,
        static_dir=static_text,
        script_hashes=script_hashes,
        resolved_scripts=resolved_scripts,
        resolvable=resolvable,
        fingerprint=fingerprint,
    )


def check_approval(workspace: Path, server_entry: dict[str, Any]) -> ApprovalDecision:
    """Return approved / needs_approval / denied for this exact command."""
    workspace = Path(workspace)
    resolved = resolve_command(workspace, server_entry)
    server_id = str(server_entry.get("id") or "").strip()
    store = _read_store(workspace)
    record = _mapping(store.get("servers"), server_id)
    once = _mapping(store.get("once"), server_id)

    changes: list[str] = []
    status: ApprovalStatus = "needs_approval"
    local_decision: str | None = None

    if once and once.get("fingerprint") == resolved.fingerprint and not once.get("consumed"):
        status = "approved"
        local_decision = "user_allow_once"
    elif record:
        previous_fp = str(record.get("fingerprint") or "")
        previous_decision = str(record.get("decision") or "")
        if previous_fp == resolved.fingerprint:
            if previous_decision == "deny":
                status = "denied"
                local_decision = "user_deny"
            elif previous_decision == "allow_always":
                status = "approved"
                local_decision = "user_allow_always"
        else:
            changes = _diff_snapshots(record.get("snapshot") or {}, resolved)
    local = ApprovalDecision(
        status=status,
        changes=changes,
        resolved_scripts=dict(resolved.resolved_scripts),
        resolvable=resolved.resolvable,
        fingerprint=resolved.fingerprint,
    )
    from . import preview_policy
    return preview_policy.apply_org_policy(
        workspace, resolved, local, local_decision=local_decision,
    )


def record_approval(
    workspace: Path,
    server_entry: dict[str, Any],
    decision: ApprovalDecisionName,
    *,
    actor: str = "user",
) -> ApprovalDecision:
    """Persist allow_once, allow_always, or deny for this exact command."""
    if decision not in ("allow_once", "allow_always", "deny"):
        raise PreviewApprovalError(
            "decision must be allow_once, allow_always, or deny",
        )
    workspace = Path(workspace)
    resolved = resolve_command(workspace, server_entry)
    if decision == "allow_always" and not resolved.resolvable:
        raise PreviewApprovalError(
            "allow_always is refused because the command script cannot be resolved",
        )
    server_id = str(server_entry.get("id") or "").strip()
    if not server_id:
        raise PreviewApprovalError("server entry requires an id")

    snapshot = _snapshot_of(resolved)
    from . import preview_audit
    event = "denied" if decision == "deny" else "approved"
    policy_decision = {
        "allow_once": "user_allow_once",
        "allow_always": "user_allow_always",
        "deny": "user_deny",
    }[decision]
    preview_audit.record_server_event(
        workspace,
        server_entry,
        event,
        actor="local",
        policy_decision=policy_decision,
        reason=policy_decision,
    )
    with preview_lock.lock_for(workspace):
        store = _read_store(workspace)
        servers = store.setdefault("servers", {})
        once_map = store.setdefault("once", {})
        now = time.time()
        if decision == "allow_once":
            once_map[server_id] = {
                "fingerprint": resolved.fingerprint,
                "token": uuid.uuid4().hex,
                "consumed": False,
                "actor": actor,
                "recorded_at": now,
                "snapshot": snapshot,
            }
        elif decision == "allow_always":
            servers[server_id] = {
                "fingerprint": resolved.fingerprint,
                "decision": "allow_always",
                "actor": actor,
                "recorded_at": now,
                "snapshot": snapshot,
            }
            once_map.pop(server_id, None)
        else:
            servers[server_id] = {
                "fingerprint": resolved.fingerprint,
                "decision": "deny",
                "actor": actor,
                "recorded_at": now,
                "snapshot": snapshot,
            }
            once_map.pop(server_id, None)
        _write_store(workspace, store)
    return check_approval(workspace, server_entry)


def consume_once_approval(workspace: Path, server_entry: dict[str, Any]) -> bool:
    """Consume a pending allow_once token. True if a matching token was used."""
    workspace = Path(workspace)
    resolved = resolve_command(workspace, server_entry)
    server_id = str(server_entry.get("id") or "").strip()
    with preview_lock.lock_for(workspace):
        store = _read_store(workspace)
        once = _mapping(store.get("once"), server_id)
        if not once or once.get("consumed"):
            return False
        if once.get("fingerprint") != resolved.fingerprint:
            return False
        once["consumed"] = True
        store.setdefault("once", {})[server_id] = once
        _write_store(workspace, store)
        return True


def _argv_of(server_entry: dict[str, Any]) -> list[str]:
    raw = server_entry.get("command")
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(part, str) for part in raw):
        raise PreviewApprovalError("command must be a list of strings")
    return list(raw)


def _str_map(raw: Any, field_name: str) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise PreviewApprovalError(f"{field_name} must be an object of strings")
    out: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise PreviewApprovalError(f"{field_name} must be an object of strings")
        out[key] = value
    return dict(sorted(out.items()))


def _hash_env_files(workspace: Path, raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        raise PreviewApprovalError("env_files must be a list of paths")
    out: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise PreviewApprovalError("env_files must be a list of paths")
        rel = item.strip()
        try:
            path = preview_manifest.resolve_inside_workspace(
                workspace, rel, allow_root=False,
            )
        except preview_manifest.PreviewManifestError as exc:
            raise PreviewApprovalError(str(exc)) from exc
        digest = _hash_file_or_missing(path)
        out.append({"path": rel, "sha256": digest})
    return out


def _hash_file_or_missing(path: Path) -> str:
    if not path.is_file():
        return "missing"
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise PreviewApprovalError(f"cannot read {path}: {exc}") from exc
    return hashlib.sha256(data).hexdigest()


def _sha256_json(payload: Any) -> str:
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _snapshot_of(resolved: ResolvedCommand) -> dict[str, Any]:
    return {
        "argv": list(resolved.argv),
        "cwd": resolved.cwd,
        "env": dict(resolved.env),
        "env_files": list(resolved.env_files),
        "permissions_policy": dict(resolved.permissions_policy),
        "static_dir": resolved.static_dir,
        "script_hashes": dict(resolved.script_hashes),
        "resolvable": resolved.resolvable,
    }


def _diff_snapshots(previous: dict[str, Any], current: ResolvedCommand) -> list[str]:
    changes: list[str] = []
    if list(previous.get("argv") or []) != list(current.argv):
        changes.append("argv changed")
    if str(previous.get("cwd") or "") != current.cwd:
        changes.append("cwd changed")
    if dict(previous.get("env") or {}) != dict(current.env):
        changes.append("env changed")
    prev_files = {
        str(row.get("path")): str(row.get("sha256"))
        for row in (previous.get("env_files") or [])
        if isinstance(row, dict)
    }
    curr_files = {row["path"]: row["sha256"] for row in current.env_files}
    for path in sorted(set(prev_files) | set(curr_files)):
        if prev_files.get(path) != curr_files.get(path):
            changes.append(f"env file '{path}' changed")
    if dict(previous.get("permissions_policy") or {}) != dict(current.permissions_policy):
        changes.append("permissions_policy changed")
    if previous.get("static_dir") != current.static_dir:
        changes.append("static_dir changed")
    prev_scripts = dict(previous.get("script_hashes") or {})
    curr_scripts = dict(current.script_hashes)
    for name in sorted(set(prev_scripts) | set(curr_scripts)):
        if prev_scripts.get(name) != curr_scripts.get(name):
            changes.append(f"script '{name}' hash changed")
    if bool(previous.get("resolvable", True)) != current.resolvable:
        changes.append("script resolvability changed")
    if not changes:
        changes.append("command fingerprint changed")
    return changes


def _read_store(workspace: Path) -> dict[str, Any]:
    path = approvals_path(workspace)
    if not path.is_file():
        return {"servers": {}, "once": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PreviewApprovalError(f"approvals.json is unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise PreviewApprovalError("approvals.json must be a JSON object")
    data.setdefault("servers", {})
    data.setdefault("once", {})
    if not isinstance(data["servers"], dict) or not isinstance(data["once"], dict):
        raise PreviewApprovalError("approvals.json has an invalid shape")
    return data


def _write_store(workspace: Path, store: dict[str, Any]) -> None:
    path = approvals_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_json_atomic(path, store)


def _mapping(raw: Any, key: str) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    value = raw.get(key)
    return value if isinstance(value, dict) else None
