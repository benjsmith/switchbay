"""Validation and path containment for Live Preview manifests."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from . import tab_targets

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_UNSAFE_IDS = frozenset({"__proto__", "prototype", "constructor"})
_DECLARED_BY_KINDS = frozenset({"user", "agent"})
_SERVER_KEYS = frozenset({
    "id", "title", "command", "cwd", "ready_path", "default",
    "env_files", "env", "permissions_policy", "declared_by", "static_dir",
})
_TAB_KEYS = frozenset({"id", "title", "target", "declared_by"})
MANIFEST_KEYS = frozenset({"servers", "tabs", "idle_timeout_minutes"})

SourceName = Literal["local", "team"]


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
            field="manifest", reason=f"unreadable: {exc}", source=source,
        ))
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        issues.append(ValidationIssue(
            field="manifest", reason=f"invalid JSON: {exc.msg}", source=source,
        ))
        return {}
    if not isinstance(data, dict):
        issues.append(ValidationIssue(
            field="manifest", reason="manifest must be a JSON object", source=source,
        ))
        return {}
    extra = set(data) - MANIFEST_KEYS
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
    return _parse_entry_list(
        workspace, raw, source, issues, field_name="servers", parser=_parse_server_entry,
    )


def _parse_tabs(
    workspace: Path,
    raw: Any,
    source: SourceName,
    issues: list[ValidationIssue],
) -> list[dict[str, Any]]:
    return _parse_entry_list(
        workspace, raw, source, issues, field_name="tabs", parser=_parse_tab_entry,
    )


def _parse_entry_list(
    workspace: Path,
    raw: Any,
    source: SourceName,
    issues: list[ValidationIssue],
    *,
    field_name: str,
    parser: Any,
) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        issues.append(ValidationIssue(
            field=field_name, reason="must be a list", source=source,
        ))
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        parsed = parser(workspace, item, source, issues, index=index)
        if parsed is None:
            continue
        entry_id = parsed["id"]
        if entry_id in seen:
            issues.append(ValidationIssue(
                field="id",
                reason=f"duplicate {field_name[:-1]} id",
                source=source,
                entry_id=entry_id,
            ))
            continue
        seen.add(entry_id)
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
    parsed_item = _require_object(item, "servers", source, issues, index)
    if parsed_item is None:
        return None
    sid = _require_id(
        parsed_item.get("id"), source, issues,
        entry_id=_entry_id_hint(parsed_item), kind="server",
    )
    if sid is None:
        return None
    if not _reject_extra(parsed_item, _SERVER_KEYS, "servers", source, issues, sid):
        return None
    title = _parse_title(parsed_item.get("title", sid), sid, source, issues)
    if title is None:
        return None
    command_bits = _parse_command_or_static(workspace, parsed_item, sid, source, issues)
    if command_bits is None:
        return None
    parsed_command, parsed_static = command_bits
    cwd = _parse_cwd(workspace, parsed_item.get("cwd", "."), sid, source, issues)
    if cwd is None:
        return None
    ready = _parse_ready_path(parsed_item.get("ready_path", "/"), sid, source, issues)
    if ready is None:
        return None
    default_ok, default_flag = _parse_default_flag(parsed_item, sid, source, issues)
    if not default_ok:
        return None
    env_files = _parse_env_files(workspace, parsed_item.get("env_files"), source, issues, sid)
    if env_files is None:
        return None
    env = _parse_str_dict(parsed_item.get("env"), "env", source, issues, sid)
    if env is None:
        return None
    policy = _parse_str_dict(
        parsed_item.get("permissions_policy"), "permissions_policy", source, issues, sid,
    )
    if policy is None:
        return None
    declared = _parse_declared_by(parsed_item.get("declared_by"), source, issues, sid)
    if declared is False:
        return None
    out: dict[str, Any] = {
        "id": sid,
        "title": title,
        "cwd": cwd,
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
    parsed_item = _require_object(item, "tabs", source, issues, index)
    if parsed_item is None:
        return None
    tid = _require_id(
        parsed_item.get("id"), source, issues,
        entry_id=_entry_id_hint(parsed_item), kind="tab",
    )
    if tid is None:
        return None
    if not _reject_extra(parsed_item, _TAB_KEYS, "tabs", source, issues, tid):
        return None
    title = _parse_title(parsed_item.get("title", tid), tid, source, issues)
    if title is None:
        return None
    try:
        target = tab_targets.parse_target(parsed_item.get("target"))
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
    declared = _parse_declared_by(parsed_item.get("declared_by"), source, issues, tid)
    if declared is False:
        return None
    out: dict[str, Any] = {"id": tid, "title": title, "target": target}
    if declared:
        out["declared_by"] = declared
    return out


def _require_object(
    item: Any,
    field_name: str,
    source: SourceName,
    issues: list[ValidationIssue],
    index: int,
) -> dict[str, Any] | None:
    if isinstance(item, dict):
        return item
    issues.append(ValidationIssue(
        field=field_name,
        reason=f"entry {index} must be an object",
        source=source,
    ))
    return None


def _reject_extra(
    item: dict[str, Any],
    allowed: frozenset[str],
    field_name: str,
    source: SourceName,
    issues: list[ValidationIssue],
    entry_id: str,
) -> bool:
    extra = set(item) - allowed
    if not extra:
        return True
    issues.append(ValidationIssue(
        field=field_name,
        reason="unexpected fields: " + ", ".join(sorted(extra)),
        source=source,
        entry_id=entry_id,
    ))
    return False


def _parse_title(
    title_raw: Any,
    entry_id: str,
    source: SourceName,
    issues: list[ValidationIssue],
) -> str | None:
    if title_raw is None or title_raw == "":
        return entry_id
    if not isinstance(title_raw, str):
        issues.append(ValidationIssue(
            field="title", reason="must be a string", source=source, entry_id=entry_id,
        ))
        return None
    return title_raw.strip() or entry_id


def _parse_command_or_static(
    workspace: Path,
    item: dict[str, Any],
    sid: str,
    source: SourceName,
    issues: list[ValidationIssue],
) -> tuple[list[str] | None, str | None] | None:
    parsed_static: str | None = None
    parsed_command: list[str] | None = None
    static_dir = item.get("static_dir")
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
    command = item.get("command")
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
    return parsed_command, parsed_static


def _parse_cwd(
    workspace: Path,
    cwd_raw: Any,
    sid: str,
    source: SourceName,
    issues: list[ValidationIssue],
) -> str | None:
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
    return _store_path(workspace, cwd_raw, resolved_cwd)


def _parse_ready_path(
    ready: Any,
    sid: str,
    source: SourceName,
    issues: list[ValidationIssue],
) -> str | None:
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
    return ready


def _parse_default_flag(
    item: dict[str, Any],
    sid: str,
    source: SourceName,
    issues: list[ValidationIssue],
) -> tuple[bool, bool | None]:
    if "default" not in item or item.get("default") is None:
        return True, None
    if not isinstance(item.get("default"), bool):
        issues.append(ValidationIssue(
            field="default", reason="must be a boolean", source=source, entry_id=sid,
        ))
        return False, None
    return True, bool(item.get("default"))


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


