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
    app.router.add_post("/api/thread-sync/directory", handle_directory)
    app.router.add_post("/api/threads/{thread_id}/share/add", handle_add)
    app.router.add_post("/api/threads/{thread_id}/share/presence", handle_presence)
    app.router.add_post("/api/threads/{thread_id}/share/agents", handle_agents)
    app.router.add_post("/api/threads/{thread_id}/share/side", handle_side)
    app.router.add_post("/api/threads/{thread_id}/share/side/auto-post", handle_auto_post)
    app.router.add_post("/api/threads/{thread_id}/share/draft", handle_draft)
    app.router.add_post("/api/thread-sync/drafts/{draft_id}/post", handle_draft_post)
    app.router.add_post("/api/threads/{thread_id}/share/side/visibility", handle_visibility)
    app.router.add_post("/api/threads/{thread_id}/share/invoke", handle_invoke)
    app.router.add_post("/api/threads/{thread_id}/share/transfer", handle_transfer)
    app.router.add_post("/api/threads/{thread_id}/share/merge", handle_merge)
    app.router.add_post("/api/threads/{thread_id}/share/ask-hosts", handle_ask_hosts)
    app.router.add_post("/api/threads/{thread_id}/share/accept-host", handle_accept_host)
    app.router.add_post("/api/threads/{thread_id}/share/move-relay", handle_move_relay)


def _slot(app: web.Application) -> dict:
    slot = app.get("thread_sync_slot")
    if not isinstance(slot, dict):
        slot = {"client": None}
        app["thread_sync_slot"] = slot
    return slot


async def _refresh_serve_after_sharing_change_app(app: web.Application) -> None:
    from switchbay.tailscale_serve import refresh_tailscale_serve

    config = await asyncio.to_thread(refresh_tailscale_serve, app)
    notices = list(getattr(config, "notices", ()) or ())
    if notices:
        app["tailscale_notices"] = notices
        for notice in notices:
            await _daemon_ns._broadcast(app, protocol.notice(str(notice)))


async def _refresh_serve_after_sharing_change(request: web.Request) -> None:
    from switchbay.tailscale_serve import refresh_tailscale_serve

    config = await asyncio.to_thread(refresh_tailscale_serve, request.app)
    notices = list(getattr(config, "notices", ()) or ())
    if notices:
        request.app["tailscale_notices"] = notices
        for notice in notices:
            await _daemon_ns._broadcast(request.app, protocol.notice(str(notice)))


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
                "sender_id": message.get("sender_id") or "",
                "invoked_by": message.get("invoked_by") or "",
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
    await _refresh_serve_after_sharing_change(request)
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
    thread_id = str(view["thread"]["local_thread_id"])
    workspace: Path = request.app["workspace"]
    from switchbay import conversations
    kind = conversations.thread_kind(workspace, thread_id) or "structured-agent"
    request.app["thread_id"] = thread_id
    request.app["thread_kind"] = kind
    await _daemon_ns._broadcast(request.app, protocol.thread_focused(
        thread_id, kind, workspace=str(workspace),
    ))
    await _refresh_serve_after_sharing_change(request)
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
    from switchbay.sync.runtime import on_applied_messages
    await on_applied_messages(request.app, messages)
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


async def handle_directory(request: web.Request) -> web.Response:
    body = await _body(request)
    client = _client(request)
    query = str(body.get("q") or "")
    try:
        await client.register_directory()
        people = await client.directory(query)
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response({"people": people})


async def handle_add(request: web.Request) -> web.Response:
    body = await _body(request)
    client = _client(request)
    try:
        view = await client.add_colleague(
            request.match_info["thread_id"],
            str(body.get("member_id") or ""),
            str(body.get("role") or "editor"),
        )
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response(view)


async def handle_presence(request: web.Request) -> web.Response:
    client = _client(request)
    try:
        rows = await client.presence_view(request.match_info["thread_id"])
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response({"presence": rows})


async def handle_agents(request: web.Request) -> web.Response:
    body = await _body(request)
    client = _client(request)
    try:
        profile = await client.publish_profile(request.match_info["thread_id"], body)
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response(profile)


async def handle_side(request: web.Request) -> web.Response:
    body = await _body(request)
    client = _client(request)
    try:
        view = await asyncio.to_thread(
            client.open_side_thread,
            request.match_info["thread_id"],
            str(body.get("title") or ""),
        )
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    if view.get("side_thread_id"):
        request.app["thread_id"] = view["side_thread_id"]
    return web.json_response(view)


async def handle_auto_post(request: web.Request) -> web.Response:
    body = await _body(request)
    client = _client(request)
    thread_id = request.match_info["thread_id"]
    link = client.store.link_by_side(thread_id) or client.store.link_by_group(thread_id)
    if link is None:
        return web.json_response({"error": "not_linked", "message": "this thread is not a linked side-thread"}, status=400)
    try:
        view = await asyncio.to_thread(
            client.set_side_auto_post, str(link["side_thread_id"]), bool(body.get("enabled")),
        )
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response(view)


async def handle_draft(request: web.Request) -> web.Response:
    body = await _body(request)
    client = _client(request)
    thread_id = request.match_info["thread_id"]
    link = client.store.link_by_side(thread_id)
    if link is None:
        return web.json_response({"error": "not_linked", "message": "open the personal agent side-thread first"}, status=400)
    try:
        draft = await asyncio.to_thread(client.draft_for_group, thread_id, str(body.get("text") or ""))
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response(draft)


