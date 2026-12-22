"""Read and update per-workspace project-KG wiki.sources settings.

GET is read-only. POST and PATCH persist through modestore.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from aiohttp import web

from switchbay import modestore
from switchbay import project_kg_sources as pks


async def handle_wiki_sources_get(request: web.Request) -> web.Response:
    workspace: Path = request.app["workspace"]
    try:
        await asyncio.to_thread(modestore.load_for_write, workspace)
        body = await asyncio.to_thread(pks.sources_public_view, workspace)
    except modestore.ModeFileUnreadable as exc:
        return web.json_response(
            {"error": "mode.json unreadable", "path": str(exc.path)},
            status=409,
        )
    return web.json_response(body)


async def _read_sources_body(request: web.Request) -> dict | web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "JSON object required"}, status=400)
    raw = body.get("sources", body)
    if not isinstance(raw, dict):
        return web.json_response({"error": "sources must be an object"}, status=400)
    return raw


async def handle_wiki_sources_set(request: web.Request) -> web.Response:
    parsed = await _read_sources_body(request)
    if isinstance(parsed, web.Response):
        return parsed
    workspace: Path = request.app["workspace"]
    try:
        current = await asyncio.to_thread(pks.load_wiki_sources, workspace)
        merged = pks.sanitize_wiki_sources(parsed, base=current, partial=True)
    except pks.WikiSourcesError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    except modestore.ModeFileUnreadable as exc:
        return web.json_response(
            {"error": "mode.json unreadable", "path": str(exc.path)},
            status=409,
        )

    if merged.get(pks.SOURCE_GITHUB_PR_EVIDENCE):
        allowed, reason = pks.github_pr_fetch_allowed()
        if not allowed:
            return web.json_response(
                {"error": reason, "code": "github_pr"},
                status=403,
            )

    try:
        await asyncio.to_thread(pks.save_wiki_sources, workspace, merged, partial=False)
    except modestore.ModeFileUnreadable as exc:
        return web.json_response(
            {"error": "mode.json unreadable", "path": str(exc.path)},
            status=409,
        )
    except OSError as exc:
        return web.json_response(
            {"error": f"could not write mode.json: {exc}"}, status=500,
        )
    body = await asyncio.to_thread(pks.sources_public_view, workspace)
    return web.json_response(body)
