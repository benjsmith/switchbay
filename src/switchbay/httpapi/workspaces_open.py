"""Open/switch workspace and database introspect routes.

Split out of switchbay.daemon so this concept has its own module.
The daemon re-exports every name; tests that monkeypatch
switchbay.daemon still apply, because patched helpers are read
back through _daemon_ns at call time.

Run: python -m switchbay serve --workspace PATH
"""
from __future__ import annotations

from pathlib import Path
import asyncio
import json
import logging
import os
import sqlite3
from aiohttp import web
from switchbay import app_settings
from switchbay import ce_viewer_supervisor
from switchbay import cebridge
from switchbay import dbintrospect
from switchbay import external_editor
from switchbay import modestore
from switchbay import project_kg
from switchbay import protocol
from switchbay import share
from switchbay import workspace_overview
from switchbay import workspaces

from switchbay.httpapi._ns import _daemon_ns

log = logging.getLogger("switchbay.daemon")

async def handle_workspaces_get(request: web.Request) -> web.Response:
    return web.json_response({
        **workspaces.load(),
        "archived": workspaces.load_archived(),
    })


async def handle_workspace_overview(request: web.Request) -> web.Response:
    """Read-only overview of the focused (or named) workspace."""
    default: Path = request.app["workspace"]
    raw = request.query.get("workspace")
    resolved = workspace_overview.registered_workspace(
        raw, default=default, workspaces_mod=workspaces,
    )
    if isinstance(resolved, tuple):
        body, status = resolved
        return web.json_response(body, status=status)
    target = resolved
    from switchbay.httpapi.threads import _refresh_pty_statuses
    _refresh_pty_statuses(request.app)
    payload = await asyncio.to_thread(
        workspace_overview.snapshot,
        target,
        app=request.app,
        busy_statuses=_daemon_ns._ORCH_BUSY_STATUSES,
    )
    return web.json_response(payload)


async def handle_workspace_open_editor(request: web.Request) -> web.Response:
    """Open a registered workspace folder in the configured external IDE."""
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid json"}, status=400)
    if body is None:
        body = {}
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid json"}, status=400)
    default: Path = request.app["workspace"]
    raw_path: str | None = None
    if "path" in body:
        if body.get("path") is not None and not isinstance(body.get("path"), str):
            return web.json_response({"error": "path must be a string"}, status=400)
        raw_path = body.get("path")
    elif "workspace" in body:
        if (
            body.get("workspace") is not None
            and not isinstance(body.get("workspace"), str)
        ):
            return web.json_response(
                {"error": "workspace must be a string"}, status=400,
            )
        raw_path = body.get("workspace")
    elif "workspace" in request.query:
        raw_path = request.query.get("workspace")
    resolved = workspace_overview.registered_workspace(
        raw_path, default=default, workspaces_mod=workspaces,
    )
    if isinstance(resolved, tuple):
        err_body, status = resolved
        return web.json_response(err_body, status=status)
    target = resolved
    cfg, saved_error = app_settings.read_editor_external()
    if saved_error:
        return web.json_response({"error": saved_error}, status=409)
    try:
        result = await external_editor.launch(cfg, target)
    except external_editor.EditorError as exc:
        return web.json_response({"error": exc.message}, status=exc.status)
    return web.json_response({**result, "path": str(target)})

