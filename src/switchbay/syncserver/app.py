"""HTTPS and WebSocket front for the blind sync server."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from multidict import CIMultiDict

from aiohttp import WSMsgType, web

from switchbay.sync.crypto import (
    b64decode,
    b64encode,
    event_signing_bytes,
    parse_invite,
    token_hash,
    verify_agent_cert,
    verify_invite,
    verify_signature,
)
from switchbay.sync.errors import SyncError
from switchbay.syncserver.auth import (
    AuthContext,
    ServerConfig,
    _signed_path,
    authenticate,
    jwks_cache,
)
from switchbay.syncserver.blobs import DEFAULT_MAX_BYTES, DiskBlobStore, S3BlobStore
from switchbay.syncserver.store import ServerStore, open_store

log = logging.getLogger("switchbay.syncserver")

_ID = re.compile(r"^[A-Za-z0-9_-]{8,80}$")


class Hub:
    """Live sockets, keyed so a removal can close every session for one member."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self.sockets: dict[web.WebSocketResponse, dict[str, Any]] = {}

    async def add(self, ws: web.WebSocketResponse, member_id: str) -> None:
        async with self._lock:
            self.sockets[ws] = {"member_id": member_id, "threads": set()}

    async def subscribe(self, ws: web.WebSocketResponse, thread_id: str) -> None:
        async with self._lock:
            rec = self.sockets.get(ws)
            if rec is not None:
                rec["threads"].add(thread_id)

    async def forget(self, ws: web.WebSocketResponse) -> None:
        async with self._lock:
            self.sockets.pop(ws, None)

    async def publish(self, thread_id: str, payload: dict[str, Any]) -> None:
        async with self._lock:
            targets = [
                ws for ws, rec in self.sockets.items()
                if thread_id in rec["threads"]
            ]
        for ws in targets:
            if ws.closed:
                continue
            try:
                await ws.send_json(payload)
            except (ConnectionResetError, RuntimeError):
                await self.forget(ws)

    async def notify_member(self, member_id: str, payload: dict[str, Any]) -> None:
        async with self._lock:
            targets = [
                ws for ws, rec in self.sockets.items()
                if rec["member_id"] == member_id
            ]
        for ws in targets:
            if ws.closed:
                continue
            try:
                await ws.send_json(payload)
            except (ConnectionResetError, RuntimeError):
                await self.forget(ws)

    async def drop_member(self, thread_id: str, member_id: str) -> None:
        """Revoke one thread on this member's sockets. Other threads stay up."""
        async with self._lock:
            targets: list[web.WebSocketResponse] = []
            for ws, rec in self.sockets.items():
                if rec["member_id"] == member_id and thread_id in rec["threads"]:
                    rec["threads"].discard(thread_id)
                    targets.append(ws)
        for ws in targets:
            if ws.closed:
                await self.forget(ws)
                continue
            try:
                await ws.send_json({
                    "op": "control",
                    "action": "revoked",
                    "thread_id": thread_id,
                    "member_id": member_id,
                })
            except (ConnectionResetError, RuntimeError):
                await self.forget(ws)


