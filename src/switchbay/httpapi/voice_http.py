"""Voice chat routes.

``GET /api/voice/plan`` only reads the headline model and the saved
key. It does not open a socket. ``POST /api/voice/session`` marks the
call up or down in memory so the model warning can name voice.
``GET /ws/voice`` relays audio only when the plan says native.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import json
import logging

from aiohttp import web

from switchbay import act_policy, voice_realtime, voice_talk
from switchbay.httpapi._ns import _daemon_ns
from switchbay.httpapi.permissions import _policy_view_thread

log = logging.getLogger("switchbay.daemon")


async def handle_voice_plan_get(request: web.Request) -> web.Response:
    workspace = _daemon_ns._workspace_from_request(request)
    if isinstance(workspace, web.Response):
        return workspace
    thread_id = _policy_view_thread(request)
    return web.json_response(voice_talk.assemble(workspace, thread_id).public())


async def handle_voice_session_post(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid json"}, status=400)
    if not isinstance(body, dict) or "active" not in body:
        return web.json_response({"error": "active required"}, status=400)
    workspace = _daemon_ns._workspace_from_request(request, body)
    if isinstance(workspace, web.Response):
        return workspace
    thread_id = _policy_view_thread(request, body)
    voice_talk.set_active(workspace, thread_id, bool(body.get("active")))
    return web.json_response(voice_talk.assemble(workspace, thread_id).public())


async def handle_voice_ws(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=20.0)
    await ws.prepare(request)
    try:
        await _run_voice_ws(request, ws)
    finally:
        if not ws.closed:
            await ws.close()
    return ws


async def _run_voice_ws(
    request: web.Request, ws: web.WebSocketResponse,
) -> None:
    workspace = _daemon_ns._workspace_from_request(request)
    if isinstance(workspace, web.Response):
        await ws.send_json({
            "type": "voice.status",
            "path": "browser",
            "bill": "none",
            "status": "Speaking through the browser.",
            "warning": None,
        })
        return
    thread_id = _policy_view_thread(request)
    current = voice_talk.assemble(workspace, thread_id)
    if current.path != "native":
        await ws.send_json({"type": "voice.status", **current.public()})
        return
    key = voice_talk.settings_key()
    if not key:
        await ws.send_json({
            "type": "voice.status",
            "path": "browser",
            "bill": "none",
            "status": (
                "Speaking through the browser. Native voice needs an xAI "
                "key saved in Settings. An API key in the environment is "
                "not used."
            ),
            "warning": current.warning,
            "provider": current.provider,
            "model": current.model,
            "realtime_model": None,
        })
        return
    try:
        session, upstream = await voice_realtime.connect_upstream(
            voice_realtime.upstream_url(),
            voice_realtime.auth_headers(key),
        )
    except voice_realtime.VoiceConnectError:
        log.info("native voice connect failed")
        await ws.send_json({
            "type": "voice.status",
            "path": "browser",
            "bill": "none",
            "status": (
                "Native voice did not connect. Speaking through the "
                "browser. The key was not sent to the page."
            ),
            "warning": current.warning,
            "provider": current.provider,
            "model": current.model,
            "realtime_model": None,
        })
        return
    try:
        browser_on, computer_on = act_policy.flags_for(workspace, thread_id)
        await upstream.send_str(json.dumps(voice_realtime.session_update(
            voice_realtime.instructions_for(
                current.model, browser=browser_on, computer=computer_on,
            ),
        )))
        await ws.send_json({"type": "voice.ready", **current.public()})
        await voice_realtime.relay(ws, upstream)
    finally:
        await session.close()
