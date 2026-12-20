"""Voice chat routes.

``POST /api/voice/session`` marks the call up or down in memory so
the model warning can name voice. It is not a GET: resolving the
headline provider can ask a subscription CLI whether it is signed
in, and a plain GET must not start a process.
``GET /ws/voice`` relays native audio, runs the local STT/TTS
session, or tells the page to stay on the browser path.
When that socket closes, the call flag for its thread is cleared.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import asyncio
import json
import logging

from aiohttp import web

from switchbay import act_policy, admin_policy, voice_realtime, voice_talk
from switchbay.httpapi._ns import _daemon_ns
from switchbay.httpapi.permissions import _policy_view_thread
from switchbay.voice import models as voice_models
from switchbay.voice.session import run_local_session

log = logging.getLogger("switchbay.daemon")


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
    plan = voice_talk.assemble(workspace, thread_id).public()
    plan["thread_id"] = thread_id
    plan["local"] = await asyncio.to_thread(voice_models.status_payload)
    return web.json_response(plan)


async def handle_voice_models_get(request: web.Request) -> web.Response:
    del request
    payload = await asyncio.to_thread(voice_models.status_payload)
    return web.json_response(payload)


async def handle_voice_models_download(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    if not voice_models.download_allowed():
        return web.json_response(
            {"error": admin_policy.feature_error("local_voice_download")},
            status=403,
        )
    model_id = body.get("model")
    try:
        payload = await asyncio.to_thread(
            voice_models.ensure_models,
            model_id=str(model_id) if model_id else None,
        )
    except PermissionError as exc:
        return web.json_response({"error": str(exc)}, status=403)
    except Exception as exc:  # noqa: BLE001 — download failures stay on this response
        log.info("voice model download failed: %s", exc)
        return web.json_response({"error": str(exc)}, status=500)
    return web.json_response(payload)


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
    thread_id: str | None = None
    dictate = str(request.rel_url.query.get("dictate") or "") in ("1", "true")
    if isinstance(workspace, web.Response):
        await ws.send_json({
            "type": "voice.status",
            "path": "browser",
            "bill": "none",
            "status": "Speaking through the browser.",
            "warning": None,
        })
        return
    try:
        await _relay_voice(request, ws, workspace, dictate=dictate)
    finally:
        thread_id = _policy_view_thread(request)
        if not dictate:
            voice_talk.set_active(workspace, thread_id, False)


async def _relay_voice(
    request: web.Request, ws: web.WebSocketResponse, workspace,
    *,
    dictate: bool = False,
) -> None:
    thread_id = _policy_view_thread(request)
    current = voice_talk.assemble(workspace, thread_id)
    if dictate:
        if voice_models.stt_ready() or current.path == "local":
            await run_local_session(ws, dictate=True, ready=current.public())
            return
        await ws.send_json({"type": "voice.status", **current.public()})
        return
    if current.path == "local":
        try:
            await run_local_session(ws, dictate=False, ready=current.public())
        except Exception:
            log.info("local voice session failed")
            await ws.send_json({
                "type": "voice.status",
                "path": "browser",
                "bill": "none",
                "status": (
                    "Local voice did not start. Speaking through the browser."
                ),
                "warning": current.warning,
            })
        return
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