async def handle_draft_post(request: web.Request) -> web.Response:
    client = _client(request)
    try:
        result = await client.post_draft(request.match_info["draft_id"])
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response(result)


async def handle_visibility(request: web.Request) -> web.Response:
    body = await _body(request)
    client = _client(request)
    thread_id = request.match_info["thread_id"]
    link = client.store.link_by_side(thread_id)
    if link is None:
        return web.json_response({"error": "not_linked", "message": "this thread is not a linked local thread"}, status=400)
    try:
        view = await client.set_side_visibility(thread_id, str(body.get("visibility") or "private"))
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response(view)


async def handle_invoke(request: web.Request) -> web.Response:
    body = await _body(request)
    from switchbay.sync.runtime import confirm_shared_agent
    try:
        await confirm_shared_agent(
            request.app,
            request.match_info["thread_id"],
            str(body.get("text") or ""),
            str(body.get("profile_id") or ""),
        )
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response({"ok": True})


async def handle_transfer(request: web.Request) -> web.Response:
    body = await _body(request)
    client = _client(request)
    try:
        view = await client.transfer_ownership(
            request.match_info["thread_id"],
            str(body.get("member_id") or ""),
            keep_owner=bool(body.get("keep_owner", True)),
            transfer_hosting=bool(body.get("transfer_hosting", True)),
        )
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response(view)


async def handle_ask_hosts(request: web.Request) -> web.Response:
    client = _client(request)
    try:
        result = await client.ask_members_to_host(request.match_info["thread_id"])
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response(result)


async def handle_accept_host(request: web.Request) -> web.Response:
    client = _client(request)
    try:
        view = await client.accept_hosting(request.match_info["thread_id"])
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    request.app["sync_active_relay"] = True
    await _refresh_serve_after_sharing_change(request)
    if view.get("notice"):
        await _daemon_ns._broadcast(request.app, protocol.notice(str(view["notice"])))
    return web.json_response(view)


async def handle_move_relay(request: web.Request) -> web.Response:
    body = await _body(request)
    client = _client(request)
    try:
        view = await client.move_relay(
            request.match_info["thread_id"],
            str(body.get("member_id") or ""),
            str(body.get("relay_url") or ""),
        )
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response(view)


async def handle_merge(request: web.Request) -> web.Response:
    body = await _body(request)
    client = _client(request)
    try:
        result = await client.merge_groups(
            request.match_info["thread_id"],
            str(body.get("target_thread_id") or ""),
            str(body.get("history_mode") or "future_only"),
        )
    except SyncError as exc:
        return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
    return web.json_response(result)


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
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()


def _sharing_ready() -> bool:
    """True only when sharing can run. Does not open SQLite or the network."""
    from switchbay.sync.errors import SharingDisabled
    from switchbay.sync.policy import require_sharing
    try:
        return bool(require_sharing().get("enabled"))
    except SharingDisabled:
        return False
    except Exception:  # noqa: BLE001
        return False


async def _pump_tick(app: web.Application) -> None:
    """One pump pass. Sharing that is off does no disk or network I/O."""
    workspace = app.get("workspace")
    if workspace is None:
        return
    if not _sharing_ready():
        return
    slot = _slot(app)
    client = slot.get("client")
    if client is None or client.workspace != workspace:
        client = ThreadSync(workspace)
        slot["client"] = client
    try:
        opened = await client.accept_memberships()
        for local_id in opened:
            await _daemon_ns._broadcast(app, protocol.custom({
                "type": "shared_thread_opened",
                "thread_id": local_id,
            }))
    except Exception:  # noqa: BLE001
        log.exception("membership catch-up failed")
    if client.store.shared_count() == 0:
        return
    try:
        from switchbay.sync.local_replica import ensure_local_replica_server
        replica_threads = [
            row for row in client.store.list_threads()
            if (client.store.relay_state(row["remote_thread_id"]) or {}).get("role") == "replica"
        ]
        if replica_threads:
            local_url = await ensure_local_replica_server()
            for row in replica_threads:
                await client._seed_local_replica(row, local_url)
        was_relay = bool(app.get("sync_active_relay"))
        app["sync_active_relay"] = client.store.any_active_relay()
        if app["sync_active_relay"] and not was_relay:
            await _refresh_serve_after_sharing_change_app(app)
    except Exception:  # noqa: BLE001
        log.exception("local replica catch-up failed")
    messages = await client.flush_all()
    from switchbay.sync.runtime import on_applied_messages
    await on_applied_messages(app, messages)
    from switchbay import conversations
    for row in client.store.list_threads():
        local_id = row["local_thread_id"]
        if conversations.thread_is_archived(workspace, local_id):
            continue
        try:
            from switchbay.sync.runtime import running_agent_name
            running = client.running_agent(local_id) or running_agent_name(local_id)
            if running:
                await client.heartbeat(
                    local_id, state="agent_running", agent_name=running,
                )
            else:
                await client.heartbeat(local_id, state="online")
        except Exception:  # noqa: BLE001
            pass
    for message in messages:
        await _daemon_ns._broadcast(app, protocol.custom({
            "type": "shared_message",
            "thread_id": message["local_thread_id"],
            "kind": message["kind"],
            "text": message["summary"],
            "sender_name": message.get("sender_name") or "",
            "sender_kind": message.get("sender_kind") or "person",
            "sender_id": message.get("sender_id") or "",
            "invoked_by": message.get("invoked_by") or "",
            "seq": message.get("seq"),
        }))


async def _pump(app: web.Application) -> None:
    while True:
        try:
            await asyncio.sleep(2)
            await _pump_tick(app)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("thread sync pump failed")
