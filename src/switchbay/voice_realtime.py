"""Grok Voice session for the xAI provider.

The browser talks to this daemon. The daemon talks to
``wss://api.grok.com/v1/realtime``. The saved Settings key is placed
on that upstream socket only. It is not written to the browser, to a
log, or into a tool result.

Grok Voice listens and speaks. Work in the workspace is a ``hand_off``
to the selected model, which keeps browser use and computer use.
"""

from __future__ import annotations

import json
from typing import Any

import aiohttp

from .voice_talk import REALTIME_MODEL

REALTIME_URL = "wss://api.grok.com/v1/realtime"
HAND_OFF = "hand_off"
_MAX_PCM_CHARS = 200_000


class VoiceConnectError(Exception):
    """Upstream did not connect. The message never contains a key."""


def upstream_url(model: str = REALTIME_MODEL) -> str:
    return f"{REALTIME_URL}?model={model}"


def auth_headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def instructions_for(model: str, *, browser: bool, computer: bool) -> str:
    which = model or "the selected model"
    modes: list[str] = []
    if browser:
        modes.append("browser use")
    if computer:
        modes.append("computer use")
    extra = ""
    if modes:
        joined = " and ".join(modes)
        joined = joined[0].upper() + joined[1:]
        verb = "is" if len(modes) == 1 else "are"
        extra = (
            f" {joined} {verb} on. Hand that work off. "
            "Do not claim you clicked or typed anything yourself."
        )
    return (
        f"You are the voice of Switch Bay. The coding agent uses {which}. "
        "Keep each reply to a sentence or two. When the user wants something "
        "done in the workspace, call hand_off with the task and keep talking. "
        "When you are told the coding agent finished, summarize that in one "
        "or two sentences."
        + extra
    )


def session_update(instructions: str, *, voice: str = "eve") -> dict[str, Any]:
    return {
        "type": "session.update",
        "session": {
            "voice": voice,
            "instructions": instructions,
            # The voice channel stays quick. The coding agent reasons
            # on the handed-off turn.
            "reasoning": {"effort": "none"},
            "turn_detection": {"type": "server_vad"},
            "tools": [{
                "type": "function",
                "name": HAND_OFF,
                "description": (
                    "Give the coding agent a task or a follow-up. "
                    "It can use the workspace, including browser use and "
                    "computer use when those are on. You keep talking."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "task": {"type": "string"},
                    },
                    "required": ["task"],
                },
            }],
            "audio": {
                "input": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "transcription": {"model": "grok-transcribe"},
                },
                "output": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                },
            },
        },
    }


def client_append(pcm_b64: str) -> dict[str, Any]:
    return {"type": "input_audio_buffer.append", "audio": pcm_b64}


def function_output(call_id: str, text: str) -> dict[str, Any]:
    return {
        "type": "conversation.item.create",
        "item": {
            "type": "function_call_output",
            "call_id": call_id,
            "output": text,
        },
    }


def _task_from_arguments(raw: object) -> str:
    parsed: object = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return ""
    if not isinstance(parsed, dict):
        return ""
    task = parsed.get("task")
    if not isinstance(task, str):
        return ""
    return task.strip()


