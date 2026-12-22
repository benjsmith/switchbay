"""Read-only workspace overview snapshot.

Returns folder identity, git branch, wiki status, active runs, and the
(currently empty) preview-server list. Never writes inside the
workspace and never runs ``git status``.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any

from . import app_settings
from . import conversations
from . import gitinfo
from . import modestore
from . import project_kg
from . import statedir

log = logging.getLogger("switchbay.workspace_overview")


def registered_workspace(raw: str | None, *, default: Path, workspaces_mod: Any) -> Path | tuple[dict[str, str], int]:
    """Resolve a workspace path that must already be registered.

    Returns the path, or ``({error}, status)`` for the HTTP handler.
    """
    text = raw.strip() if isinstance(raw, str) else ""
    path = Path(text).expanduser() if text else Path(default)
    try:
        resolved = path.resolve()
    except OSError:
        return {"error": "invalid workspace path"}, 400
    if not resolved.is_dir():
        return {"error": "workspace not found"}, 404
    registered = set()
    for entry in workspaces_mod.load().get("paths") or []:
        try:
            registered.add(str(Path(entry).expanduser().resolve()))
        except OSError:
            registered.add(str(entry))
    try:
        focused = str(Path(default).expanduser().resolve())
    except OSError:
        focused = str(default)
    registered.add(focused)
    if str(resolved) not in registered:
        return {"error": "workspace is not registered"}, 404
    if not workspaces_mod.is_within_home(resolved):
        return {
            "error": f"workspaces must live inside {workspaces_mod.home_label()}",
        }, 400
    return resolved


def _workspace_key(path: Path | str) -> str:
    try:
        return str(Path(path).expanduser().resolve())
    except OSError:
        return str(path).rstrip("/")


def _thread_titles(workspace: Path) -> tuple[dict[str, str], str | None]:
    """Titles for threads that already have a conversations DB.

    Opening a missing DB would create files, so a missing DB yields no
    titles. SQLite and OS errors are logged and reported, not swallowed.
    """
    local = app_settings.get_rail_history_local()
    db = statedir.conversations_db(workspace, local=local)
    if not db.is_file():
        return {}, None
    titles: dict[str, str] = {}
    try:
        rows = conversations.list_threads(
            workspace, limit=1000, include_empty=True,
        )
    except (sqlite3.Error, OSError) as exc:
        log.exception("overview thread titles failed for %s", workspace)
        return {}, str(exc)
    for row in rows:
        tid = str(row.get("thread_id") or "")
        if not tid:
            continue
        title = str(row.get("title") or "").strip()
        titles[tid] = title or tid
    return titles, None


def active_runs_for(
    app: Any,
    workspace: Path,
    busy_statuses: tuple[str, ...] | list[str],
) -> tuple[list[dict[str, Any]], str | None]:
    """Threads in this workspace that currently have a busy run."""
    refresh = getattr(app, "get", None)
    runs: dict[str, dict[str, Any]]
    if callable(refresh):
        runs = app.get("runs") or {}
    else:
        runs = {}
    wanted = _workspace_key(workspace)
    busy = set(busy_statuses)
    titles, titles_error = _thread_titles(workspace)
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
    return out, titles_error


def _preview_issues(workspace: Path) -> list[dict[str, Any]]:
    from . import preview_manifest
    loaded = preview_manifest.load_preview_manifest(workspace)
    return [issue.as_dict() for issue in loaded.issues]


def _preview_servers(workspace: Path, app: Any) -> list[dict[str, Any]]:
    from . import preview_manifest
    loaded = preview_manifest.load_preview_manifest(workspace)
    runtime = None
    if app is not None:
        getter = getattr(app, "get", None)
        if callable(getter):
            runtime = getter("preview_runtime")
    out: list[dict[str, Any]] = []
    for entry in loaded.servers:
        if runtime is not None and hasattr(runtime, "snapshot_server"):
            out.append(runtime.snapshot_server(workspace, entry))
        else:
            out.append({
                "id": entry["id"],
                "title": entry.get("title") or entry["id"],
                "default": loaded.default_server_id == entry["id"],
                "state": "stopped",
            })
    return out


def snapshot(
    workspace: Path,
    *,
    app: Any = None,
    busy_statuses: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    path = Path(workspace).expanduser().resolve()
    kind = modestore.workspace_kind(path)
    enabled = modestore.wiki_enabled(path)
    kg = project_kg.public_status(path)
    location = kg.get("location") if enabled else None
    runs: list[dict[str, Any]] = []
    titles_error = None
    if app is not None:
        runs, titles_error = active_runs_for(app, path, busy_statuses)
    payload = {
        "name": path.name,
        "path": str(path),
        "git_branch": gitinfo.current_branch(path),
        "workspace_kind": kind,
        "wiki": {
            "enabled": enabled,
            "location": location,
        },
        "project_kg": kg,
        "active_runs": runs,
        "preview_servers": _preview_servers(path, app),
        "preview_validation_issues": _preview_issues(path),
    }
    if titles_error:
        payload["titles_error"] = titles_error
    return payload
