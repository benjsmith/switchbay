"""The one Act browser for this daemon.

Seats in other processes post here. They do not start their own browser
on the workspace profile.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from aiohttp import web


async def handle_act_call(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    workspace = Path(request.app["workspace"])
    asked = str(body.get("workspace") or "")
    if asked and Path(asked).resolve() != workspace.resolve():
        return web.json_response({"ok": False, "error": "workspace mismatch"}, status=403)
    op = str(body.get("op") or "")
    payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}
    from switchbay import act_browser
    fn = {
        "act_observe": act_browser._observe,
        "act_find": act_browser._find,
        "act_run": act_browser._run_batch,
        "act_tabs": act_browser._tabs,
        "act_stop": act_browser._stop,
    }.get(op)
    if fn is None:
        return web.json_response({"ok": False, "error": "unknown act op"}, status=400)
    result = await asyncio.to_thread(fn, workspace, payload)
    if not isinstance(result, dict):
        result = {"ok": False, "error": "bad result"}
    return web.json_response(result)