async def handle_workspaces_add(request: web.Request) -> web.Response:
    """Register a directory as a workspace, optionally running CE setup.sh.

    Body: {path, init?: bool}. Wiki scaffolding is opt-in: setup.sh runs
    only when `init` is true. A folder without `wiki/` opens as a plain
    workspace and is left untouched on disk.
    """
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid json"}, status=400)
    raw = str(body.get("path", "")).strip()
    if not raw:
        return web.json_response({"error": "missing path"}, status=400)
    if share.looks_like_repo_ref(raw):
        # D3 install path: a GitHub URL / owner-repo shorthand clones
        # into the workspaces home, then registers like any folder.
        dest = app_settings.workspaces_home_path() / share.repo_dir_name(raw)
        try:
            await share.clone(raw, dest)
        except share.ShareError as e:
            return web.json_response({"error": str(e)}, status=400)
        _daemon_ns._log_event(
            request.app, "exec", f"workspace cloned: {raw} → {dest}",
            source="share", actor="user",
            payload={"ref": raw, "dest": str(dest)},
        )
        raw = str(dest)
    path = Path(raw).expanduser()
    if not path.is_absolute():
        return web.json_response({"error": "path must be absolute"}, status=400)
    if not path.is_dir():
        return web.json_response({"error": "path is not a directory"}, status=400)
    if not workspaces.is_within_home(path):
        return web.json_response(
            {"error": f"workspaces must live inside {workspaces.home_label()}"},
            status=400,
        )
    if not os.access(path, os.W_OK):
        return web.json_response(
            {"error": "path is not writable by the current user"}, status=400
        )
    from switchbay.federation.boundary import TrustBoundaryError, require
    try:
        require(path)
    except TrustBoundaryError as exc:
        return web.json_response({"error": str(exc)}, status=400)

    if bool(body.get("init")):
        ok, output = await cebridge.setup(path)
        if not ok:
            return web.json_response(
                {"error": "setup.sh failed", "detail": output}, status=500
            )
        try:
            await asyncio.to_thread(modestore.set_wiki_enabled, path, True)
        except modestore.ModeFileUnreadable as exc:
            return web.json_response(
                {"error": "mode.json unreadable", "path": str(exc.path)},
                status=409,
            )

    registered = {
        str(Path(str(raw_path)).expanduser().resolve())
        for raw_path in (workspaces.load().get("paths") or [])
    }
    first = str(path.resolve()) not in registered
    from switchbay import meta_ontology_seed, product_select
    if first and product_select.workspace_record(path) is None:
        from switchbay.httpapi.products import _apply_profile_wiki_default
        await asyncio.to_thread(product_select.apply_new_workspace, path)
        if bool(body.get("init")):
            await asyncio.to_thread(_apply_profile_wiki_default, path)
        await asyncio.to_thread(meta_ontology_seed.write_if_absent, path)
    elif bool(body.get("init")):
        from switchbay.httpapi.products import _apply_profile_wiki_default
        await asyncio.to_thread(_apply_profile_wiki_default, path)
        await asyncio.to_thread(meta_ontology_seed.write_if_absent, path)

    await _daemon_ns._activate(request.app, path)
    return web.json_response({"ok": True, "workspaces": workspaces.load()})


def _optional_store_fields(body: dict) -> tuple[str | None, str | None] | web.Response:
    store = body.get("store")
    path = body.get("path")
    if store is not None and not isinstance(store, str):
        return web.json_response({"error": "store must be a string"}, status=400)
    if path is not None and not isinstance(path, str):
        return web.json_response({"error": "path must be a string"}, status=400)
    return store, path


async def handle_project_kg_get(request: web.Request) -> web.Response:
    """Inspect the companion project-intelligence graph for this workspace."""
    workspace: Path = request.app["workspace"]
    raw = request.query.get("workspace")
    if raw:
        resolved = workspace_overview.registered_workspace(
            raw, default=workspace, workspaces_mod=workspaces,
        )
        if isinstance(resolved, tuple):
            err_body, status = resolved
            return web.json_response(err_body, status=status)
        workspace = resolved
    try:
        payload = await asyncio.to_thread(project_kg.public_status, workspace)
    except project_kg.ProjectKgError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response(payload)