def build_app(config: ServerConfig, *, store: ServerStore | None = None) -> web.Application:
    app = web.Application(
        middlewares=[_auth_middleware],
        client_max_size=max(config.max_bytes + 65536, DEFAULT_MAX_BYTES),
    )
    app["config"] = config
    jwks_cache(config)
    app["store"] = store or open_store(config.database_url)
    app["blobs"] = _blobs(config)
    app["hub"] = Hub()
    app.router.add_get("/health", handle_health)
    app.router.add_post("/v1/threads", handle_create_thread)
    app.router.add_post("/v1/join", handle_join)
    app.router.add_post("/v1/threads/{thread_id}/invites", handle_invite)
    app.router.add_post("/v1/threads/{thread_id}/events", handle_post_event)
    app.router.add_get("/v1/threads/{thread_id}/events", handle_get_events)
    app.router.add_get("/v1/threads/{thread_id}/members", handle_members)
    app.router.add_post("/v1/threads/{thread_id}/role", handle_role)
    app.router.add_post("/v1/threads/{thread_id}/remove", handle_remove)
    app.router.add_post("/v1/threads/{thread_id}/keys", handle_put_keys)
    app.router.add_get("/v1/threads/{thread_id}/keys", handle_get_keys)
    app.router.add_get("/v1/threads/{thread_id}/keys/all", handle_get_all_keys)
    app.router.add_get("/v1/threads/{thread_id}/audit", handle_audit)
    app.router.add_post("/v1/threads/{thread_id}/blobs/{blob_id}", handle_put_blob)
    app.router.add_get("/v1/threads/{thread_id}/blobs/{blob_id}", handle_get_blob)
    app.router.add_get("/v1/ws", handle_ws)
    app.router.add_post("/v1/directory", handle_directory_put)
    app.router.add_get("/v1/directory", handle_directory_get)
    app.router.add_get("/v1/memberships", handle_memberships)
    app.router.add_post("/v1/threads/{thread_id}/members", handle_add_member)
    app.router.add_post("/v1/threads/{thread_id}/presence", handle_presence_put)
    app.router.add_get("/v1/threads/{thread_id}/presence", handle_presence_get)
    app.router.add_get("/v1/threads/{thread_id}/relay", handle_relay_get)
    app.router.add_post("/v1/threads/{thread_id}/standby", handle_standby_put)
    app.router.add_post("/v1/threads/{thread_id}/member-addr", handle_member_addr)
    app.router.add_post("/v1/threads/{thread_id}/host-cap", handle_host_cap)
    app.router.add_post("/v1/threads/{thread_id}/replica", handle_replica_import)
    app.router.add_post("/v1/threads/{thread_id}/relay/promote", handle_relay_promote)
    app.router.add_post("/v1/threads/{thread_id}/relay/demote", handle_relay_demote)
    app.router.add_post("/v1/threads/{thread_id}/host-request", handle_host_request)
    app.router.add_post("/v1/threads/{thread_id}/host-request/accept", handle_host_accept)
    app.router.add_get("/v1/threads/{thread_id}/host-request/{request_id}", handle_host_accepts)
    app.on_startup.append(_start_cleanup)
    app.on_cleanup.append(_stop_cleanup)
    return app


def _blobs(config: ServerConfig):
    if config.blob_backend == "s3":
        return S3BlobStore(
            bucket=config.s3_bucket,
            region=config.s3_region,
            access_key=config.s3_access_key,
            secret_key=config.s3_secret_key,
            endpoint=config.s3_endpoint,
        )
    return DiskBlobStore(config.blob_dir)


@web.middleware
async def _auth_middleware(request: web.Request, handler):
    if request.path == "/health":
        return await handler(request)
    if request.method == "POST" or request.method == "PUT":
        body = await request.read()
    else:
        body = b""
    request["raw_body"] = body
    try:
        # Copy the headers on this task. Signature checks and any JWKS
        # fetch then run off the event loop so urllib cannot stall it.
        headers = CIMultiDict(request.headers)
        request["auth"] = await asyncio.to_thread(
            authenticate,
            headers,
            body,
            request.app["config"],
            method=request.method,
            path=_signed_path(request),
        )
        return await handler(request)
    except SyncError as exc:
        return _error(exc)
    except json.JSONDecodeError:
        return _error(SyncError("invalid json"))


async def _start_cleanup(app: web.Application) -> None:
    app["cleanup_task"] = asyncio.create_task(_cleanup_loop(app))


async def _stop_cleanup(app: web.Application) -> None:
    task = app.get("cleanup_task")
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def _cleanup_loop(app: web.Application) -> None:
    while True:
        try:
            await asyncio.sleep(3600)
            await asyncio.to_thread(_expire_blobs, app)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("attachment cleanup failed")


