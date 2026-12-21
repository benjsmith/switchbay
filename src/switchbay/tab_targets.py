"""Typed targets for custom workspace tabs.

A custom tab in mode.json may bind to one of:

    {"type": "preview", "server": "<server-id>"}
    {"type": "file", "path": "<workspace-relative-path>"}
    {"type": "report", "slug": "<report-slug>"}

Missing ``target`` is the unbound state (legacy tabs load this way).
A present but unresolvable target is the broken-target state.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import modestore
from . import report_packages


CUSTOM_TAB_KIND = "custom"

TARGET_PREVIEW = "preview"
TARGET_FILE = "file"
TARGET_REPORT = "report"
TARGET_TYPES = frozenset({TARGET_PREVIEW, TARGET_FILE, TARGET_REPORT})

_SERVER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:/")

# User-source kinds that already have a dedicated surface. They are
# not treated as custom tabs unless they also carry a ``target``.
_RESERVED_USER_KINDS = frozenset({
    "terminal",
    "markdown",
    "report",
    "comms",
    "intro",
    "html-deck",
    "report-doc",
    "history",
    "thrusters",
    "library",
    "graph",
    "duckdb",
    "univer",
    "vega",
    "sketch",
    "overview",
    "projects",
    "agents",
    "schedules",
    "owid",
    "pack.file-list",
})


class TargetValidationError(ValueError):
    """Raised when a target payload fails strict input validation."""


def is_custom_tab(tab: dict[str, Any] | None) -> bool:
    """True for tabs that use the custom-tab target contract."""
    if not isinstance(tab, dict):
        return False
    kind = str(tab.get("kind") or "").strip()
    if kind == CUSTOM_TAB_KIND:
        return True
    if "target" in tab:
        return True
    src = str(tab.get("source") or "").strip()
    if src in ("core", "pack", "system"):
        return False
    if src != "user":
        core_ids = {
            str(t.get("id"))
            for t in modestore.DEFAULT_MODE.get("tabs", [])
            if isinstance(t, dict) and t.get("id")
        }
        core_ids.update(
            str(t.get("id"))
            for t in modestore.PLAIN_DEFAULT_MODE.get("tabs", [])
            if isinstance(t, dict) and t.get("id")
        )
        if str(tab.get("id") or "") in core_ids:
            return False
    return bool(kind) and kind not in _RESERVED_USER_KINDS


def parse_target(raw: Any) -> dict[str, str]:
    """Validate and normalize a structured target object.

    Raises ``TargetValidationError`` on any shape, type, or path error.
    """
    if not isinstance(raw, dict):
        raise TargetValidationError("target must be an object")
    extra = set(raw) - {"type", "server", "path", "slug"}
    if extra:
        raise TargetValidationError(
            "target has unexpected fields: " + ", ".join(sorted(extra)),
        )
    kind = str(raw.get("type") or "").strip()
    if kind not in TARGET_TYPES:
        raise TargetValidationError(
            "target.type must be preview, file, or report",
        )
    if kind == TARGET_PREVIEW:
        if "path" in raw or "slug" in raw:
            raise TargetValidationError("preview target accepts only type and server")
        server = str(raw.get("server") or "").strip()
        if not _SERVER_ID_RE.match(server):
            raise TargetValidationError("preview target requires a valid server id")
        return {"type": TARGET_PREVIEW, "server": server}
    if kind == TARGET_FILE:
        if "server" in raw or "slug" in raw:
            raise TargetValidationError("file target accepts only type and path")
        path = normalize_file_target_path(str(raw.get("path") or ""))
        if path is None:
            raise TargetValidationError(
                "file target path must stay inside the workspace",
            )
        return {"type": TARGET_FILE, "path": path}
    if "server" in raw or "path" in raw:
        raise TargetValidationError("report target accepts only type and slug")
    slug = str(raw.get("slug") or "").strip()
    if not report_packages.is_valid_slug(slug):
        raise TargetValidationError("report target requires a valid slug")
    return {"type": TARGET_REPORT, "slug": slug}


def normalize_file_target_path(raw: str) -> str | None:
    """Workspace-relative file path, or None if it would escape the root."""
    p = (raw or "").strip()
    if not p or "\x00" in p:
        return None
    p = p.replace("\\", "/")
    if p.startswith("/") or p.startswith("~") or _WIN_DRIVE_RE.match(p):
        return None
    parts = [seg for seg in p.split("/") if seg and seg != "."]
    if not parts or any(seg == ".." for seg in parts):
        return None
    return "/".join(parts)


def resolve_workspace_file(workspace: Path, rel: str) -> Path | None:
    """Resolved file path strictly inside ``workspace``, or None."""
    normalized = normalize_file_target_path(rel)
    if normalized is None:
        return None
    try:
        root = Path(workspace).resolve()
        candidate = (root / normalized).resolve()
        candidate.relative_to(root)
    except (OSError, ValueError):
        return None
    if candidate == root:
        return None
    return candidate


def list_preview_servers(workspace: Path) -> list[dict[str, str]]:
    """Declared preview servers from mode.json, if any.

    Live Preview origin/supervisor work will populate this list. Until
    then an empty list is the honest default.
    TODO: migrate this reader to preview.json in local state when the preview.json manifest lands.
    """
    mode = modestore.load(workspace)
    raw = mode.get("preview_servers")
    if not isinstance(raw, list):
        preview = mode.get("preview")
        if isinstance(preview, dict):
            raw = preview.get("servers")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw:
        sid = ""
        title = ""
        if isinstance(item, str):
            sid = item.strip()
            title = sid
        elif isinstance(item, dict):
            sid = str(item.get("id") or item.get("server") or "").strip()
            title = str(item.get("title") or item.get("name") or sid).strip()
        if not sid or not _SERVER_ID_RE.match(sid) or sid in seen:
            continue
        seen.add(sid)
        out.append({"id": sid, "title": title or sid})
    return out


def resolve_target(workspace: Path, tab: dict[str, Any]) -> dict[str, Any]:
    """Return resolution status for one custom tab."""
    title = str(tab.get("title") or tab.get("id") or "Custom tab")
    raw = tab.get("target") if isinstance(tab, dict) else None
    if raw in (None, "", {}):
        return {
            "state": "unbound",
            "reason": "No target bound",
            "title": title,
        }
    try:
        target = parse_target(raw)
    except TargetValidationError as exc:
        return {
            "state": "broken",
            "reason": str(exc),
            "title": title,
        }
    kind = target["type"]
    if kind == TARGET_PREVIEW:
        server = target["server"]
        declared = {row["id"] for row in list_preview_servers(workspace)}
        if server not in declared:
            return {
                "state": "broken",
                "reason": f"Preview server `{server}` is not configured",
                "title": title,
                "target": target,
            }
        return {
            "state": "bound",
            "title": title,
            "target": target,
        }
    if kind == TARGET_FILE:
        path = target["path"]
        resolved = resolve_workspace_file(workspace, path)
        if resolved is None or not resolved.is_file():
            return {
                "state": "broken",
                "reason": f"File not found: `{path}`",
                "title": title,
                "target": target,
            }
        return {
            "state": "bound",
            "title": title,
            "target": target,
        }
    slug = target["slug"]
    if report_packages.entry_path(workspace, slug) is None:
        return {
            "state": "broken",
            "reason": f"Report not found: `{slug}`",
            "title": title,
            "target": target,
        }
    return {
        "state": "bound",
        "title": title,
        "target": target,
    }


def annotate_tab(workspace: Path, tab: dict[str, Any]) -> dict[str, Any]:
    """Copy ``tab`` and attach ``target_status`` when it is a custom tab."""
    if not is_custom_tab(tab):
        return tab
    annotated = dict(tab)
    annotated["target_status"] = resolve_target(workspace, tab)
    return annotated