async def handle_workspace_wiki_set(request: web.Request) -> web.Response:
    """Enable or disable the wiki for the active workspace.

    Body: {enabled: bool, store?: "state"|"repo", path?: str}.
    Enabling a plain coding workspace attaches the companion KG
    outside git. Existing in-repo wiki workspaces keep setup.sh in
    the workspace folder. Disabling hides wiki surfaces and leaves
    existing wiki files on disk.
    """
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid json"}, status=400)
    if not isinstance(body, dict) or "enabled" not in body:
        return web.json_response({"error": "enabled required"}, status=400)
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        return web.json_response(
            {"error": "enabled must be a JSON boolean"}, status=400,
        )
    store_fields = _optional_store_fields(body)
    if isinstance(store_fields, web.Response):
        return store_fields
    store_mode, store_path = store_fields
    workspace: Path = request.app["workspace"]
    locks: dict[str, asyncio.Lock] = request.app.setdefault("wiki_toggle_locks", {})
    try:
        key = str(workspace.resolve())
    except OSError:
        key = str(workspace)
    lock = locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        locks[key] = lock
    setup_ran = False
    async with lock:
        companion = enabled and not project_kg.is_in_repo_wiki_workspace(workspace)
        setup_target = workspace
        if companion:
            try:
                setup_target = await asyncio.to_thread(
                    project_kg.prepare_store,
                    workspace,
                    store=store_mode,
                    path=store_path,
                )
            except project_kg.ProjectKgError as exc:
                return web.json_response({"error": str(exc)}, status=400)
        needs_setup = enabled and (
            not (setup_target / "wiki").is_dir()
            or (
                companion
                and not (
                    (setup_target / ".venv" / "bin" / "python").is_file()
                    or (setup_target / ".venv" / "bin" / "python3").is_file()
                    or (setup_target / ".venv" / "Scripts" / "python.exe").is_file()
                )
            )
        )
        if needs_setup:
            ok, output = await cebridge.setup(setup_target)
            setup_ran = True
            if not ok:
                return web.json_response(
                    {"error": "setup.sh failed", "detail": output}, status=500
                )
        try:
            if companion:
                mode = await asyncio.to_thread(
                    project_kg.record_wiki_store,
                    workspace,
                    enabled=True,
                    store=store_mode,
                    path=store_path,
                )
            else:
                mode = await asyncio.to_thread(
                    modestore.set_wiki_enabled, workspace, enabled,
                )
        except modestore.ModeFileUnreadable as exc:
            return web.json_response(
                {
                    "error": "mode.json unreadable",
                    "path": str(exc.path),
                    "setup_ran": setup_ran,
                },
                status=409,
            )
        except project_kg.ProjectKgError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except OSError as exc:
            return web.json_response(
                {"error": f"could not write mode.json: {exc}"}, status=500,
            )
        if enabled:
            from switchbay import meta_ontology_seed
            await asyncio.to_thread(
                meta_ontology_seed.offer_after_explicit_action, workspace,
            )
        viewer_started = None
        viewer_error = None
        if enabled:
            try:
                started = await asyncio.to_thread(
                    ce_viewer_supervisor.start, workspace,
                )
            except OSError as exc:
                log.exception("CE viewer start after wiki enable failed")
                viewer_started = False
                viewer_error = str(exc)
            else:
                if isinstance(started, dict) and started.get("ok") is False:
                    viewer_started = False
                    viewer_error = str(
                        started.get("error") or "CE viewer failed to start"
                    )
                else:
                    viewer_started = True
    await _daemon_ns._broadcast(request.app, _daemon_ns._hello_payload(request.app))
    await _daemon_ns._broadcast(request.app, protocol.files_changed())
    status = await asyncio.to_thread(project_kg.public_status, workspace)
    payload = {
        "ok": True,
        "workspace_kind": mode.get("workspace_kind"),
        "wiki": {**(mode.get("wiki") or {}), **{
            "location": status.get("location"),
            "companion": status.get("companion"),
            "repo_key": status.get("repo_key"),
            "store": status.get("store"),
            "path": status.get("path"),
            "worktree_path": status.get("worktree_path"),
            "branch": status.get("branch"),
        }},
        "project_kg": status,
        "mode": await asyncio.to_thread(_daemon_ns._compose_mode, workspace),
    }
    if enabled:
        payload["viewer_started"] = bool(viewer_started)
        if viewer_error:
            payload["viewer_error"] = viewer_error
    return web.json_response(payload)

