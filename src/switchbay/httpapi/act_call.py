"""The one Act browser for this daemon.

Seats in other processes post here. They do not start their own browser
on the workspace profile. The posted turn (run, attempt, thread, seat)
is bound before the step runs, so recordings and stable keys stay with
that conversation. If the seat disconnects, the batch stops before the
next gated action.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

from aiohttp import web


def _turn_from(body: dict) -> dict:
    raw = body.get("turn")
    return raw if isinstance(raw, dict) else {}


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
    turn = _turn_from(body)
    thread_id = str(turn.get("thread_id") or "")
    if thread_id:
        from switchbay import conversations
        if not await asyncio.to_thread(conversations.thread_exists, workspace, thread_id):
            return web.json_response(
                {"ok": False, "error": "thread does not exist"}, status=400,
            )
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
    act_browser.bind_turn(
        run_id=str(turn.get("run_id") or ""),
        attempt=str(turn.get("attempt") or ""),
        thread_id=thread_id,
        provider=str(turn.get("provider") or ""),
        model=str(turn.get("model") or ""),
        seat=str(turn.get("seat") or thread_id or "rail"),
    )
    from switchbay import thread_modes
    mode_token = thread_modes.bind(thread_id or None)
    gone = threading.Event()
    act_browser.arm_cancel(gone)

    async def watch() -> None:
        while True:
            transport = request.transport
            if transport is None or transport.is_closing():
                gone.set()
                from switchbay import act_browser, permissions, protocol
                from switchbay.httpapi._ns import _daemon_ns
                for req_id in permissions.deny_waiting(act_browser.waiting_id(gone)):
                    await _daemon_ns._broadcast(
                        request.app, protocol.permission_resolved(req_id, "deny"),
                    )
                return
            await asyncio.sleep(0.2)

    watcher = asyncio.create_task(watch())
    try:
        result = await asyncio.to_thread(fn, workspace, payload)
    finally:
        watcher.cancel()
        act_browser.arm_cancel(None)
        thread_modes.unbind(mode_token)
    if not isinstance(result, dict):
        result = {"ok": False, "error": "bad result"}
    return web.json_response(result)