def handle_upstream_event(event: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Translate one upstream event into browser and upstream messages.

    Returned payloads never include an API key.
    """
    kind = str(event.get("type") or "")
    to_browser: list[dict[str, Any]] = []
    to_upstream: list[dict[str, Any]] = []
    if kind in ("response.output_audio.delta", "response.audio.delta"):
        delta = event.get("delta")
        if isinstance(delta, str) and delta:
            to_browser.append({"type": "voice.audio", "pcm": delta})
    elif kind == "input_audio_buffer.speech_started":
        to_browser.append({"type": "voice.barge"})
    elif kind in (
        "conversation.item.input_audio_transcription.completed",
        "conversation.item.input_audio_transcription.updated",
    ):
        text = event.get("transcript") or event.get("text") or ""
        if isinstance(text, str) and text.strip():
            to_browser.append({
                "type": "voice.transcript",
                "role": "user",
                "text": text.strip(),
            })
    elif kind in (
        "response.output_audio_transcript.delta",
        "response.audio_transcript.delta",
    ):
        delta = event.get("delta") or ""
        if isinstance(delta, str) and delta:
            to_browser.append({
                "type": "voice.transcript",
                "role": "assistant",
                "text": delta,
            })
    elif kind == "response.function_call_arguments.done":
        name = str(event.get("name") or "")
        call_id = str(event.get("call_id") or "")
        task = _task_from_arguments(event.get("arguments"))
        if name == HAND_OFF and call_id and task:
            to_browser.append({"type": "voice.handoff", "task": task})
            to_upstream.append(function_output(
                call_id,
                "Queued. Keep talking while the coding agent works.",
            ))
            to_upstream.append({"type": "response.create"})
        elif call_id:
            to_upstream.append(function_output(
                call_id, "That tool is not available on this call.",
            ))
            to_upstream.append({"type": "response.create"})
    return {"to_browser": to_browser, "to_upstream": to_upstream}


def handle_browser_event(event: dict[str, Any]) -> list[dict[str, Any]]:
    """Upstream messages for one browser frame. Drops anything oversized."""
    kind = str(event.get("type") or "")
    if kind == "audio":
        pcm = event.get("pcm")
        if isinstance(pcm, str) and 0 < len(pcm) <= _MAX_PCM_CHARS:
            return [client_append(pcm)]
        return []
    if kind == "inform":
        text = event.get("text")
        if not isinstance(text, str):
            return []
        text = " ".join(text.split()).strip()
        if not text:
            return []
        return [
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "user",
                    "content": [{
                        "type": "input_text",
                        "text": (
                            "The coding agent finished. Tell the user in "
                            f"one or two sentences: {text}"
                        ),
                    }],
                },
            },
            {"type": "response.create"},
        ]
    return []


async def connect_upstream(
    url: str, headers: dict[str, str],
) -> tuple[aiohttp.ClientSession, aiohttp.ClientWebSocketResponse]:
    """Open the realtime socket. Failures do not include the key."""
    timeout = aiohttp.ClientTimeout(total=10)
    session = aiohttp.ClientSession(timeout=timeout)
    try:
        ws = await session.ws_connect(url, headers=headers, heartbeat=20.0)
    except Exception:
        await session.close()
        raise VoiceConnectError("connect failed") from None
    return session, ws


async def relay(browser: Any, upstream: Any) -> None:
    """Copy audio and events until either side finishes.

    ``browser`` is an aiohttp web socket. ``upstream`` has
    ``send_str`` and yields text frames (or objects with ``.data``).
    """
    import aiohttp
    import asyncio

    async def _text(raw: Any) -> str | None:
        if isinstance(raw, str):
            return raw
        data = getattr(raw, "data", None)
        if isinstance(data, str):
            return data
        return None

    async def from_up() -> None:
        async for raw in upstream:
            text = await _text(raw)
            if not text:
                continue
            try:
                event = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            routed = handle_upstream_event(event)
            for item in routed["to_browser"]:
                await browser.send_json(item)
            for item in routed["to_upstream"]:
                await upstream.send_str(json.dumps(item))

    async def from_browser() -> None:
        async for msg in browser:
            if msg.type != aiohttp.WSMsgType.TEXT:
                if msg.type in (
                    aiohttp.WSMsgType.CLOSE,
                    aiohttp.WSMsgType.CLOSED,
                    aiohttp.WSMsgType.ERROR,
                ):
                    break
                continue
            try:
                event = json.loads(msg.data)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            for item in handle_browser_event(event):
                await upstream.send_str(json.dumps(item))

    tasks = [asyncio.create_task(from_up()), asyncio.create_task(from_browser())]
    try:
        done, pending = await asyncio.wait(
            tasks, return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc:
                raise exc
    finally:
        leftover = [task for task in tasks if not task.done()]
        for task in leftover:
            task.cancel()
        if leftover:
            await asyncio.gather(*leftover, return_exceptions=True)