def _expire_blobs(app: web.Application) -> None:
    import time
    config: ServerConfig = app["config"]
    rows = app["store"].pop_expired(time.time(), config.retention_seconds)
    for thread_id, blob_id in rows:
        try:
            app["blobs"].delete(thread_id, blob_id)
        except SyncError:
            log.info("could not delete expired blob %s", blob_id)


async def handle_health(request: web.Request) -> web.Response:
    config: ServerConfig = request.app["config"]
    store: ServerStore = request.app["store"]
    return web.json_response({
        "ok": True,
        "backend": store.dialect,
        "blobs": config.blob_backend,
        "oidc": bool(config.oidc_issuer),
        "max_bytes": config.max_bytes,
        "switchbay_replica": bool(request.app.get("switchbay_replica")),
    })


async def handle_create_thread(request: web.Request) -> web.Response:
    body = _json_body(request)
    thread_id = _id(body.get("thread_id"), what="thread id")
    auth: AuthContext = request["auth"]
    sign_pub = _pub(body.get("sign_pub"), auth)
    kx_pub = _kx(body.get("kx_pub"))
    epoch = int(body.get("epoch") or 1)
    wraps = _wraps(body.get("wraps"))
    if auth.member_id not in wraps:
        raise SyncError("the owner must be included in the key wraps")
    request.app["store"].create_thread(
        thread_id=thread_id,
        owner_id=auth.member_id,
        sign_pub=sign_pub,
        kx_pub=kx_pub,
        display_name=_name(body.get("display_name")),
        epoch=epoch,
        wraps=wraps,
        oidc_sub=auth.oidc_sub,
    )
    return web.json_response({"thread_id": thread_id, "role": "owner", "epoch": epoch})


