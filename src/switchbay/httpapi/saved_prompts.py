"""HTTP routes for saved prompts and the prompts JSONL file.

Split out of switchbay.daemon so this concept has its own module.
The daemon re-exports every name; tests that monkeypatch
switchbay.daemon still apply, because patched helpers are read
back through _daemon_ns at call time.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import asyncio
import json

from aiohttp import web

from switchbay import saved_prompts
from switchbay.httpapi._ns import _daemon_ns


async def handle_prompts(request: web.Request) -> web.Response:
    """Catalogue of sections and prompts for autocomplete. Read-only."""
    body = await asyncio.to_thread(saved_prompts.catalogue)
    return web.json_response(body)


async def handle_prompts_expand(request: web.Request) -> web.Response:
    """Expand one saved prompt. Read-only. Query: section, name, values."""
    section = str(request.query.get("section") or "")
    name = str(request.query.get("name") or "")
    raw_values = request.query.get("values")
    values: list[str] | None
    if raw_values is None or raw_values == "":
        values = None
    else:
        values = [part.strip() for part in raw_values.split(",")]
    if not section or not name:
        return web.json_response(
            {"ok": False, "error": "section and name required"},
            status=400,
        )
    body = await asyncio.to_thread(saved_prompts.expand, section, name, values)
    status = 200 if body.get("ok") else 400
    return web.json_response(body, status=status)


async def handle_prompts_file_get(request: web.Request) -> web.Response:
    """Return the prompts JSONL text. Does not create the file."""
    try:
        text = await asyncio.to_thread(saved_prompts.read_text)
    except OSError as exc:
        return web.json_response({"error": str(exc)}, status=500)
    return web.json_response({
        "path": str(saved_prompts.prompts_path()),
        "editor_path": saved_prompts.EDITOR_PATH,
        "text": text,
        "content": text,
    })


async def handle_prompts_file_save(request: web.Request) -> web.Response:
    """Write the prompts JSONL file. Body: {content} or {text}."""
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid json"}, status=400)
    content = body.get("content")
    if content is None:
        content = body.get("text")
    if not isinstance(content, str):
        return web.json_response({"error": "content required"}, status=400)
    if len(content.encode("utf-8")) > _daemon_ns.MAX_FILE_BYTES:
        return web.json_response({"error": "content too large"}, status=413)
    try:
        path = await asyncio.to_thread(saved_prompts.save_text, content)
    except OSError as exc:
        return web.json_response({"error": str(exc)}, status=500)
    parsed = saved_prompts.parse_jsonl(content)
    return web.json_response({
        "ok": True,
        "path": str(path),
        "errors": parsed.errors,
    })


async def handle_prompts_ensure(request: web.Request) -> web.Response:
    """Create the seed file when it is missing, then return its path."""
    try:
        path = await asyncio.to_thread(saved_prompts.ensure_file)
    except OSError as exc:
        return web.json_response({"error": str(exc)}, status=500)
    return web.json_response({
        "ok": True,
        "path": str(path),
        "editor_path": saved_prompts.EDITOR_PATH,
    })
