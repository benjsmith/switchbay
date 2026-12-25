"""Self-hosted end-to-end encrypted transport.

Speaks HTTPS and WebSocket to ``switchbay sync-server``. Plaintext
never enters this class: callers pass ciphertext, wraps, and signed
event envelopes.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import aiohttp
from aiohttp import ClientTimeout, WSMsgType

from .crypto import Identity, sign_request
from .errors import SyncDenied, SyncError, SyncOffline
from .registry import register
from .transport import EventHandler, SyncTransport

log = logging.getLogger("switchbay.sync.e2ee")


def _signed_path(path: str) -> str:
    """Match the sync server, which verifies the decoded query string."""
    from urllib.parse import unquote
    if "?" not in path:
        return path
    base, query = path.split("?", 1)
    return f"{base}?{unquote(query)}"


class E2EESyncTransport(SyncTransport):
    backend = "e2ee"

    def __init__(
        self,
        *,
        server_url: str,
        identity: Identity,
        session: aiohttp.ClientSession | None = None,
        authorization: str = "",
    ):
        self.server_url = server_url.rstrip("/")
        self.identity = identity
        self.authorization = authorization
        self._session = session
        self._owns_session = session is None
        self.offline = False
        self._handlers: dict[str, EventHandler] = {}
        self._revoked: set[str] = set()
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._ws_task: asyncio.Task | None = None
        self._closed = False

    async def connect(self) -> None:
        if self._session is None or self._session.closed:
            timeout = ClientTimeout(total=30, sock_connect=10)
            self._session = aiohttp.ClientSession(timeout=timeout)
            self._owns_session = True

    async def close(self) -> None:
        self._closed = True
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()
        self._ws = None
        if self._ws_task is not None:
            self._ws_task.cancel()
            try:
                await self._ws_task
            except asyncio.CancelledError:
                pass
            self._ws_task = None
        if self._owns_session and self._session is not None and not self._session.closed:
            await self._session.close()

    def _headers(self, method: str, path: str, body: bytes) -> dict[str, str]:
        # The server verifies the decoded query string. Sign that form
        # so a member id containing ":" still matches.
        headers = sign_request(self.identity, method, _signed_path(path), body)
        if self.authorization:
            headers["Authorization"] = self.authorization
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        *,
        content_type: str = "application/json",
        extra_headers: dict[str, str] | None = None,
        sign_path: str | None = None,
    ) -> Any:
        if self.offline:
            raise SyncOffline()
        await self.connect()
        assert self._session is not None
        raw = body or b""
        headers = self._headers(method, sign_path or path, raw)
        if raw:
            headers["Content-Type"] = content_type
        if extra_headers:
            headers.update(extra_headers)
        url = self.server_url + path
        try:
            async with self._session.request(method, url, data=raw if raw else None, headers=headers) as resp:
                payload = await resp.read()
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise SyncOffline(str(exc) or "disconnected from the sync server") from exc
        if resp.status in (401, 403):
            message = _error_message(payload) or "the sync server refused this member"
            code = _error_code(payload) or "denied"
            raise SyncDenied(message, code=code, status=resp.status)
        if resp.status == 413:
            raise SyncError(
                _error_message(payload) or "attachment exceeds the server size limit",
                code="too_large",
                status=413,
            )
        if resp.status >= 400:
            raise SyncError(
                _error_message(payload) or f"sync server returned {resp.status}",
                code=_error_code(payload) or "sync_error",
                status=resp.status,
            )
        if not payload:
            return {}
        try:
            return json.loads(payload.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise SyncError("sync server returned a non-JSON body") from exc

    async def health(self) -> dict[str, Any]:
        if self.offline:
            raise SyncOffline()
        await self.connect()
        assert self._session is not None
        try:
            async with self._session.get(self.server_url + "/health") as resp:
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise SyncOffline(str(exc) or "disconnected from the sync server") from exc
        if resp.status >= 400:
            raise SyncError("sync server health check failed", status=resp.status)
        return data if isinstance(data, dict) else {"ok": False}

    async def subscribe(self, thread_id: str, handler: EventHandler) -> None:
        self._revoked.discard(thread_id)
        self._handlers[thread_id] = handler
        await self.connect()
        if self._ws_task is None or self._ws_task.done():
            self._closed = False
            self._ws_task = asyncio.create_task(self._ws_loop())
        for _ in range(100):
            if self._ws is not None and not self._ws.closed:
                await self._ws.send_json({"op": "subscribe", "thread_id": thread_id})
                return
            await asyncio.sleep(0.05)
        raise SyncOffline("live channel did not connect")

    async def unsubscribe(self, thread_id: str) -> None:
        self._handlers.pop(thread_id, None)
        if self._ws is not None and not self._ws.closed:
            try:
                await self._ws.send_json({"op": "unsubscribe", "thread_id": thread_id})
            except (aiohttp.ClientError, ConnectionError, RuntimeError):
                pass

    async def _ws_loop(self) -> None:
        assert self._session is not None
        while not self._closed:
            if self.offline:
                await asyncio.sleep(0.2)
                continue
            close_code: int | None = None
            try:
                headers = self._headers("GET", "/v1/ws", b"")
                async with self._session.ws_connect(self.server_url + "/v1/ws", headers=headers) as ws:
                    self._ws = ws
                    for thread_id in list(self._handlers):
                        if thread_id in self._revoked:
                            continue
                        await ws.send_json({"op": "subscribe", "thread_id": thread_id})
                    async for msg in ws:
                        if msg.type == WSMsgType.TEXT:
                            try:
                                data = json.loads(msg.data)
                            except json.JSONDecodeError:
                                continue
                            thread_id = str(
                                (data.get("event") or {}).get("thread_id")
                                or data.get("thread_id")
                                or ""
                            )
                            if (
                                data.get("op") == "control"
                                and data.get("action") == "revoked"
                                and thread_id
                            ):
                                self._revoked.add(thread_id)
                                handler = self._handlers.pop(thread_id, None)
                                if handler is not None:
                                    await handler(data)
                                continue
                            handler = self._handlers.get(thread_id)
                            if handler is not None:
                                await handler(data)
                        elif msg.type == WSMsgType.CLOSE:
                            if isinstance(msg.data, int):
                                close_code = msg.data
                            break
                        elif msg.type in (WSMsgType.CLOSED, WSMsgType.ERROR):
                            break
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.info("sync live channel disconnected", exc_info=True)
            self._ws = None
            if close_code == 4003:
                # A permanent refusal. Drop the subscriptions instead of
                # reconnecting every half second and being refused again.
                for thread_id in list(self._handlers):
                    self._revoked.add(thread_id)
                    self._handlers.pop(thread_id, None)
                return
            if self._closed or not self._handlers:
                return
            await asyncio.sleep(0.5)

    async def push_event(self, thread_id: str, event: dict[str, Any]) -> dict[str, Any]:
        return await self._request(
            "POST", f"/v1/threads/{thread_id}/events", _json(event),
        )

    async def fetch_since(self, thread_id: str, seq: int) -> list[dict[str, Any]]:
        path = f"/v1/threads/{thread_id}/events?since={int(seq)}"
        data = await self._request("GET", path)
        rows = data.get("events") if isinstance(data, dict) else None
        return list(rows or [])

    async def upload_attachment(
        self, thread_id: str, blob_id: str, ciphertext: bytes, *, plain_size: int,
    ) -> None:
        await self._request(
            "POST",
            f"/v1/threads/{thread_id}/blobs/{blob_id}",
            ciphertext,
            content_type="application/octet-stream",
            extra_headers={"X-Switchbay-Plain-Size": str(int(plain_size))},
        )

    async def download_attachment(self, thread_id: str, blob_id: str) -> bytes:
        if self.offline:
            raise SyncOffline()
        await self.connect()
        assert self._session is not None
        path = f"/v1/threads/{thread_id}/blobs/{blob_id}"
        headers = self._headers("GET", path, b"")
        try:
            async with self._session.get(self.server_url + path, headers=headers) as resp:
                payload = await resp.read()
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise SyncOffline(str(exc) or "disconnected from the sync server") from exc
        if resp.status in (401, 403):
            raise SyncDenied(_error_message(payload) or "the sync server refused this member")
        if resp.status >= 400:
            raise SyncError(_error_message(payload) or f"sync server returned {resp.status}")
        return payload

    async def create_thread(
        self,
        thread_id: str,
        *,
        epoch: int,
        wraps: dict[str, str],
        sign_pub: str,
        kx_pub: str,
        display_name: str,
    ) -> dict[str, Any]:
        return await self._request("POST", "/v1/threads", _json({
            "thread_id": thread_id,
            "epoch": epoch,
            "wraps": wraps,
            "sign_pub": sign_pub,
            "kx_pub": kx_pub,
            "display_name": display_name,
        }))

    async def register_invite(self, thread_id: str, token: str, wrap: str | None) -> dict[str, Any]:
        return await self._request("POST", f"/v1/threads/{thread_id}/invites", _json({
            "token": token,
            "wrap": wrap,
        }))

    async def join(self, token: str, *, sign_pub: str, kx_pub: str, display_name: str) -> dict[str, Any]:
        return await self._request("POST", "/v1/join", _json({
            "token": token,
            "sign_pub": sign_pub,
            "kx_pub": kx_pub,
            "display_name": display_name,
        }))

    async def list_members(self, thread_id: str) -> list[dict[str, Any]]:
        data = await self._request("GET", f"/v1/threads/{thread_id}/members")
        return list(data.get("members") or [])

    async def set_role(self, thread_id: str, member_id: str, role: str) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/v1/threads/{thread_id}/role",
            _json({"member_id": member_id, "role": role}),
        )

    async def remove_member(
        self,
        thread_id: str,
        member_id: str,
        *,
        epoch: int,
        wraps: dict[str, str],
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/v1/threads/{thread_id}/remove",
            _json({"member_id": member_id, "epoch": epoch, "wraps": wraps}),
        )

    async def put_wraps(self, thread_id: str, epoch: int, wraps: dict[str, str]) -> dict[str, Any]:
        return await self._request(
            "POST", f"/v1/threads/{thread_id}/keys", _json({"epoch": epoch, "wraps": wraps}),
        )

    async def get_wraps(self, thread_id: str) -> list[dict[str, Any]]:
        data = await self._request("GET", f"/v1/threads/{thread_id}/keys")
        return list(data.get("wraps") or [])

    async def audit(self, thread_id: str, since: int = 0) -> list[dict[str, Any]]:
        data = await self._request("GET", f"/v1/threads/{thread_id}/audit?since={int(since)}")
        return list(data.get("audit") or [])

    async def register_directory(
        self, *, display_name: str, handle: str, sign_pub: str, kx_pub: str,
    ) -> dict[str, Any]:
        return await self._request("POST", "/v1/directory", _json({
            "display_name": display_name,
            "handle": handle,
            "sign_pub": sign_pub,
            "kx_pub": kx_pub,
        }))

    async def directory(self, query: str = "") -> list[dict[str, Any]]:
        from urllib.parse import quote
        path = "/v1/directory"
        sign_path = path
        if query:
            # The server verifies the decoded query string aiohttp exposes.
            path = f"/v1/directory?q={quote(query)}"
            sign_path = f"/v1/directory?q={query}"
        data = await self._request("GET", path, sign_path=sign_path)
        return list(data.get("people") or [])

    async def add_member(
        self,
        thread_id: str,
        *,
        member_id: str,
        role: str,
        wrap: str,
        epoch: int,
        sign_pub: str,
        kx_pub: str,
        display_name: str,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/v1/threads/{thread_id}/members",
            _json({
                "member_id": member_id,
                "role": role,
                "wrap": wrap,
                "epoch": epoch,
                "sign_pub": sign_pub,
                "kx_pub": kx_pub,
                "display_name": display_name,
            }),
        )

    async def memberships(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/v1/memberships")
        return list(data.get("threads") or [])

    async def presence(
        self, thread_id: str, *, state: str, agent_name: str = "",
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/v1/threads/{thread_id}/presence",
            _json({"state": state, "agent_name": agent_name}),
        )

    async def list_presence(self, thread_id: str) -> list[dict[str, Any]]:
        data = await self._request("GET", f"/v1/threads/{thread_id}/presence")
        return list(data.get("presence") or [])

    async def relay_view(self, thread_id: str) -> dict[str, Any]:
        data = await self._request("GET", f"/v1/threads/{thread_id}/relay")
        return data if isinstance(data, dict) else {}

    async def put_host_cap(self, thread_id: str, capable: bool) -> None:
        await self._request(
            "POST", f"/v1/threads/{thread_id}/host-cap", _json({"capable": bool(capable)}),
        )

    async def put_member_addr(self, thread_id: str, url: str) -> None:
        await self._request(
            "POST", f"/v1/threads/{thread_id}/member-addr", _json({"url": url}),
        )

    async def put_standby(self, thread_id: str, url: str) -> None:
        await self._request(
            "POST", f"/v1/threads/{thread_id}/standby", _json({"url": url}),
        )

    async def import_replica(self, thread_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        data = await self._request(
            "POST", f"/v1/threads/{thread_id}/replica", _json(payload),
        )
        return data if isinstance(data, dict) else {}

    async def promote_relay(
        self, thread_id: str, *, generation: int, min_seq: int,
    ) -> dict[str, Any]:
        data = await self._request(
            "POST",
            f"/v1/threads/{thread_id}/relay/promote",
            _json({"generation": generation, "min_seq": min_seq}),
        )
        return data if isinstance(data, dict) else {}

    async def demote_relay(self, thread_id: str, relay_url: str = "") -> None:
        await self._request(
            "POST",
            f"/v1/threads/{thread_id}/relay/demote",
            _json({"relay_url": relay_url}),
        )

    async def all_wraps(self, thread_id: str) -> list[dict[str, Any]]:
        data = await self._request("GET", f"/v1/threads/{thread_id}/keys/all")
        return list(data.get("wraps") or [])

    async def put_host_request(self, thread_id: str, request_id: str) -> None:
        await self._request(
            "POST",
            f"/v1/threads/{thread_id}/host-request",
            _json({"request_id": request_id}),
        )

    async def accept_host_request(self, thread_id: str, request_id: str, url: str) -> None:
        await self._request(
            "POST",
            f"/v1/threads/{thread_id}/host-request/accept",
            _json({"request_id": request_id, "url": url}),
        )

    async def host_accepts(self, thread_id: str, request_id: str) -> list[dict[str, Any]]:
        data = await self._request(
            "GET", f"/v1/threads/{thread_id}/host-request/{request_id}",
        )
        return list(data.get("accepts") or [])


def _json(body: dict) -> bytes:
    return json.dumps(body, separators=(",", ":")).encode("utf-8")


def _error_message(payload: bytes) -> str:
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ""
    if isinstance(data, dict):
        return str(data.get("message") or data.get("error") or "")
    return ""


def _error_code(payload: bytes) -> str:
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ""
    if isinstance(data, dict):
        return str(data.get("error") or "")
    return ""


def _build(*, server_url: str, identity: Identity, **kwargs: Any) -> E2EESyncTransport:
    return E2EESyncTransport(server_url=server_url, identity=identity, **kwargs)


register("e2ee", _build)
