"""HTTP routes and background loop for the project KG health pass.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from aiohttp import web

from switchbay.project_kg_health_pages import validate_page_id

log = logging.getLogger("switchbay.project_kg_health")

TICK_S = 15.0
_bg_tasks: dict[str, asyncio.Task[Any]] = {}


def _workspace_key(workspace: Path) -> str:
    try:
        return str(Path(workspace).resolve())
    except OSError:
        return str(workspace)


def _request_workspace(request: web.Request) -> Path:
    ws = request.match_info.get("ws")
    active = Path(request.app["workspace"])
    if not ws:
        return active
    if ws in {active.name, str(active), active.as_posix()}:
        return active
    candidate = Path(ws)
    if candidate.exists() and candidate.resolve() == active.resolve():
        return active
    raise web.HTTPNotFound(
        text=json.dumps({"error": "workspace not found"}),
        content_type="application/json",
    )


async def handle_project_kg_health_get(request: web.Request) -> web.Response:
    from switchbay import project_kg_health as kgh

    workspace = _request_workspace(request)
    status = await asyncio.to_thread(kgh.public_status, workspace)
    key = _workspace_key(workspace)
    task = _bg_tasks.get(key)
    if task is not None and not task.done():
        status = {**status, "running": True}
    return web.json_response(status)


async def handle_project_kg_health_check_now(request: web.Request) -> web.Response:
    """Start the health pass in the background and return immediately."""
    from switchbay import project_kg_health as kgh

    workspace = _request_workspace(request)
    key = _workspace_key(workspace)
    existing = _bg_tasks.get(key)
    if existing is not None and not existing.done():
        return web.json_response({"ok": True, "started": False, "running": True})

    async def _run() -> None:
        try:
            await asyncio.to_thread(kgh.run_health_pass, workspace)
        except Exception:  # noqa: BLE001
            log.exception("project KG health pass failed")

    task = asyncio.create_task(_run())
    _bg_tasks[key] = task
    return web.json_response({"ok": True, "started": True, "running": True})


async def handle_project_kg_current_state(request: web.Request) -> web.Response:
    from switchbay import project_kg_health as kgh

    workspace = _request_workspace(request)
    state = await asyncio.to_thread(kgh.read_current_state_for_agents, workspace)
    return web.json_response(state)


async def handle_project_kg_page_state(request: web.Request) -> web.Response:
    from switchbay import project_kg_health as kgh

    workspace = _request_workspace(request)
    page = str(request.query.get("page") or "")
    if validate_page_id(page) is None:
        return web.json_response({"error": "invalid page id"}, status=400)
    body = await asyncio.to_thread(kgh.page_current_state, workspace, page)
    return web.json_response(body)


async def project_kg_health_loop(app: web.Application) -> None:
    from switchbay import project_kg_health as kgh

    try:
        while True:
            ws = app.get("workspace")
            if ws:
                workspace = Path(ws)
                try:
                    due_ready = await asyncio.to_thread(kgh.should_run_scheduled_pass, workspace)
                    if due_ready:
                        await asyncio.to_thread(kgh.run_health_pass, workspace)
                    else:
                        await asyncio.to_thread(kgh.observe_branch, workspace)
                except Exception:  # noqa: BLE001
                    log.exception("project KG health tick failed")
            await asyncio.sleep(TICK_S)
    except asyncio.CancelledError:
        return


def register_routes(app: web.Application) -> None:
    app.router.add_get("/api/wiki/health", handle_project_kg_health_get)
    app.router.add_post("/api/wiki/health/check-now", handle_project_kg_health_check_now)
    app.router.add_get("/api/wiki/health/current-state", handle_project_kg_current_state)
    app.router.add_get("/api/wiki/health/page", handle_project_kg_page_state)
    app.router.add_get("/api/workspaces/{ws}/wiki/health", handle_project_kg_health_get)
    app.router.add_post("/api/workspaces/{ws}/wiki/health/check-now", handle_project_kg_health_check_now)
    app.router.add_get("/api/workspaces/{ws}/wiki/health/current-state", handle_project_kg_current_state)
    app.router.add_get("/api/workspaces/{ws}/wiki/health/page", handle_project_kg_page_state)