async def handle_invite(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    body = _json_body(request)
    token = str(body.get("token") or "")
    auth: AuthContext = request["auth"]
    parsed = parse_invite(token)
    if str(parsed.get("thread_id") or "") != thread_id:
        raise SyncError("invite is for a different thread")
    if str(parsed.get("inviter") or "") != auth.member_id:
        raise SyncError("invite signer does not match the caller", code="forbidden", status=403)
    verify_invite(token, auth.sign_pub)
    role = str(parsed.get("role") or "")
    if role not in ("owner", "editor", "viewer"):
        raise SyncError("invite role is not allowed")
    wrap = b64decode(str(body["wrap"])) if body.get("wrap") else None
    request.app["store"].register_invite(
        token_hash=token_hash(token),
        thread_id=thread_id,
        jti=str(parsed.get("jti") or ""),
        role=role,
        exp=float(parsed.get("exp") or 0),
        recipient_id=str(parsed.get("recipient") or ""),
        inviter_id=auth.member_id,
        wrap=wrap,
    )
    return web.json_response({"ok": True, "jti": parsed.get("jti")})


async def handle_join(request: web.Request) -> web.Response:
    body = _json_body(request)
    token = str(body.get("token") or "")
    auth: AuthContext = request["auth"]
    parsed = parse_invite(token)
    sign_pub = _pub(body.get("sign_pub"), auth)
    kx_pub = _kx(body.get("kx_pub"))
    # The inviter's signature was checked when the invite was registered.
    # Check it again against the stored owner key when we can.
    store: ServerStore = request.app["store"]
    inviter = store.member_row(str(parsed.get("thread_id") or ""), str(parsed.get("inviter") or ""))
    if inviter is None:
        raise SyncError("invite inviter is not a member", code="invite_unknown", status=404)
    verify_invite(token, bytes(inviter["sign_pub"]))
    joined = store.consume_invite(
        token_hash=token_hash(token),
        member_id=auth.member_id,
        sign_pub=sign_pub,
        kx_pub=kx_pub,
        display_name=_name(body.get("display_name")),
        oidc_sub=auth.oidc_sub,
    )
    await request.app["hub"].publish(joined["thread_id"], {
        "op": "control",
        "action": "member_joined",
        "thread_id": joined["thread_id"],
        "member_id": auth.member_id,
        "role": joined["role"],
    })
    return web.json_response(joined)


async def handle_post_event(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    body = _json_body(request)
    auth: AuthContext = request["auth"]
    client_id = _id(body.get("client_id"), what="client id")
    sender_kind = str(body.get("sender_kind") or "person")
    if sender_kind not in ("person", "agent"):
        raise SyncError("sender_kind must be person or agent")
    target_kind = str(body.get("target_kind") or "")
    target_member = str(body.get("target_member_id") or "")
    if target_kind == "local" and target_member and target_member != auth.member_id:
        raise SyncError(
            "a local thread cannot message another member's local thread",
            code="forbidden",
            status=403,
        )
    nonce = b64decode(str(body.get("nonce") or ""))
    ciphertext = b64decode(str(body.get("ciphertext") or ""))
    signature = b64decode(str(body.get("signature") or ""))
    agent_cert = str(body.get("agent_cert") or "")
    key_epoch = int(body.get("key_epoch") or 0)
    if sender_kind == "agent":
        cert = verify_agent_cert(agent_cert, thread_id=thread_id, editor_sign_pub=auth.sign_pub)
        sender_id = str(cert["agent_id"])
        if str(body.get("sender_id") or "") != sender_id:
            raise SyncError("agent sender does not match the certificate")
        editor_id = auth.member_id
        verify_signature(b64decode(str(cert["agent_sign_pub"])), _signed_event(
            thread_id, client_id, key_epoch, sender_id, sender_kind, nonce, ciphertext,
        ), signature)
    else:
        sender_id = auth.member_id
        if str(body.get("sender_id") or "") not in ("", sender_id):
            raise SyncError("sender does not match the request signature")
        editor_id = auth.member_id
        verify_signature(auth.sign_pub, _signed_event(
            thread_id, client_id, key_epoch, sender_id, sender_kind, nonce, ciphertext,
        ), signature)
    stored = request.app["store"].append_event(
        thread_id=thread_id,
        actor_id=auth.member_id,
        client_id=client_id,
        sender_id=sender_id,
        sender_kind=sender_kind,
        editor_id=editor_id,
        key_epoch=key_epoch,
        nonce=nonce,
        ciphertext=ciphertext,
        signature=signature,
        agent_cert=agent_cert,
    )
    event = _event_json(stored)
    if stored.get("created", True):
        await request.app["hub"].publish(thread_id, {"op": "event", "event": event})
    return web.json_response(event)


async def handle_get_events(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    since = _int(request.rel_url.query.get("since") or "0")
    auth: AuthContext = request["auth"]
    rows = request.app["store"].events_since(thread_id, auth.member_id, since)
    return web.json_response({"events": [_event_json(row) for row in rows]})


async def handle_members(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    auth: AuthContext = request["auth"]
    rows = request.app["store"].members(thread_id, auth.member_id)
    return web.json_response({"members": [_member_json(row) for row in rows]})


async def handle_role(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    body = _json_body(request)
    auth: AuthContext = request["auth"]
    member_id = str(body.get("member_id") or "")
    role = str(body.get("role") or "")
    request.app["store"].set_role(thread_id, auth.member_id, member_id, role)
    await request.app["hub"].publish(thread_id, {
        "op": "control",
        "action": "role",
        "thread_id": thread_id,
        "member_id": member_id,
        "role": role,
    })
    return web.json_response({"ok": True})


async def handle_remove(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    body = _json_body(request)
    auth: AuthContext = request["auth"]
    member_id = str(body.get("member_id") or "")
    epoch = int(body.get("epoch") or 0)
    wraps = _wraps(body.get("wraps"))
    request.app["store"].remove_member(
        thread_id=thread_id,
        actor_id=auth.member_id,
        member_id=member_id,
        epoch=epoch,
        wraps=wraps,
    )
    await request.app["hub"].drop_member(thread_id, member_id)
    await request.app["hub"].publish(thread_id, {
        "op": "control",
        "action": "member_removed",
        "thread_id": thread_id,
        "member_id": member_id,
        "epoch": epoch,
    })
    return web.json_response({"ok": True, "epoch": epoch})


async def handle_put_keys(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    body = _json_body(request)
    auth: AuthContext = request["auth"]
    epoch = int(body.get("epoch") or 0)
    wraps = _wraps(body.get("wraps"))
    request.app["store"].put_wraps(thread_id, auth.member_id, epoch, wraps)
    await request.app["hub"].publish(thread_id, {
        "op": "control",
        "action": "key_rotated",
        "thread_id": thread_id,
        "epoch": epoch,
    })
    return web.json_response({"ok": True})


async def handle_get_keys(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    auth: AuthContext = request["auth"]
    rows = request.app["store"].wraps_for(thread_id, auth.member_id)
    return web.json_response({
        "wraps": [
            {"epoch": int(row["epoch"]), "wrap": b64encode(bytes(row["wrap"]))}
            for row in rows
        ],
    })


async def handle_get_all_keys(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    auth: AuthContext = request["auth"]
    rows = request.app["store"].wraps_all(thread_id, auth.member_id)
    return web.json_response({
        "wraps": [
            {
                "epoch": int(row["epoch"]),
                "member_id": row["member_id"],
                "wrap": b64encode(bytes(row["wrap"])),
            }
            for row in rows
        ],
    })


async def handle_audit(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    since = _int(request.rel_url.query.get("since") or "0")
    auth: AuthContext = request["auth"]
    rows = request.app["store"].audit_rows(thread_id, auth.member_id, since)
    return web.json_response({
        "audit": [
            {
                "id": row["id"],
                "at": row["at"],
                "action": row["action"],
                "actor_id": row["actor_id"],
                "detail": row["detail"],
            }
            for row in rows
        ],
    })


async def handle_put_blob(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    blob_id = _id(request.match_info["blob_id"], what="blob id")
    auth: AuthContext = request["auth"]
    config: ServerConfig = request.app["config"]
    data: bytes = request["raw_body"]
    try:
        plain_size = int(request.headers.get("X-Switchbay-Plain-Size") or "0")
    except ValueError as exc:
        raise SyncError("plain size must be a number") from exc
    if plain_size < 0 or plain_size > config.max_bytes or len(data) > plain_size + 64:
        raise SyncError(
            f"attachment exceeds the {config.max_bytes} byte limit",
            code="too_large",
            status=413,
        )
    request.app["store"].record_blob(thread_id, auth.member_id, blob_id, len(data), plain_size)
    await asyncio.to_thread(request.app["blobs"].put, thread_id, blob_id, data)
    return web.json_response({"ok": True, "blob_id": blob_id, "size": len(data)})


async def handle_get_blob(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    blob_id = _id(request.match_info["blob_id"], what="blob id")
    auth: AuthContext = request["auth"]
    if not request.app["store"].blob_visible(thread_id, auth.member_id, blob_id):
        raise SyncError("attachment not found", code="not_found", status=404)
    data = await asyncio.to_thread(request.app["blobs"].get, thread_id, blob_id)
    return web.Response(body=data, content_type="application/octet-stream")


async def handle_ws(request: web.Request) -> web.WebSocketResponse:
    auth: AuthContext = request["auth"]
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    hub: Hub = request.app["hub"]
    await hub.add(ws, auth.member_id)
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
                    break
                continue
            try:
                data = json.loads(msg.data)
            except json.JSONDecodeError:
                await ws.send_json({"op": "error", "message": "invalid json"})
                continue
            op = str(data.get("op") or "")
            thread_id = str(data.get("thread_id") or "")
            if op == "subscribe":
                try:
                    _id(thread_id, what="thread id")
                except SyncError as exc:
                    await ws.send_json({"op": "error", "message": str(exc)})
                    continue
                row = request.app["store"].member_row(thread_id, auth.member_id)
                if row is None or row["status"] != "active":
                    action = "revoked" if row and row["status"] == "revoked" else "forbidden"
                    await ws.send_json({
                        "op": "control",
                        "action": action,
                        "thread_id": thread_id,
                        "member_id": auth.member_id,
                    })
                    # Leave the socket open. Closing it would also drop
                    # every other thread this member is watching, and the
                    # client would reconnect into the same refusal.
                    continue
                await hub.subscribe(ws, thread_id)
                await ws.send_json({"op": "subscribed", "thread_id": thread_id})
            elif op == "unsubscribe":
                async with hub._lock:
                    rec = hub.sockets.get(ws)
                    if rec is not None:
                        rec["threads"].discard(thread_id)
            else:
                await ws.send_json({"op": "error", "message": "unknown op"})
    finally:
        await hub.forget(ws)
    return ws


def _signed_event(thread_id, client_id, key_epoch, sender_id, sender_kind, nonce, ciphertext) -> bytes:
    return event_signing_bytes(
        thread_id=thread_id,
        client_id=client_id,
        key_epoch=key_epoch,
        sender_id=sender_id,
        sender_kind=sender_kind,
        nonce=nonce,
        ciphertext=ciphertext,
    )


def _event_json(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "thread_id": row["thread_id"],
        "seq": int(row["seq"]),
        "client_id": row["client_id"],
        "sender_id": row["sender_id"],
        "sender_kind": row["sender_kind"],
        "editor_id": row.get("editor_id") or "",
        "key_epoch": int(row["key_epoch"]),
        "nonce": b64encode(bytes(row["nonce"])),
        "ciphertext": b64encode(bytes(row["ciphertext"])),
        "signature": b64encode(bytes(row["signature"])),
        "agent_cert": row.get("agent_cert") or "",
        "created_at": row.get("created_at"),
    }


async def handle_directory_put(request: web.Request) -> web.Response:
    body = _json_body(request)
    auth: AuthContext = request["auth"]
    sign_pub = _pub(body.get("sign_pub"), auth)
    kx_pub = _kx(body.get("kx_pub"))
    display_name = _name(body.get("display_name") or auth.oidc_name)
    handle = _name(body.get("handle") or auth.oidc_handle)
    request.app["store"].upsert_directory(
        member_id=auth.member_id,
        oidc_sub=auth.oidc_sub,
        display_name=display_name,
        handle=handle,
        sign_pub=sign_pub,
        kx_pub=kx_pub,
    )
    return web.json_response({"ok": True, "member_id": auth.member_id})


async def handle_directory_get(request: web.Request) -> web.Response:
    query = str(request.rel_url.query.get("q") or "")
    rows = request.app["store"].search_directory(query)
    people = []
    for row in rows:
        people.append({
            "member_id": row["member_id"],
            "display_name": row.get("display_name") or "",
            "handle": row.get("handle") or "",
            "sign_pub": b64encode(bytes(row["sign_pub"])) if row.get("sign_pub") else "",
            "kx_pub": b64encode(bytes(row["kx_pub"])) if row.get("kx_pub") else "",
        })
    return web.json_response({"people": people})


async def handle_memberships(request: web.Request) -> web.Response:
    auth: AuthContext = request["auth"]
    rows = request.app["store"].memberships(auth.member_id)
    return web.json_response({"threads": rows})


async def handle_add_member(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    body = _json_body(request)
    auth: AuthContext = request["auth"]
    member_id = str(body.get("member_id") or "")
    card = request.app["store"].directory_row(member_id)
    if card is None:
        raise SyncError("that colleague is not in the directory", code="not_found", status=404)
    sign_pub = bytes(card["sign_pub"])
    kx_pub = bytes(card["kx_pub"])
    if body.get("sign_pub") and b64decode(str(body["sign_pub"])) != sign_pub:
        raise SyncError("directory signing key does not match")
    if body.get("kx_pub") and b64decode(str(body["kx_pub"])) != kx_pub:
        raise SyncError("directory key-exchange key does not match")
    wrap = b64decode(str(body.get("wrap") or ""))
    added = request.app["store"].add_member(
        thread_id=thread_id,
        actor_id=auth.member_id,
        member_id=member_id,
        role=str(body.get("role") or "editor"),
        sign_pub=sign_pub,
        kx_pub=kx_pub,
        display_name=str(card.get("display_name") or body.get("display_name") or ""),
        wrap=wrap,
        epoch=int(body.get("epoch") or 0),
        oidc_sub=card.get("oidc_sub"),
    )
    await request.app["hub"].publish(thread_id, {
        "op": "control",
        "action": "member_joined",
        "thread_id": thread_id,
        "member_id": member_id,
        "role": added["role"],
    })
    await request.app["hub"].notify_member(member_id, {
        "op": "control",
        "action": "added",
        "thread_id": thread_id,
        "role": added["role"],
    })
    return web.json_response(added)


async def handle_presence_put(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    body = _json_body(request)
    auth: AuthContext = request["auth"]
    state = str(body.get("state") or "online")
    agent_name = _name(body.get("agent_name"))
    request.app["store"].put_presence(
        thread_id, auth.member_id, state=state, agent_name=agent_name,
    )
    await request.app["hub"].publish(thread_id, {
        "op": "control",
        "action": "presence",
        "thread_id": thread_id,
        "member_id": auth.member_id,
        "state": state,
        "agent_name": agent_name,
    })
    return web.json_response({"ok": True})


async def handle_presence_get(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    auth: AuthContext = request["auth"]
    rows = request.app["store"].list_presence(thread_id, auth.member_id)
    return web.json_response({"presence": rows})


async def handle_relay_get(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    auth: AuthContext = request["auth"]
    return web.json_response(request.app["store"].relay_view(thread_id, auth.member_id))


async def handle_host_cap(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    body = _json_body(request)
    auth: AuthContext = request["auth"]
    request.app["store"].put_host_cap(thread_id, auth.member_id, bool(body.get("capable")))
    return web.json_response({"ok": True})


async def handle_member_addr(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    body = _json_body(request)
    auth: AuthContext = request["auth"]
    request.app["store"].put_member_addr(thread_id, auth.member_id, str(body.get("url") or ""))
    return web.json_response({"ok": True})


async def handle_standby_put(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    body = _json_body(request)
    auth: AuthContext = request["auth"]
    request.app["store"].put_standby(thread_id, auth.member_id, str(body.get("url") or ""))
    return web.json_response({"ok": True})


async def handle_replica_import(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    body = _json_body(request)
    auth: AuthContext = request["auth"]
    members = []
    for row in body.get("members") or []:
        if not isinstance(row, dict):
            continue
        members.append({
            "member_id": str(row.get("member_id") or ""),
            "role": str(row.get("role") or "viewer"),
            "sign_pub": b64decode(str(row.get("sign_pub") or "")),
            "kx_pub": b64decode(str(row.get("kx_pub") or "")),
            "kind": str(row.get("kind") or "person"),
            "editor_id": row.get("editor_id") or None,
            "display_name": str(row.get("display_name") or ""),
            "status": str(row.get("status") or "active"),
        })
    events = []
    for row in body.get("events") or []:
        if not isinstance(row, dict):
            continue
        events.append({
            "seq": int(row.get("seq") or 0),
            "client_id": str(row.get("client_id") or ""),
            "sender_id": str(row.get("sender_id") or ""),
            "sender_kind": str(row.get("sender_kind") or "person"),
            "editor_id": row.get("editor_id") or None,
            "key_epoch": int(row.get("key_epoch") or 0),
            "nonce": b64decode(str(row.get("nonce") or "")),
            "ciphertext": b64decode(str(row.get("ciphertext") or "")),
            "signature": b64decode(str(row.get("signature") or "")),
            "agent_cert": str(row.get("agent_cert") or ""),
            "created_at": row.get("created_at"),
        })
    wraps = []
    for row in body.get("wraps") or []:
        if not isinstance(row, dict):
            continue
        wraps.append({
            "epoch": int(row.get("epoch") or 0),
            "member_id": str(row.get("member_id") or ""),
            "wrap": b64decode(str(row.get("wrap") or "")),
        })
    result = request.app["store"].import_replica(
        thread_id=thread_id,
        actor_id=auth.member_id,
        epoch=int(body.get("epoch") or 1),
        events=events,
        members=members,
        wraps=wraps,
    )
    return web.json_response(result)


async def handle_relay_promote(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    body = _json_body(request)
    auth: AuthContext = request["auth"]
    result = request.app["store"].promote_relay(
        thread_id,
        auth.member_id,
        generation=int(body.get("generation") or 1),
        min_seq=int(body.get("min_seq") or 0),
    )
    return web.json_response(result)


async def handle_relay_demote(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    body = _json_body(request)
    auth: AuthContext = request["auth"]
    request.app["store"].demote_relay(
        thread_id, auth.member_id, relay_url=str(body.get("relay_url") or ""),
    )
    return web.json_response({"ok": True, "mode": "replica"})


async def handle_host_request(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    body = _json_body(request)
    auth: AuthContext = request["auth"]
    request_id = _id(body.get("request_id"), what="request id")
    request.app["store"].put_host_request(thread_id, request_id, auth.member_id)
    return web.json_response({"ok": True, "request_id": request_id})


async def handle_host_accept(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    body = _json_body(request)
    auth: AuthContext = request["auth"]
    request_id = _id(body.get("request_id"), what="request id")
    url = str(body.get("url") or "").strip()
    if not url:
        raise SyncError("accepting needs the new relay URL")
    request.app["store"].accept_host_request(thread_id, request_id, auth.member_id, url)
    return web.json_response({"ok": True})


async def handle_host_accepts(request: web.Request) -> web.Response:
    thread_id = _id(request.match_info["thread_id"], what="thread id")
    request_id = _id(request.match_info["request_id"], what="request id")
    auth: AuthContext = request["auth"]
    rows = request.app["store"].host_accepts(thread_id, request_id, auth.member_id)
    return web.json_response({
        "accepts": [
            {"member_id": row["member_id"], "url": row["url"]}
            for row in rows
        ],
    })


def _member_json(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "member_id": row["member_id"],
        "role": row["role"],
        "sign_pub": b64encode(bytes(row["sign_pub"])) if row["sign_pub"] else "",
        "kx_pub": b64encode(bytes(row["kx_pub"])) if row["kx_pub"] else "",
        "kind": row["kind"],
        "editor_id": row.get("editor_id") or "",
        "display_name": row.get("display_name") or "",
        "status": row["status"],
    }


def _json_body(request: web.Request) -> dict[str, Any]:
    raw = request.get("raw_body") or b""
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SyncError("invalid json") from exc
    if not isinstance(data, dict):
        raise SyncError("JSON object required")
    return data


def _id(value: Any, *, what: str) -> str:
    text = str(value or "")
    if not _ID.match(text):
        raise SyncError(f"invalid {what}")
    return text


def _int(value: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise SyncError("since must be a number") from exc


def _pub(value: Any, auth: AuthContext) -> bytes:
    raw = b64decode(str(value or ""))
    if raw != auth.sign_pub:
        raise SyncError("signing key does not match the request signature", code="bad_signature", status=401)
    return raw


def _kx(value: Any) -> bytes:
    raw = b64decode(str(value or ""))
    if len(raw) != 32:
        raise SyncError("key-exchange key must be 32 bytes")
    return raw


def _wraps(value: Any) -> dict[str, bytes]:
    if not isinstance(value, dict) or not value:
        raise SyncError("key wraps are required")
    out: dict[str, bytes] = {}
    for member_id, wrap in value.items():
        raw = b64decode(str(wrap))
        if not raw:
            raise SyncError("empty key wrap")
        out[str(member_id)] = raw
    return out


def _name(value: Any) -> str:
    return str(value or "").strip()[:80]


def _error(exc: SyncError) -> web.Response:
    return web.json_response(
        {"error": exc.code, "message": str(exc)},
        status=exc.status,
    )
