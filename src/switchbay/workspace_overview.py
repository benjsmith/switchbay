"""Read-only workspace overview snapshot.

Returns folder identity, git branch, wiki status, active runs, and the
(currently empty) preview-server list. Never writes inside the
workspace and never runs ``git status``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import app_settings
from . import conversations
from . import gitinfo
from . import modestore
from . import statedir


def _workspace_key(path: Path | str) -> str:
    try:
        return str(Path(path).expanduser().resolve())
    except OSError:
        return str(path).rstrip("/")


def _thread_titles(workspace: Path) -> dict[str, str]:
    """Titles for threads that already have a conversations DB.

    Opening the DB would create files, so a missing DB yields no titles.
    """
    local = app_settings.get_rail_history_local()
    db = statedir.conversations_db(workspace, local=local)
    if not db.is_file():
        return {}
    titles: dict[str, str] = {}
    try:
        rows = conversations.list_threads(workspace, include_empty=True)
    except Exception:  # noqa: BLE001
        return {}
    for row in rows:
        tid = str(row.get("thread_id") or "")
        if not tid:
            continue
        title = str(row.get("title") or "").strip()
        titles[tid] = title or tid
    return titles


def active_runs_for(
    app: Any,
    workspace: Path,
    busy_statuses: tuple[str, ...] | list[str],
) -> list[dict[str, Any]]:
    """Threads in this workspace that currently have a busy run."""
    refresh = getattr(app, "get", None)
    runs: dict[str, dict[str, Any]]
    if callable(refresh):
        runs = app.get("runs") or {}
    else:
        runs = {}
    wanted = _workspace_key(workspace)
    busy = set(busy_statuses)
    titles = _thread_titles(workspace)
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for rec in runs.values():
        if not isinstance(rec, dict):
            continue
        if rec.get("status") not in busy:
            continue
        rec_ws = rec.get("workspace")
        if rec_ws and _workspace_key(str(rec_ws)) != wanted:
            continue
        if not rec_ws:
            # Older records without a workspace field belong to the
            # focused workspace only when that is the one we are listing.
            focused = None
            if callable(refresh):
                focused = app.get("workspace")
            if focused is None or _workspace_key(focused) != wanted:
                continue
        tid = str(rec.get("thread_id") or "").strip()
        if not tid or tid in seen:
            continue
        seen.add(tid)
        out.append({
            "thread_id": tid,
            "title": titles.get(tid) or tid,
            "run_id": rec.get("run_id"),
            "status": rec.get("status"),
        })
    out.sort(key=lambda row: str(row.get("title") or ""))
    return out


def snapshot(
    workspace: Path,
    *,
    app: Any = None,
    busy_statuses: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    path = Path(workspace).expanduser().resolve()
    kind, enabled = modestore.resolve_workspace_kind(path)
    wiki_dir = path / "wiki"
    location = str(wiki_dir) if enabled else None
    runs = active_runs_for(app, path, busy_statuses) if app is not None else []
    return {
        "name": path.name,
        "path": str(path),
        "git_branch": gitinfo.current_branch(path),
        "workspace_kind": kind,
        "wiki": {
            "enabled": bool(enabled),
            "location": location,
        },
        "active_runs": runs,
        "preview_servers": [],
    }
