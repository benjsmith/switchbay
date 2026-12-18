"""HTTP API for shared threads.

The rail calls these routes. They queue and flush through
:class:`switchbay.sync.client.ThreadSync`. A background pump retries
the queue and pulls ciphertext while the daemon is up.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from aiohttp import web

from switchbay import protocol
from switchbay.httpapi._ns import _daemon_ns
from switchbay.sync.client import ThreadSync
from switchbay.sync.errors import SyncError

log = logging.getLogger("switchbay.sync.http")


def register_routes(app: web.Application) -> None:
    # A holder created before startup. The aiohttp app mapping is frozen
    # once the server is running, so the client object lives in this dict.
    app["thread_sync_slot"] = {"client": None}
    app.router.add_get("/api/thread-sync/status", handle_status)
    app.router.add_post("/api/thread-sync/settings", handle_settings)
    app.router.add_get("/api/threads/{thread_id}/share", handle_share_get)
    app.router.add_post("/api/threads/{thread_id}/share", handle_share_post)
    app.router.add_post("/api/threads/{thread_id}/share/invite", handle_invite)
    app.router.add_post("/api/threads/{thread_id}/share/join", handle_join)
    app.router.add_post("/api/thread-sync/join", handle_join)
    app.router.add_post("/api/threads/{thread_id}/share/pull", handle_pull)
    app.router.add_post("/api/threads/{thread_id}/share/remove", handle_remove)
    app.router.add_post("/api/threads/{thread_id}/share/role", handle_role)
    app.router.add_post("/api/threads/{thread_id}/share/trace", handle_trace)
    app.router.add_post("/api/threads/{thread_id}/share/attachments", handle_upload)
    app.router.add_get("/api/threads/{thread_id}/share/attachments/{blob_id}", handle_download)
    app.router.add_get("/api/threads/{thread_id}/share/audit", handle_audit)


def _slot(app: web.Application) -> dict:
    slot = app.get("thread_sync_slot")
    if not isinstance(slot, dict):
        slot = {"client": None}
        app["thread_sync_slot"] = slot
    return slot


def _client(request: web.Request) -> ThreadSync:
    workspace: Path = request.app["workspace"]
    slot = _slot(request.app)
    client = slot.get("client")
    if client is None or client.workspace != workspace:
        client = ThreadSync(workspace)
        slot["client"] = client
    return client


async def _broadcast_new(request: web.Request, messages: list[dict]) -> None:
    for message in messages:
        try:
            await _daemon_ns._broadcast(request.app, protocol.custom({
                "type": "shared_message",
                "thread_id": message["local_thread_id"],
                "kind": message["kind"],
                "text": message["summary"],
                "sender_name": message.get("sender_name") or "",
                "sender_kind": message.get("sender_kind") or "person",
                "seq": message.get("seq"),
            }))
        except Exception:  # noqa: BLE001
            log.exception("shared message broadcast failed")


async def handle_status(request: web.Request) -> web.Response:
    client = _client(request)
    return web.json_response(await asyncio.to_thread(client.status))


async def handle_settings(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return web.json_response({"error": "invalid json", "message": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid json", "message": "invalid json"}, status=400)
    client = _client(request)
    try:
        view = await asyncio.to_thread(
            client.configure,
            server_url=body.get("server_url") if "server_url" in body else None,
            backend=body.get("backend") if "backend" in body else None,
        )
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response(view)


async def handle_share_get(request: web.Request) -> web.Response:
    client = _client(request)
    view = await asyncio.to_thread(client.share_view, request.match_info["thread_id"])
    return web.json_response(view)


async def handle_share_post(request: web.Request) -> web.Response:
    body = await _body(request)
    client = _client(request)
    try:
        view = await client.share_thread(
            request.match_info["thread_id"],
            server_url=body.get("server_url"),
        )
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response(view)


async def handle_invite(request: web.Request) -> web.Response:
    body = await _body(request)
    client = _client(request)
    try:
        result = await client.create_invite(
            request.match_info["thread_id"],
            str(body.get("role") or "editor"),
            str(body.get("recipient") or ""),
        )
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response(result)


async def handle_join(request: web.Request) -> web.Response:
    body = await _body(request)
    client = _client(request)
    try:
        view = await client.join_invite(str(body.get("invite") or ""))
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    request.app["thread_id"] = view["thread"]["local_thread_id"]
    return web.json_response(view)


async def handle_pull(request: web.Request) -> web.Response:
    client = _client(request)
    thread_id = request.match_info["thread_id"]
    try:
        await client.flush(thread_id)
        messages = await client.pull(thread_id)
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    await _broadcast_new(request, messages)
    return web.json_response({"messages": messages, **client.share_view(thread_id)})


async def handle_remove(request: web.Request) -> web.Response:
    body = await _body(request)
    client = _client(request)
    try:
        view = await client.remove_member(
            request.match_info["thread_id"],
            str(body.get("member_id") or ""),
        )
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response(view)


async def handle_role(request: web.Request) -> web.Response:
    body = await _body(request)
    client = _client(request)
    try:
        view = await client.set_role(
            request.match_info["thread_id"],
            str(body.get("member_id") or ""),
            str(body.get("role") or ""),
        )
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response(view)


async def handle_trace(request: web.Request) -> web.Response:
    body = await _body(request)
    client = _client(request)
    try:
        client_id = await client.share_trace(
            request.match_info["thread_id"],
            str(body.get("text") or ""),
        )
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response({"ok": True, "client_id": client_id})


async def handle_upload(request: web.Request) -> web.Response:
    body = await request.read()
    name = request.headers.get("X-Switchbay-Filename") or "attachment"
    mime = request.headers.get("Content-Type") or "application/octet-stream"
    client = _client(request)
    try:
        result = await client.upload_attachment(
            request.match_info["thread_id"], name, body, mime=mime,
        )
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response(result)


async def handle_download(request: web.Request) -> web.Response:
    client = _client(request)
    try:
        data, _epoch = await client.download_attachment(
            request.match_info["thread_id"],
            request.match_info["blob_id"],
        )
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.Response(body=data, content_type="application/octet-stream")


async def handle_audit(request: web.Request) -> web.Response:
    client = _client(request)
    view = await asyncio.to_thread(client.share_view, request.match_info["thread_id"])
    return web.json_response({"audit": view.get("audit") or []})


async def _body(request: web.Request) -> dict:
    if not request.can_read_body:
        return {}
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return {}
    return body if isinstance(body, dict) else {}


async def start_sync_pump(app: web.Application) -> None:
    app["thread_sync_task"] = asyncio.create_task(_pump(app))


async def stop_sync_pump(app: web.Application) -> None:
    """Cancel the pump and close its HTTP session when the daemon stops."""
    task = app.get("thread_sync_task")
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    slot = app.get("thread_sync_slot")
    client = slot.get("client") if isinstance(slot, dict) else None
    if client is not None:
        await client.aclose()
        slot["client"] = None


async def _pump(app: web.Application) -> None:
    while True:
        try:
            await asyncio.sleep(2)
            workspace = app.get("workspace")
            if workspace is None:
                continue
            slot = _slot(app)
            client = slot.get("client")
            if client is None or client.workspace != workspace:
                client = ThreadSync(workspace)
                slot["client"] = client
            if client.store.shared_count() == 0:
                continue
            messages = await client.flush_all()
            for message in messages:
                await _daemon_ns._broadcast(app, protocol.custom({
                    "type": "shared_message",
                    "thread_id": message["local_thread_id"],
                    "kind": message["kind"],
                    "text": message["summary"],
                    "sender_name": message.get("sender_name") or "",
                    "sender_kind": message.get("sender_kind") or "person",
                    "seq": message.get("seq"),
                }))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("thread sync pump failed")
