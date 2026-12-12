"""Graph JSON cache, curation history, and the hello payload.

Split out of switchbay.daemon so this concept has its own module.
The daemon re-exports every name; tests that monkeypatch
switchbay.daemon still apply, because patched helpers are read
back through _daemon_ns at call time.

Run: python -m switchbay serve --workspace PATH
"""
from __future__ import annotations

from pathlib import Path
import asyncio
from aiohttp import web
from switchbay import cebridge
from switchbay import curation_history
from switchbay import protocol
from switchbay import wiki_sync
from switchbay import workspaces

from switchbay.httpapi._ns import _daemon_ns

async def handle_curation_history(request: web.Request) -> web.Response:
    """Return the replayable curation timeline for the opening graph
    animation from its cache under <ws>/.workbench/curation-history.json.
    Read-only: the cache is built when a workspace opens and refreshed
    by POST /api/graph/refresh, never by this request."""
    qpath = request.query.get("workspace", "").strip()
    if qpath:
        target = Path(qpath).expanduser().resolve()
        if not target.is_dir() or not workspaces.is_within_home(target):
            return web.json_response({"error": "invalid workspace"}, status=400)
        ws = target
    else:
        ws = request.app["workspace"]
    data = await curation_history.read_cached(ws)
    if data is None:
        return web.json_response(
            {"duration": 15.0, "events": [], "source": "missing"},
        )
    return web.json_response(data)

def _put_graph_cache(app: web.Application, ws_key: str, data: dict) -> None:
    """Store a slimmed graph bundle and drop old workspaces.

    Full page HTML does not belong here (use /api/page). Unbounded
    per-workspace copies of data.json were a plausible path to
    multi-GB RSS on a long-lived daemon.
    """
    wiki_sync.slim_graph_payload(data)
    cache: dict[str, dict] = app.setdefault("graph_data_per_ws", {})
    cache.pop(ws_key, None)
    cache[ws_key] = data
    overflow = len(cache) - _daemon_ns._GRAPH_WS_CAP
    if overflow > 0:
        for k in list(cache)[:overflow]:
            cache.pop(k, None)
    if str(app.get("workspace") and Path(app["workspace"]).resolve()) == ws_key:
        app["graph_data"] = data

def _graph_workspace(request: web.Request) -> Path | web.Response:
    """The workspace a graph request is about: the active one, or the
    ?workspace=<abs-path> the WorkspaceSwitcher warms before a click."""
    qpath = request.query.get("workspace", "").strip()
    if not qpath:
        return request.app["workspace"]
    target = Path(qpath).expanduser().resolve()
    if not target.is_dir() or not workspaces.is_within_home(target):
        return web.json_response({"error": "invalid workspace"}, status=400)
    return target

def _cached_graph(app: web.Application, workspace: Path) -> dict | None:
    """The graph bundle already in memory, else the last data.json on
    disk (json only, no wiki walks). Never builds anything. A bundle
    that came from disk is marked stale so the next refresh rebuilds."""
    ws_key = str(workspace.resolve())
    cache: dict[str, dict] = app.setdefault("graph_data_per_ws", {})
    cached = cache.get(ws_key)
    if cached is not None:
        return cached
    cached = cebridge.read_cached(workspace, enrich=False)
    if cached is not None:
        _put_graph_cache(app, ws_key, cached)
        app.setdefault("graph_enriched_ws", set()).discard(ws_key)
        app.setdefault("graph_stale_ws", set()).add(ws_key)
    return cached

async def handle_graph_data(request: web.Request) -> web.Response:
    """Return the workspace's graph bundle from memory or the last
    data.json on disk. Read-only: it never builds, enriches or starts a
    process. When nothing is cached the answer is 404 with
    needs_build, and the client asks for POST /api/graph/refresh.
    """
    workspace = _graph_workspace(request)
    if isinstance(workspace, web.Response):
        return workspace
    cached = await asyncio.to_thread(_cached_graph, request.app, workspace)
    if cached is None:
        return web.json_response(
            {"error": "no graph built yet", "needs_build": True}, status=404,
        )
    return web.json_response(cached)

async def handle_graph_refresh(request: web.Request) -> web.Response:
    """Bring the graph up to date, stale-while-revalidate.

    With a cached bundle: schedule the disk-truth enrich (once per cold
    load) and, when the bundle came from disk, the heavier kuzu + viewer
    rebuild, then answer 202 at once. Progress is broadcast as
    graph_progress and files_changed tells clients to re-fetch.
    With nothing cached: build synchronously and return the bundle, so a
    first paint never waits on a client-side retry. Large vaults (tens of
    thousands of pages) must never wedge the PWA on first paint.
    """
    workspace = _graph_workspace(request)
    if isinstance(workspace, web.Response):
        return workspace
    ws_key = str(workspace.resolve())
    app = request.app
    cached = await asyncio.to_thread(_cached_graph, app, workspace)
    if cached is None:
        await _daemon_ns._broadcast(app, protocol.graph_progress(
            "build", "Building graph (viewer.sh)…", workspace=ws_key,
        ))
        cached = await cebridge.build(workspace)
        if cached is None:
            await _daemon_ns._broadcast(app, protocol.graph_progress(
                "ready", "Graph unavailable", workspace=ws_key, done=True,
            ))
            return web.json_response(
                {"error": "no wiki/ in workspace, or viewer.sh build failed"},
                status=404,
            )
        _put_graph_cache(app, ws_key, cached)
        app.setdefault("graph_enriched_ws", set()).add(ws_key)
        await _daemon_ns._broadcast(app, protocol.graph_progress(
            "ready", "Graph ready", workspace=ws_key, done=True,
        ))
        asyncio.create_task(_daemon_ns._warm_curation_history(workspace))
        return web.json_response(cached)
    stale: set[str] = app.setdefault("graph_stale_ws", set())
    if ws_key not in app.setdefault("graph_enriched_ws", set()):
        asyncio.create_task(_daemon_ns._enrich_graph_cache(app, ws_key))
    if ws_key in stale:
        # Stale-while-revalidate: the bundle came from disk, so let the
        # heavier rebuild catch kuzu edges up. Enrich finishes first and
        # paints a fresher node set; the rebuild may take longer.
        stale.discard(ws_key)
        asyncio.create_task(_daemon_ns._refresh_graph_cache(app, ws_key))
    asyncio.create_task(_daemon_ns._warm_curation_history(workspace))
    return web.json_response({"status": "revalidating"}, status=202)

async def handle_graph_rebuild(request: web.Request) -> web.Response:
    workspace: Path = request.app["workspace"]
    data = await cebridge.build(workspace)
    if data is None:
        return web.json_response(
            {"error": "viewer.sh build failed"}, status=500
        )
    _put_graph_cache(request.app, str(workspace.resolve()), data)
    _daemon_ns._log_event(
        request.app, "curation",
        f"manual graph rebuild (pages={len(data.get('pages') or {})})",
        source="cebridge", actor="user",
        payload={"trigger": "manual"},
    )
    return web.json_response(data)
