"""Local /ws/voice session: binary 16 kHz PCM in, transcripts and 24 kHz PCM out."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from aiohttp import WSMsgType, web

from .runtime import make_stt, make_tts
from .splitter import split_sentences

log = logging.getLogger("switchbay.voice")

_MAX_FRAME = 64_000


async def run_local_session(
    ws: web.WebSocketResponse,
    *,
    dictate: bool = False,
    ready: dict[str, Any] | None = None,
) -> None:
    stt = make_stt()
    tts = None if dictate else make_tts()
    speak_task: asyncio.Task[None] | None = None
    try:
        payload = {"type": "voice.ready", "path": "local", "bill": "none"}
        if ready:
            payload.update(ready)
        payload["tts"] = bool(tts and tts.available())
        payload["dictate"] = dictate
        await ws.send_json(payload)
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                frame = msg.data or b""
                if not frame or len(frame) > _MAX_FRAME:
                    continue
                events = await asyncio.to_thread(stt.feed, frame)
                for event in events:
                    if event.kind == "vad":
                        await ws.send_json({
                            "type": "voice.vad",
                            "speech": bool(event.speech),
                        })
                    elif event.kind == "partial" and event.text:
                        await ws.send_json({
                            "type": "voice.partial",
                            "text": event.text,
                        })
                    elif event.kind == "final" and event.text:
                        await ws.send_json({
                            "type": "voice.final",
                            "text": event.text,
                        })
                continue
            if msg.type != WSMsgType.TEXT:
                if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.ERROR):
                    break
                continue
            try:
                body = json.loads(msg.data)
            except json.JSONDecodeError:
                continue
            if not isinstance(body, dict):
                continue
            kind = str(body.get("type") or "")
            if kind == "flush":
                for event in await asyncio.to_thread(stt.flush):
                    if event.text:
                        await ws.send_json({
                            "type": "voice.final",
                            "text": event.text,
                        })
            elif kind == "speak" and not dictate:
                text = str(body.get("text") or "").strip()
                if speak_task and not speak_task.done():
                    if tts:
                        tts.cancel()
                    speak_task.cancel()
                speak_task = asyncio.create_task(_speak(ws, tts, text))
            elif kind in ("cancel", "pause"):
                if tts:
                    tts.cancel()
                if speak_task and not speak_task.done():
                    speak_task.cancel()
                    speak_task = None
                await ws.send_json({"type": "voice.tts.paused"})
            elif kind == "resume":
                await ws.send_json({"type": "voice.tts.resumed"})
    finally:
        if speak_task and not speak_task.done():
            speak_task.cancel()
        try:
            stt.close()
        except Exception:
            pass
        if tts is not None:
            try:
                tts.close()
            except Exception:
                pass


async def _speak(ws: web.WebSocketResponse, tts, text: str) -> None:
    if not text:
        await ws.send_json({"type": "voice.tts.end", "fallback": True})
        return
    if tts is None or not tts.available():
        await ws.send_json({
            "type": "voice.tts.fallback",
            "text": text,
            "sentences": split_sentences(text),
        })
        return
    try:
        chunks = await asyncio.to_thread(lambda: list(tts.synthesize(text)))
    except Exception:
        log.info("local tts failed")
        await ws.send_json({
            "type": "voice.tts.fallback",
            "text": text,
            "sentences": split_sentences(text),
        })
        return
    await ws.send_json({"type": "voice.tts.start", "rate": 24000})
    for chunk in chunks:
        if ws.closed:
            return
        await ws.send_bytes(chunk)
    await ws.send_json({"type": "voice.tts.end", "fallback": False})
