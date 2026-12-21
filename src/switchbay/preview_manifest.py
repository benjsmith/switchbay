"""Live Preview workspace manifest: local state plus an optional team file.

Local declarations live outside the workspace so opening a coding
repository never dirties ``git status``:

    statedir.workspace_state_dir(workspace) / "config" / "preview.json"

A team may opt in to a shared file at ``<workspace>/.workbench/preview.json``.
Load merges team then local: a local ``servers`` or ``tabs`` entry with
the same ``id`` replaces the team entry; extra local entries are
appended. Scalar settings (``idle_timeout_minutes``, default 15) take
the local value when it is set.

Writers persist the local file atomically. The team file is written
only by ``share_preview_manifest_with_team``.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from . import atomicio, statedir, tab_targets

DEFAULT_IDLE_TIMEOUT_MINUTES = 15
TEAM_MANIFEST_REL = Path(".workbench") / "preview.json"

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_UNSAFE_IDS = frozenset({
    "__proto__", "prototype", "constructor",
})
_DECLARED_BY_KINDS = frozenset({"user", "agent"})
_SERVER_KEYS = frozenset({
    "id", "title", "command", "cwd", "ready_path", "default",
    "env_files", "env", "permissions_policy", "declared_by", "static_dir",
})
_TAB_KEYS = frozenset({"id", "title", "target", "declared_by"})
_MANIFEST_KEYS = frozenset({"servers", "tabs", "idle_timeout_minutes"})

SourceName = Literal["local", "team"]

_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[str, threading.RLock] = {}


class PreviewManifestError(ValueError):
    """Raised when a writer is given an entry that fails validation."""


@dataclass(frozen=True)
class ValidationIssue:
    """One rejected field. Valid sibling entries are still loaded."""

    field: str
    reason: str
    source: SourceName
    entry_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "reason": self.reason,
            "source": self.source,
            "entry_id": self.entry_id,
        }


@dataclass
class PreviewManifest:
    """Merged, validated preview configuration for one workspace."""

    servers: list[dict[str, Any]] = field(default_factory=list)
    tabs: list[dict[str, Any]] = field(default_factory=list)
    idle_timeout_minutes: int = DEFAULT_IDLE_TIMEOUT_MINUTES
    default_server_id: str | None = None
    issues: list[ValidationIssue] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "servers": list(self.servers),
            "tabs": list(self.tabs),
            "idle_timeout_minutes": self.idle_timeout_minutes,
            "default_server_id": self.default_server_id,
            "issues": [issue.as_dict() for issue in self.issues],
        }


def local_manifest_path(workspace: Path) -> Path:
    """Machine-local preview.json (never inside the workspace)."""
    return statedir.workspace_state_dir(workspace) / "config" / "preview.json"


def team_manifest_path(workspace: Path) -> Path:
    """Optional shared preview.json inside the workspace."""
    return Path(workspace) / TEAM_MANIFEST_REL


def load_preview_manifest(workspace: Path) -> PreviewManifest:
    """Load team + local manifests, keeping valid entries and issues."""
    workspace = Path(workspace)
    issues: list[ValidationIssue] = []
    team_raw = _read_manifest_file(team_manifest_path(workspace), "team", issues)
    local_raw = _read_manifest_file(local_manifest_path(workspace), "local", issues)

    team_servers = _parse_servers(workspace, team_raw.get("servers"), "team", issues)
    local_servers = _parse_servers(workspace, local_raw.get("servers"), "local", issues)
    servers = _merge_by_id(team_servers, local_servers)

    team_tabs = _parse_tabs(workspace, team_raw.get("tabs"), "team", issues)
    local_tabs = _parse_tabs(workspace, local_raw.get("tabs"), "local", issues)
    tabs = _merge_by_id(team_tabs, local_tabs)

    idle = DEFAULT_IDLE_TIMEOUT_MINUTES
    team_idle = _parse_idle_timeout(team_raw, "team", issues)
    if team_idle is not None:
        idle = team_idle
    local_idle = _parse_idle_timeout(local_raw, "local", issues)
    if local_idle is not None:
        idle = local_idle

    default_id = _resolve_default_server(servers, issues)
    return PreviewManifest(
        servers=servers,
        tabs=tabs,
        idle_timeout_minutes=idle,
        default_server_id=default_id,
        issues=issues,
    )


def declare_preview_server(
    workspace: Path,
    entry: dict[str, Any],
    *,
    declared_by: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate ``entry`` and upsert it into the local preview.json."""
    workspace = Path(workspace)
    payload = dict(entry)
    if declared_by is not None:
        payload["declared_by"] = declared_by
    issues: list[ValidationIssue] = []
    parsed = _parse_server_entry(workspace, payload, "local", issues, index=0)
    if parsed is None:
        raise PreviewManifestError(_first_reason(issues, "invalid preview server"))
    with _lock_for(workspace):
        raw = _load_local_raw(workspace)
        servers = _upsert_raw_list(raw.get("servers"), parsed)
        raw["servers"] = servers
        _write_local_raw(workspace, raw)
    return parsed


