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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from . import atomicio, preview_lock, statedir
from . import preview_manifest_parse as parse
from .preview_manifest_parse import (
    MANIFEST_KEYS,
    PreviewManifestError,
    SourceName,
    ValidationIssue,
    resolve_inside_workspace,
)

DEFAULT_IDLE_TIMEOUT_MINUTES = 15
TEAM_MANIFEST_REL = Path(".workbench") / "preview.json"
_DEFAULT_DECLARED_BY = {"kind": "user"}

__all__ = [
    "DEFAULT_IDLE_TIMEOUT_MINUTES",
    "PreviewManifest",
    "PreviewManifestError",
    "ValidationIssue",
    "declare_custom_tab",
    "declare_preview_server",
    "load_preview_manifest",
    "local_manifest_path",
    "resolve_inside_workspace",
    "share_preview_manifest_with_team",
    "team_manifest_path",
]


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
    team_raw = parse._read_manifest_file(team_manifest_path(workspace), "team", issues)
    local_raw = parse._read_manifest_file(local_manifest_path(workspace), "local", issues)

    team_servers = parse._parse_servers(workspace, team_raw.get("servers"), "team", issues)
    local_servers = parse._parse_servers(workspace, local_raw.get("servers"), "local", issues)
    servers, server_sources = _merge_by_id(team_servers, local_servers, "team", "local")

    team_tabs = parse._parse_tabs(workspace, team_raw.get("tabs"), "team", issues)
    local_tabs = parse._parse_tabs(workspace, local_raw.get("tabs"), "local", issues)
    tabs, _tab_sources = _merge_by_id(team_tabs, local_tabs, "team", "local")

    idle = DEFAULT_IDLE_TIMEOUT_MINUTES
    team_idle = parse._parse_idle_timeout(team_raw, "team", issues)
    if team_idle is not None:
        idle = team_idle
    local_idle = parse._parse_idle_timeout(local_raw, "local", issues)
    if local_idle is not None:
        idle = local_idle

    default_id = _resolve_default_server(servers, server_sources, issues)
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
    return _declare_entry(
        workspace, entry, declared_by=declared_by, kind="server",
    )


def declare_custom_tab(
    workspace: Path,
    entry: dict[str, Any],
    *,
    declared_by: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate ``entry`` and upsert it into the local preview.json tabs."""
    return _declare_entry(
        workspace, entry, declared_by=declared_by, kind="tab",
    )


def share_preview_manifest_with_team(workspace: Path) -> Path:
    """Write the merged valid manifest to ``<workspace>/.workbench/preview.json``.

    ``env`` values and ``declared_by`` provenance stay in local state and
    are omitted from the team file. The ``.workbench`` directory must
    resolve inside the workspace.
    """
    workspace = Path(workspace)
    loaded = load_preview_manifest(workspace)
    payload: dict[str, Any] = {
        "servers": [_public_server(row) for row in loaded.servers],
        "tabs": [_public_tab(row) for row in loaded.tabs],
        "idle_timeout_minutes": loaded.idle_timeout_minutes,
    }
    path = _contained_team_manifest_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    _contained_team_manifest_path(workspace)
    atomicio.write_json_atomic(path, payload)
    return path


def _declare_entry(
    workspace: Path,
    entry: dict[str, Any],
    *,
    declared_by: dict[str, Any] | None,
    kind: Literal["server", "tab"],
) -> dict[str, Any]:
    workspace = Path(workspace)
    payload = dict(entry)
    payload.pop("declared_by", None)
    payload["declared_by"] = (
        declared_by if declared_by is not None else dict(_DEFAULT_DECLARED_BY)
    )
    issues: list[ValidationIssue] = []
    if kind == "server":
        parsed = parse._parse_server_entry(workspace, payload, "local", issues, index=0)
        list_key = "servers"
        fallback = "invalid preview server"
    else:
        parsed = parse._parse_tab_entry(workspace, payload, "local", issues, index=0)
        list_key = "tabs"
        fallback = "invalid custom tab"
    if parsed is None:
        raise PreviewManifestError(_first_reason(issues, fallback))
    with preview_lock.lock_for(workspace):
        raw = _load_local_raw(workspace)
        raw[list_key] = _upsert_raw_list(raw.get(list_key), parsed)
        _write_local_raw(workspace, raw)
    if kind == "server":
        from . import preview_audit
        preview_audit.record_server_event(
            workspace, parsed, "declared", actor="local",
        )
    return parsed


def _contained_team_manifest_path(workspace: Path) -> Path:
    root = Path(workspace).resolve()
    workbench = root / ".workbench"
    if workbench.exists() or workbench.is_symlink():
        try:
            resolved_dir = workbench.resolve()
            resolved_dir.relative_to(root)
        except (OSError, ValueError) as exc:
            raise PreviewManifestError(
                ".workbench must resolve inside the workspace",
            ) from exc
        return resolved_dir / "preview.json"
    return workbench / "preview.json"


def _merge_by_id(
    team: list[dict[str, Any]],
    local: list[dict[str, Any]],
    team_source: SourceName,
    local_source: SourceName,
) -> tuple[list[dict[str, Any]], dict[str, SourceName]]:
    local_by_id = {row["id"]: row for row in local}
    merged: list[dict[str, Any]] = []
    sources: dict[str, SourceName] = {}
    seen: set[str] = set()
    for row in team:
        sid = row["id"]
        if sid in local_by_id:
            merged.append(local_by_id[sid])
            sources[sid] = local_source
        else:
            merged.append(row)
            sources[sid] = team_source
        seen.add(sid)
    for row in local:
        if row["id"] not in seen:
            merged.append(row)
            sources[row["id"]] = local_source
    return merged, sources


def _resolve_default_server(
    servers: list[dict[str, Any]],
    sources: dict[str, SourceName],
    issues: list[ValidationIssue],
) -> str | None:
    marked = [row["id"] for row in servers if row.get("default") is True]
    if len(marked) > 1:
        seen_sources: set[SourceName] = set()
        for sid in marked:
            source = sources.get(sid, "local")
            if source in seen_sources:
                continue
            seen_sources.add(source)
            issues.append(ValidationIssue(
                field="default",
                reason="multiple servers marked default: true",
                source=source,
                entry_id=sid,
            ))
        return None
    if len(marked) == 1:
        return marked[0]
    if len(servers) == 1:
        servers[0]["default"] = True
        return servers[0]["id"]
    return None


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
        if key not in payload and key in MANIFEST_KEYS:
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
        "default", "env_files", "permissions_policy",
    )
    return {key: row[key] for key in keys if key in row}


def _public_tab(row: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "title", "target")
    return {key: row[key] for key in keys if key in row}
