"""Thrusters easter-egg routes.

The Mars Hopper game is not vendored. The in-app tab frames the public
page at https://benjsmith.github.io/mars-hopper/.

Run: python -m switchbay serve --workspace PATH
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
import asyncio
from aiohttp import web
from switchbay import protocol
from switchbay import tabstore

from switchbay.httpapi._ns import _daemon_ns

# ── Easter egg: Mars Hopper (Settings → "fire thrusters?") ──────────


async def handle_thrusters_get(request: web.Request) -> web.Response:
    """Whether the Hopper easter-egg tab is currently armed."""
    workspace: Path = request.app["workspace"]
    armed = await asyncio.to_thread(tabstore.thrusters_tab_present, workspace)
    return web.json_response({"armed": armed})


async def handle_thrusters_post(request: web.Request) -> web.Response:
    """Arm or cut thrusters — open/close the temporary Hopper tab.
    Body: `{armed: bool}`."""
    workspace: Path = request.app["workspace"]
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    want = bool(body.get("armed"))
    if want:
        await asyncio.to_thread(tabstore.add_thrusters_tab, workspace)
        await _daemon_ns._broadcast(request.app, _daemon_ns._hello_payload(request.app))
        await _daemon_ns._broadcast(
            request.app, protocol.custom({"type": "open_thrusters"}))
        return web.json_response({"ok": True, "armed": True})
    removed = await asyncio.to_thread(tabstore.remove_thrusters_tab, workspace)
    if removed:
        await _daemon_ns._broadcast(request.app, _daemon_ns._hello_payload(request.app))
        await _daemon_ns._broadcast(request.app, protocol.nav("graph", {}, "Graph"))
    return web.json_response({"ok": True, "armed": False, "removed": removed})


async def handle_thrusters_close(request: web.Request) -> web.Response:
    """Hopper tab close — same as cutting thrusters."""
    workspace: Path = request.app["workspace"]
    removed = await asyncio.to_thread(tabstore.remove_thrusters_tab, workspace)
    if removed:
        await _daemon_ns._broadcast(request.app, _daemon_ns._hello_payload(request.app))
        await _daemon_ns._broadcast(request.app, protocol.nav("graph", {}, "Graph"))
    return web.json_response({"ok": True, "removed": removed})
