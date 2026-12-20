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
    speak_q: asyncio.Queue[tuple[int, str] | None] = asyncio.Queue()
    worker: asyncio.Task[None] | None = None
    speak_gen = 0

    async def speak_worker() -> None:
        while True:
            item = await speak_q.get()
            if item is None:
                return
            gen, text = item
            if gen != speak_gen:
                continue
            await _speak(ws, tts, text, gen, lambda: speak_gen)

    def drain_queue() -> None:
        while True:
            try:
                speak_q.get_nowait()
            except asyncio.QueueEmpty:
                break

    try:
        payload = {"type": "voice.ready", "path": "local", "bill": "none"}
        if ready:
            payload.update(ready)
        payload["tts"] = bool(tts and tts.available())
        payload["dictate"] = dictate
        await ws.send_json(payload)
        if not dictate:
            worker = asyncio.create_task(speak_worker())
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
                if text:
                    await speak_q.put((speak_gen, text))
            elif kind in ("cancel", "pause"):
                speak_gen += 1
                drain_queue()
                if tts:
                    tts.cancel()
                await ws.send_json({"type": "voice.tts.paused"})
            elif kind == "resume":
                await ws.send_json({"type": "voice.tts.resumed"})
    finally:
        speak_gen += 1
        drain_queue()
        if worker is not None:
            await speak_q.put(None)
            try:
                await asyncio.wait_for(worker, timeout=2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                worker.cancel()
        try:
            stt.close()
        except Exception:
            log.info("stt close failed", exc_info=True)
        if tts is not None:
            try:
                tts.close()
            except Exception:
                log.info("tts close failed", exc_info=True)


async def _speak(ws, tts, text: str, gen: int, current_gen) -> None:
    if gen != current_gen():
        return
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

    loop = asyncio.get_running_loop()
    chunks: asyncio.Queue[bytes | None | Exception] = asyncio.Queue()

    def produce() -> None:
        try:
            emitted = False
            for chunk in tts.synthesize(text):
                if gen != current_gen():
                    break
                if chunk:
                    emitted = True
                    asyncio.run_coroutine_threadsafe(chunks.put(chunk), loop).result()
            if not emitted and gen == current_gen():
                asyncio.run_coroutine_threadsafe(
                    chunks.put(RuntimeError("empty tts")), loop,
                ).result()
            else:
                asyncio.run_coroutine_threadsafe(chunks.put(None), loop).result()
        except Exception as exc:  # noqa: BLE001 — surfaced as fallback
            asyncio.run_coroutine_threadsafe(chunks.put(exc), loop).result()

    producer = asyncio.create_task(asyncio.to_thread(produce))
    started = False
    failed = False
    try:
        while True:
            item = await chunks.get()
            if gen != current_gen() or ws.closed:
                if tts:
                    tts.cancel()
                failed = True
                break
            if isinstance(item, Exception):
                log.info("local tts failed: %s", item)
                failed = True
                break
            if item is None:
                break
            if not started:
                await ws.send_json({"type": "voice.tts.start", "rate": 24000})
                started = True
            await ws.send_bytes(item)
    finally:
        try:
            await producer
        except Exception:
            log.info("tts producer failed", exc_info=True)
    if gen != current_gen() or ws.closed:
        return
    if failed or not started:
        await ws.send_json({
            "type": "voice.tts.fallback",
            "text": text,
            "sentences": split_sentences(text),
        })
        return
    await ws.send_json({"type": "voice.tts.end", "fallback": False})