def declare_custom_tab(
    workspace: Path,
    entry: dict[str, Any],
    *,
    declared_by: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate ``entry`` and upsert it into the local preview.json tabs."""
    workspace = Path(workspace)
    payload = dict(entry)
    if declared_by is not None:
        payload["declared_by"] = declared_by
    issues: list[ValidationIssue] = []
    parsed = _parse_tab_entry(workspace, payload, "local", issues, index=0)
    if parsed is None:
        raise PreviewManifestError(_first_reason(issues, "invalid custom tab"))
    with _lock_for(workspace):
        raw = _load_local_raw(workspace)
        tabs = _upsert_raw_list(raw.get("tabs"), parsed)
        raw["tabs"] = tabs
        _write_local_raw(workspace, raw)
    return parsed


def share_preview_manifest_with_team(workspace: Path) -> Path:
    """Write the merged valid manifest to ``<workspace>/.workbench/preview.json``.

    This is the only helper that writes the team file. Callers must
    invoke it explicitly; declare_* never touch the workspace tree.
    """
    workspace = Path(workspace)
    loaded = load_preview_manifest(workspace)
    payload: dict[str, Any] = {
        "servers": [_public_server(row) for row in loaded.servers],
        "tabs": [_public_tab(row) for row in loaded.tabs],
        "idle_timeout_minutes": loaded.idle_timeout_minutes,
    }
    path = team_manifest_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_json_atomic(path, payload)
    return path


def resolve_inside_workspace(
    workspace: Path,
    raw: str,
    *,
    allow_root: bool,
) -> Path:
    """Resolve ``raw`` (relative or absolute) and require it stays inside.

    Raises ``PreviewManifestError`` on traversal, NUL, or a symlink that
    escapes the workspace.
    """
    text = str(raw or "").strip()
    if not text or "\x00" in text:
        raise PreviewManifestError("path is empty or contains NUL")
    root = Path(workspace).resolve()
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve()
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise PreviewManifestError("path must resolve inside the workspace") from exc
    if not allow_root and resolved == root:
        raise PreviewManifestError("path must resolve inside the workspace")
    return resolved


# ── Load helpers ─────────────────────────────────────────────────────


def _lock_for(workspace: Path) -> threading.RLock:
    try:
        key = str(Path(workspace).resolve())
    except OSError:
        key = str(workspace)
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _LOCKS[key] = lock
        return lock


def _read_manifest_file(
    path: Path,
    source: SourceName,
    issues: list[ValidationIssue],
) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        issues.append(ValidationIssue(
            field="manifest",
            reason=f"unreadable: {exc}",
            source=source,
        ))
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        issues.append(ValidationIssue(
            field="manifest",
            reason=f"invalid JSON: {exc.msg}",
            source=source,
        ))
        return {}
    if not isinstance(data, dict):
        issues.append(ValidationIssue(
            field="manifest",
            reason="manifest must be a JSON object",
            source=source,
        ))
        return {}
    extra = set(data) - _MANIFEST_KEYS
    if extra:
        issues.append(ValidationIssue(
            field="manifest",
            reason="unexpected fields: " + ", ".join(sorted(extra)),
            source=source,
        ))
    return data


def _parse_idle_timeout(
    raw: dict[str, Any],
    source: SourceName,
    issues: list[ValidationIssue],
) -> int | None:
    if "idle_timeout_minutes" not in raw:
        return None
    value = raw.get("idle_timeout_minutes")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        issues.append(ValidationIssue(
            field="idle_timeout_minutes",
            reason="must be an integer >= 1",
            source=source,
        ))
        return None
    return value


def _parse_servers(
    workspace: Path,
    raw: Any,
    source: SourceName,
    issues: list[ValidationIssue],
) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        issues.append(ValidationIssue(
            field="servers",
            reason="must be a list",
            source=source,
        ))
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        parsed = _parse_server_entry(workspace, item, source, issues, index=index)
        if parsed is None:
            continue
        sid = parsed["id"]
        if sid in seen:
            issues.append(ValidationIssue(
                field="id",
                reason="duplicate server id",
                source=source,
                entry_id=sid,
            ))
            continue
        seen.add(sid)
        out.append(parsed)
    return out


def _parse_tabs(
    workspace: Path,
    raw: Any,
    source: SourceName,
    issues: list[ValidationIssue],
) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        issues.append(ValidationIssue(
            field="tabs",
            reason="must be a list",
            source=source,
        ))
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        parsed = _parse_tab_entry(workspace, item, source, issues, index=index)
        if parsed is None:
            continue
        tid = parsed["id"]
        if tid in seen:
            issues.append(ValidationIssue(
                field="id",
                reason="duplicate tab id",
                source=source,
                entry_id=tid,
            ))
            continue
        seen.add(tid)
        out.append(parsed)
    return out


def _parse_server_entry(
    workspace: Path,
    item: Any,
    source: SourceName,
    issues: list[ValidationIssue],
    *,
    index: int,
) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        issues.append(ValidationIssue(
            field="servers",
            reason=f"entry {index} must be an object",
            source=source,
        ))
        return None
    entry_id = _entry_id_hint(item)
    extra = set(item) - _SERVER_KEYS
    if extra:
        issues.append(ValidationIssue(
            field="servers",
            reason="unexpected fields: " + ", ".join(sorted(extra)),
            source=source,
            entry_id=entry_id,
        ))
        return None

    sid = _require_id(item.get("id"), source, issues, entry_id=entry_id, kind="server")
    if sid is None:
        return None

    title_raw = item.get("title", sid)
    if title_raw is None or title_raw == "":
        title = sid
    elif not isinstance(title_raw, str):
        issues.append(ValidationIssue(
            field="title", reason="must be a string", source=source, entry_id=sid,
        ))
        return None
    else:
        title = title_raw.strip() or sid

    static_dir = item.get("static_dir")
    command = item.get("command")
    parsed_static: str | None = None
    parsed_command: list[str] | None = None

    if static_dir is not None:
        if not isinstance(static_dir, str) or not static_dir.strip():
            issues.append(ValidationIssue(
                field="static_dir",
                reason="must be a non-empty string",
                source=source,
                entry_id=sid,
            ))
            return None
        try:
            resolved_static = resolve_inside_workspace(
                workspace, static_dir, allow_root=True,
            )
        except PreviewManifestError as exc:
            issues.append(ValidationIssue(
                field="static_dir", reason=str(exc), source=source, entry_id=sid,
            ))
            return None
        parsed_static = _store_path(workspace, static_dir, resolved_static)

    if command is not None:
        parsed_command = _parse_command(command, source, issues, sid)
        if parsed_command is None:
            return None
    elif parsed_static is None:
        issues.append(ValidationIssue(
            field="command",
            reason="non-empty argv list required unless static_dir is set",
            source=source,
            entry_id=sid,
        ))
        return None

    cwd_raw = item.get("cwd", ".")
    if cwd_raw is None or cwd_raw == "":
        cwd_raw = "."
    if not isinstance(cwd_raw, str):
        issues.append(ValidationIssue(
            field="cwd", reason="must be a string path", source=source, entry_id=sid,
        ))
        return None
    try:
        resolved_cwd = resolve_inside_workspace(workspace, cwd_raw, allow_root=True)
    except PreviewManifestError as exc:
        issues.append(ValidationIssue(
            field="cwd", reason=str(exc), source=source, entry_id=sid,
        ))
        return None

    ready = item.get("ready_path", "/")
    if ready is None or ready == "":
        ready = "/"
    if not isinstance(ready, str) or not ready.startswith("/"):
        issues.append(ValidationIssue(
            field="ready_path",
            reason="must be a string starting with /",
            source=source,
            entry_id=sid,
        ))
        return None

    default_flag: bool | None = None
    if "default" in item and item.get("default") is not None:
        if not isinstance(item.get("default"), bool):
            issues.append(ValidationIssue(
                field="default",
                reason="must be a boolean",
                source=source,
                entry_id=sid,
            ))
            return None
        default_flag = bool(item.get("default"))

    env_files = _parse_env_files(workspace, item.get("env_files"), source, issues, sid)
    if env_files is None:
        return None
    env = _parse_str_dict(item.get("env"), "env", source, issues, sid)
    if env is None:
        return None
    policy = _parse_str_dict(
        item.get("permissions_policy"), "permissions_policy", source, issues, sid,
    )
    if policy is None:
        return None
    declared = _parse_declared_by(item.get("declared_by"), source, issues, sid)
    if declared is False:
        return None

    out: dict[str, Any] = {
        "id": sid,
        "title": title,
        "cwd": _store_path(workspace, cwd_raw, resolved_cwd),
        "ready_path": ready,
        "env_files": env_files,
        "env": env,
    }
    if parsed_command is not None:
        out["command"] = parsed_command
    if parsed_static is not None:
        out["static_dir"] = parsed_static
    if default_flag is not None:
        out["default"] = default_flag
    if policy:
        out["permissions_policy"] = policy
    if declared:
        out["declared_by"] = declared
    return out


def _parse_tab_entry(
    workspace: Path,
    item: Any,
    source: SourceName,
    issues: list[ValidationIssue],
    *,
    index: int,
) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        issues.append(ValidationIssue(
            field="tabs",
            reason=f"entry {index} must be an object",
            source=source,
        ))
        return None
    entry_id = _entry_id_hint(item)
    extra = set(item) - _TAB_KEYS
    if extra:
        issues.append(ValidationIssue(
            field="tabs",
            reason="unexpected fields: " + ", ".join(sorted(extra)),
            source=source,
            entry_id=entry_id,
        ))
        return None
    tid = _require_id(item.get("id"), source, issues, entry_id=entry_id, kind="tab")
    if tid is None:
        return None
    title_raw = item.get("title", tid)
    if title_raw is None or title_raw == "":
        title = tid
    elif not isinstance(title_raw, str):
        issues.append(ValidationIssue(
            field="title", reason="must be a string", source=source, entry_id=tid,
        ))
        return None
    else:
        title = title_raw.strip() or tid
    try:
        target = tab_targets.parse_target(item.get("target"))
    except tab_targets.TargetValidationError as exc:
        issues.append(ValidationIssue(
            field="target", reason=str(exc), source=source, entry_id=tid,
        ))
        return None
    if target["type"] == tab_targets.TARGET_FILE:
        try:
            resolve_inside_workspace(workspace, target["path"], allow_root=False)
        except PreviewManifestError as exc:
            issues.append(ValidationIssue(
                field="target", reason=str(exc), source=source, entry_id=tid,
            ))
            return None
    declared = _parse_declared_by(item.get("declared_by"), source, issues, tid)
    if declared is False:
        return None
    out: dict[str, Any] = {"id": tid, "title": title, "target": target}
    if declared:
        out["declared_by"] = declared
    return out


def _require_id(
    raw: Any,
    source: SourceName,
    issues: list[ValidationIssue],
    *,
    entry_id: str | None,
    kind: str,
) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        issues.append(ValidationIssue(
            field="id",
            reason=f"{kind} id must be a non-empty URL-safe identifier",
            source=source,
            entry_id=entry_id,
        ))
        return None
    sid = raw.strip()
    if sid in _UNSAFE_IDS or not _ID_RE.match(sid):
        issues.append(ValidationIssue(
            field="id",
            reason=f"{kind} id must be a non-empty URL-safe identifier",
            source=source,
            entry_id=sid,
        ))
        return None
    return sid


def _parse_command(
    command: Any,
    source: SourceName,
    issues: list[ValidationIssue],
    sid: str,
) -> list[str] | None:
    if not isinstance(command, list) or not command:
        issues.append(ValidationIssue(
            field="command",
            reason="must be a non-empty list of strings",
            source=source,
            entry_id=sid,
        ))
        return None
    out: list[str] = []
    for part in command:
        if not isinstance(part, str) or part == "":
            issues.append(ValidationIssue(
                field="command",
                reason="must be a non-empty list of strings",
                source=source,
                entry_id=sid,
            ))
            return None
        out.append(part)
    return out


def _parse_env_files(
    workspace: Path,
    raw: Any,
    source: SourceName,
    issues: list[ValidationIssue],
    sid: str,
) -> list[str] | None:
    if raw is None:
        return []
    if not isinstance(raw, list):
        issues.append(ValidationIssue(
            field="env_files",
            reason="must be a list of workspace-relative paths",
            source=source,
            entry_id=sid,
        ))
        return None
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            issues.append(ValidationIssue(
                field="env_files",
                reason="each env file must be a non-empty string path",
                source=source,
                entry_id=sid,
            ))
            return None
        text = item.strip()
        if Path(text).is_absolute() or text.startswith("~"):
            issues.append(ValidationIssue(
                field="env_files",
                reason="env file paths must be workspace-relative",
                source=source,
                entry_id=sid,
            ))
            return None
        try:
            resolved = resolve_inside_workspace(workspace, text, allow_root=False)
        except PreviewManifestError as exc:
            issues.append(ValidationIssue(
                field="env_files", reason=str(exc), source=source, entry_id=sid,
            ))
            return None
        out.append(_store_path(workspace, text, resolved))
    return out


def _parse_str_dict(
    raw: Any,
    field_name: str,
    source: SourceName,
    issues: list[ValidationIssue],
    sid: str,
) -> dict[str, str] | None:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        issues.append(ValidationIssue(
            field=field_name,
            reason="must be an object of string keys and values",
            source=source,
            entry_id=sid,
        ))
        return None
    out: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key or not isinstance(value, str):
            issues.append(ValidationIssue(
                field=field_name,
                reason="must be an object of string keys and values",
                source=source,
                entry_id=sid,
            ))
            return None
        out[key] = value
    return out


def _parse_declared_by(
    raw: Any,
    source: SourceName,
    issues: list[ValidationIssue],
    entry_id: str,
) -> dict[str, str] | None | Literal[False]:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        issues.append(ValidationIssue(
            field="declared_by",
            reason='must be {"kind": "user"|"agent", "thread_id"?: "..."}',
            source=source,
            entry_id=entry_id,
        ))
        return False
    extra = set(raw) - {"kind", "thread_id"}
    if extra:
        issues.append(ValidationIssue(
            field="declared_by",
            reason="unexpected fields: " + ", ".join(sorted(extra)),
            source=source,
            entry_id=entry_id,
        ))
        return False
    kind = raw.get("kind")
    if kind not in _DECLARED_BY_KINDS:
        issues.append(ValidationIssue(
            field="declared_by",
            reason='kind must be "user" or "agent"',
            source=source,
            entry_id=entry_id,
        ))
        return False
    out: dict[str, str] = {"kind": str(kind)}
    if "thread_id" in raw and raw.get("thread_id") is not None:
        thread_id = raw.get("thread_id")
        if not isinstance(thread_id, str) or not thread_id.strip():
            issues.append(ValidationIssue(
                field="declared_by",
                reason="thread_id must be a non-empty string",
                source=source,
                entry_id=entry_id,
            ))
            return False
        out["thread_id"] = thread_id.strip()
    return out


def _merge_by_id(
    team: list[dict[str, Any]],
    local: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    local_by_id = {row["id"]: row for row in local}
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in team:
        sid = row["id"]
        merged.append(local_by_id.get(sid, row))
        seen.add(sid)
    for row in local:
        if row["id"] not in seen:
            merged.append(row)
    return merged


def _resolve_default_server(
    servers: list[dict[str, Any]],
    issues: list[ValidationIssue],
) -> str | None:
    marked = [row["id"] for row in servers if row.get("default") is True]
    if len(marked) > 1:
        issues.append(ValidationIssue(
            field="default",
            reason="multiple servers marked default: true",
            source="local",
            entry_id=marked[0],
        ))
        # Keep every valid server; the Overview tab reports the conflict.
        return None
    if len(marked) == 1:
        return marked[0]
    if len(servers) == 1:
        servers[0]["default"] = True
        return servers[0]["id"]
    return None


def _entry_id_hint(item: dict[str, Any]) -> str | None:
    raw = item.get("id")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def _store_path(workspace: Path, original: str, resolved: Path) -> str:
    """Keep a workspace-relative posix path when the input was relative."""
    root = Path(workspace).resolve()
    if Path(original).expanduser().is_absolute():
        return str(resolved)
    try:
        rel = resolved.relative_to(root)
    except ValueError:
        return str(resolved)
    text = rel.as_posix()
    return "." if text == "." else text


def _first_reason(issues: list[ValidationIssue], fallback: str) -> str:
    if issues:
        issue = issues[0]
        prefix = f"{issue.field}: " if issue.field else ""
        return prefix + issue.reason
    return fallback


def _load_local_raw(workspace: Path) -> dict[str, Any]:
    path = local_manifest_path(workspace)
    if not path.is_file():
        return {"servers": [], "tabs": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PreviewManifestError(f"local preview.json is unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise PreviewManifestError("local preview.json must be a JSON object")
    return data


def _write_local_raw(workspace: Path, raw: dict[str, Any]) -> None:
    path = local_manifest_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {}
    if "servers" in raw:
        payload["servers"] = raw["servers"]
    if "tabs" in raw:
        payload["tabs"] = raw["tabs"]
    if "idle_timeout_minutes" in raw:
        payload["idle_timeout_minutes"] = raw["idle_timeout_minutes"]
    for key, value in raw.items():
        if key not in payload and key in _MANIFEST_KEYS:
            payload[key] = value
    atomicio.write_json_atomic(path, payload)


def _upsert_raw_list(raw: Any, entry: dict[str, Any]) -> list[Any]:
    items = list(raw) if isinstance(raw, list) else []
    sid = entry["id"]
    replaced = False
    out: list[Any] = []
    for item in items:
        if isinstance(item, dict) and str(item.get("id") or "").strip() == sid:
            if not replaced:
                out.append(entry)
                replaced = True
            continue
        out.append(item)
    if not replaced:
        out.append(entry)
    return out


def _public_server(row: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "id", "title", "command", "static_dir", "cwd", "ready_path",
        "default", "env_files", "env", "permissions_policy", "declared_by",
    )
    return {key: row[key] for key in keys if key in row}


def _public_tab(row: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "title", "target", "declared_by")
    return {key: row[key] for key in keys if key in row}