async def handle_workspaces_switch(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid json"}, status=400)
    raw = str(body.get("path", "")).strip()
    path = Path(raw).expanduser()
    if not path.is_absolute() or not path.is_dir():
        return web.json_response({"error": "invalid workspace path"}, status=400)
    if not workspaces.is_within_home(path):
        return web.json_response(
            {"error": f"workspaces must live inside {workspaces.home_label()}"},
            status=400,
        )
    if not os.access(path, os.W_OK):
        return web.json_response(
            {"error": "path is not writable by the current user"}, status=400
        )
    from switchbay.federation.boundary import TrustBoundaryError, require
    try:
        require(path)
    except TrustBoundaryError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    lock = request.app.setdefault("workspace_switch_lock", asyncio.Lock())
    async with lock:
        client_id = str(body.get("client_id") or "").strip()
        client_seq = body.get("seq")
        if client_id and isinstance(client_seq, int):
            seen: dict[str, int] = request.app.setdefault("workspace_client_seq", {})
            last = int(seen.get(client_id) or 0)
            if client_seq < last:
                return web.json_response(
                    {"ok": False, "stale": True, "error": "stale switch"},
                    status=409,
                )
            seen.pop(client_id, None)
            seen[client_id] = client_seq
            while len(seen) > 128:
                seen.pop(next(iter(seen)))
        await _daemon_ns._activate(request.app, path)
    return web.json_response({"ok": True, "workspaces": workspaces.load()})

async def handle_db_introspect(request: web.Request) -> web.Response:
    """List tables/views in a workspace SQLite file. Used by the Table
    tab when DuckDB-WASM's sqlite extension can't ATTACH the file
    cleanly (vec0 / fts5 / similar)."""
    workspace: Path = request.app["workspace"]
    rel = request.query.get("path", "")
    target = _daemon_ns._safe_resolve(workspace, rel)
    if target is None or not target.is_file():
        return web.json_response({"error": "not found"}, status=404)
    try:
        # sqlite open + schema query — off-thread so the Table tab's
        # introspect can't block the loop (sqlite I/O + iCloud reads).
        result = await asyncio.to_thread(dbintrospect.introspect, target)
        return web.json_response(result)
    except (sqlite3.DatabaseError, sqlite3.OperationalError, OSError) as e:
        return web.json_response({"error": str(e)}, status=400)

async def handle_db_query(request: web.Request) -> web.Response:
    """Run a read-only SQL query against a workspace SQLite file via the
    daemon's stock `sqlite3` (no extension loading required). The
    fallback path for DBs that DuckDB-WASM can't query."""
    workspace: Path = request.app["workspace"]
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid json"}, status=400)
    rel = str(body.get("path", ""))
    sql = str(body.get("sql", "")).strip()
    if not sql:
        return web.json_response({"error": "sql required"}, status=400)
    target = _daemon_ns._safe_resolve(workspace, rel)
    if target is None or not target.is_file():
        return web.json_response({"error": "not found"}, status=404)
    try:
        result = await asyncio.to_thread(dbintrospect.run_query, target, sql)
        # Compact summary for the rail log: first ~80 chars of the SQL
        # plus the row count so recall_rail surfaces meaningful hits.
        snippet = sql[:80].replace("\n", " ")
        n = len(result.get("rows") or [])
        _daemon_ns._log_event(
            request.app, "sql",
            f"{rel}: {snippet} → {n} row{'s' if n != 1 else ''}",
            source="duckdb", actor="user",
            payload={"path": rel, "sql": sql, "rows": n},
        )
        return web.json_response(result)
    except (sqlite3.DatabaseError, sqlite3.OperationalError, OSError) as e:
        return web.json_response({"error": str(e)}, status=400)
