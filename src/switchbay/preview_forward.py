"""HTTP streaming and WebSocket forwarding for the Live Preview listener."""

from __future__ import annotations

import asyncio
import gzip
import logging
import zlib
from collections.abc import Mapping
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit

import aiohttp
from aiohttp import ClientWSTimeout, WSMsgType, hdrs, web
from multidict import CIMultiDict

from .preview_labels import DEFAULT_SERVER_ID, PreviewProxyError
from .preview_security import (
    HOP_BY_HOP_RESPONSE,
    REQUEST_DROP,
    WS_HANDSHAKE_HEADERS,
    filter_set_cookie_headers,
    forwarded_proto_for,
    strip_daemon_cookies,
    upstream_host_header,
)
from .preview_remote import rewrite_remote_location
from .preview_proxy_types import (
    HtmlTransform,
    PreviewRoute,
    PreviewTarget,
    SOCKETS_KEY,
    config_of,
    session_of,
)

log = logging.getLogger("switchbay.preview_proxy")


def plain_response(status: int, body: str) -> web.Response:
    return web.Response(
        status=status,
        text=body,
        content_type="text/plain",
        charset="utf-8",
    )


def placeholder_html(state: str, server_id: str) -> str:
    labels = {
        "stopped": "stopped",
        "starting": "starting",
        "failed": "failed",
        "not_approved": "not approved",
        "running": "unavailable",
    }
    word = labels.get(state, state)
    which = (
        "default preview server"
        if server_id == DEFAULT_SERVER_ID
        else f"companion preview server {server_id}"
    )
    return (
        "<!DOCTYPE html>\n"
        "<html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>Preview {word}</title></head><body>\n"
        f"<p>The {which} is {word}.</p>\n"
        "</body></html>\n"
    )


def placeholder_response(
    state: str,
    server_id: str,
    *,
    permissions_policy: str | None = None,
) -> web.Response:
    resp = web.Response(
        status=503,
        text=placeholder_html(state, server_id),
        content_type="text/html",
        charset="utf-8",
        headers={"Cache-Control": "no-store"},
    )
    if permissions_policy:
        resp.headers["Permissions-Policy"] = permissions_policy
    return resp


def filter_request_headers(
    request: web.Request,
    *,
    upstream_base: str,
    preview_host: str,
    preview_authority: str,
    websocket: bool,
    accept_encoding: str | None = None,
) -> dict[str, str]:
    cfg = config_of(request)
    out: dict[str, str] = {}
    for key, value in request.headers.items():
        lower = key.lower()
        if websocket and lower in WS_HANDSHAKE_HEADERS:
            continue
        if websocket and lower in {"connection", "upgrade"}:
            continue
        if lower in REQUEST_DROP or lower.startswith("tailscale-"):
            continue
        if lower == "cookie":
            stripped = strip_daemon_cookies(value)
            if stripped:
                out[key] = stripped
            continue
        if accept_encoding is not None and lower == "accept-encoding":
            continue
        out[key] = value
    if accept_encoding is not None:
        out["Accept-Encoding"] = accept_encoding
    out["Host"] = upstream_host_header(upstream_base)
    out["X-Forwarded-Host"] = preview_authority
    out["X-Forwarded-Proto"] = forwarded_proto_for(
        request.scheme,
        preview_host,
        remote_preview_hosts=cfg.remote_preview_hosts,
        remote_preview_suffixes=cfg.remote_preview_suffixes,
        remote_preview_origins=cfg.remote_preview_origins,
        remote_path_hosts=cfg.remote_path_hosts,
    )
    out["X-Forwarded-For"] = request.remote or "127.0.0.1"
    return out


def header_values(headers: Mapping[str, str], name: str) -> list[str]:
    getall = getattr(headers, "getall", None)
    if callable(getall):
        try:
            return list(getall(name))
        except KeyError:
            return []
    value = headers.get(name)
    return [value] if value else []


def copy_response_headers(
    upstream_headers: Mapping[str, str],
    *,
    preview_host: str,
    permissions_policy: str | None,
) -> CIMultiDict[str]:
    out: CIMultiDict[str] = CIMultiDict()
    set_cookies = header_values(upstream_headers, "Set-Cookie")
    csps = header_values(upstream_headers, "Content-Security-Policy")
    for key, value in upstream_headers.items():
        lower = key.lower()
        if lower in HOP_BY_HOP_RESPONSE:
            continue
        if lower in {
            "set-cookie",
            "content-security-policy",
            "x-content-type-options",
            "referrer-policy",
            "permissions-policy",
        }:
            continue
        out[key] = value
    for csp in csps:
        out.add("Content-Security-Policy", csp)
    for cookie in filter_set_cookie_headers(set_cookies, preview_host=preview_host):
        out.add("Set-Cookie", cookie)
    if permissions_policy:
        out["Permissions-Policy"] = permissions_policy
    return out


def _rewrite_location(
    headers: CIMultiDict[str],
    prefix: str,
    *,
    upstream_base: str,
    preview_origin: str,
) -> None:
    if not prefix:
        return
    location = headers.get("Location")
    if not location:
        return
    headers["Location"] = rewrite_remote_location(
        location,
        prefix,
        upstream_base=upstream_base,
        preview_origin=preview_origin,
    )


def upstream_url(upstream_base: str, path: str, query: str) -> str:
    rel = path if path.startswith("/") else "/" + path
    url = f"{upstream_base}{rel}"
    if query:
        url = f"{url}?{query}"
    return url


def decode_transformed_html(payload: bytes, encoding: str | None) -> bytes:
    coding = (encoding or "").strip().lower()
    if coding in ("", "identity"):
        return payload
    if coding == "gzip":
        return gzip.decompress(payload)
    if coding == "deflate":
        return zlib.decompress(payload)
    raise PreviewProxyError(f"cannot transform HTML with Content-Encoding {coding!r}")


async def proxy_http_transformed(
    upstream: aiohttp.ClientResponse,
    resp_headers: CIMultiDict[str],
    transform: HtmlTransform,
) -> web.Response:
    payload = await upstream.read()
    decoded = decode_transformed_html(payload, upstream.headers.get("Content-Encoding"))
    text = decoded.decode(upstream.charset or "utf-8", errors="replace")
    body = transform(text).encode("utf-8")
    for key in list(resp_headers):
        if key.lower() in {"content-encoding", "content-length"}:
            del resp_headers[key]
    resp_headers["Content-Type"] = "text/html; charset=utf-8"
    return web.Response(status=upstream.status, body=body, headers=resp_headers)


async def proxy_http(
    request: web.Request,
    *,
    upstream_base: str,
    route: PreviewRoute,
    preview_host: str,
    preview_authority: str,
    target: PreviewTarget,
    location_prefix: str = "",
) -> web.StreamResponse:
    session = session_of(request)
    url = upstream_url(upstream_base, route.upstream_path, request.query_string)
    transform = target.html_transform
    headers = filter_request_headers(
        request,
        upstream_base=upstream_base,
        preview_host=preview_host,
        preview_authority=preview_authority,
        websocket=False,
        accept_encoding="identity" if transform is not None else None,
    )
    stream: web.StreamResponse | None = None
    try:
        async with session.request(
            request.method,
            url,
            headers=headers,
            data=request.content if request.can_read_body else None,
            allow_redirects=False,
        ) as upstream:
            resp_headers = copy_response_headers(
                upstream.headers,
                preview_host=preview_host,
                permissions_policy=target.permissions_policy,
            )
            _rewrite_location(
                resp_headers,
                location_prefix,
                upstream_base=upstream_base,
                preview_origin=f"https://{preview_authority}",
            )
            content_type = (upstream.headers.get("Content-Type") or "").split(";")[0]
            if (
                transform is not None
                and request.method.upper() != "HEAD"
                and content_type.strip().lower() == "text/html"
            ):
                return await proxy_http_transformed(upstream, resp_headers, transform)

            stream = web.StreamResponse(status=upstream.status, headers=resp_headers)
            await stream.prepare(request)
            if request.method.upper() != "HEAD":
                async for chunk in upstream.content.iter_chunked(64 * 1024):
                    await stream.write(chunk)
            await stream.write_eof()
            return stream
    except (
        OSError,
        asyncio.TimeoutError,
        aiohttp.ClientError,
        PreviewProxyError,
        zlib.error,
    ) as exc:
        log.warning("preview upstream failed %s: %s", url, exc)
        if stream is not None and stream.prepared:
            if request.transport is not None:
                request.transport.close()
            return stream
        return placeholder_response("failed", route.server_id)


def ws_upstream_url(upstream_base: str, path: str, query: str) -> str:
    http_url = upstream_url(upstream_base, path, query)
    parts = urlsplit(http_url)
    scheme = "wss" if parts.scheme == "https" else "ws"
    return urlunsplit((scheme, parts.netloc, parts.path, parts.query, ""))


def client_ws_protocols(request: web.Request) -> list[str]:
    proto = request.headers.get(hdrs.SEC_WEBSOCKET_PROTOCOL)
    if not proto:
        return []
    return [p.strip() for p in proto.split(",") if p.strip()]


class WsPeer(Protocol):
    def __aiter__(self): ...

    async def send_str(self, data: str) -> None: ...

    async def send_bytes(self, data: bytes) -> None: ...

    async def ping(self, message: bytes = b"") -> None: ...

    async def pong(self, message: bytes = b"") -> None: ...

    async def close(self, *, code: int = 1000, message: bytes = b"") -> bool: ...


async def forward_ws_messages(source: WsPeer, dest: WsPeer) -> None:
    async for msg in source:  # type: ignore[attr-defined]
        if msg.type == WSMsgType.TEXT:
            await dest.send_str(msg.data)
        elif msg.type == WSMsgType.BINARY:
            await dest.send_bytes(msg.data)
        elif msg.type == WSMsgType.PING:
            await dest.ping(msg.data)
        elif msg.type == WSMsgType.PONG:
            await dest.pong(msg.data)
        elif msg.type == WSMsgType.CLOSE:
            extra = msg.extra or ""
            message = extra.encode("utf-8") if isinstance(extra, str) else extra
            code = msg.data if isinstance(msg.data, int) and msg.data else 1000
            await dest.close(code=code, message=message)
            return
        elif msg.type in (WSMsgType.CLOSED, WSMsgType.CLOSING, WSMsgType.ERROR):
            return


async def relay_ws_pair(
    ws_client: web.WebSocketResponse,
    ws_upstream: aiohttp.ClientWebSocketResponse,
) -> None:
    client_to_up = asyncio.create_task(forward_ws_messages(ws_client, ws_upstream))
    up_to_client = asyncio.create_task(forward_ws_messages(ws_upstream, ws_client))
    done, pending = await asyncio.wait(
        {client_to_up, up_to_client},
        return_when=asyncio.FIRST_COMPLETED,
    )
    for task in pending:
        task.cancel()
    for task in done | pending:
        try:
            await task
        except asyncio.CancelledError:
            pass
        except (ConnectionResetError, RuntimeError) as exc:
            log.info("preview websocket relay ended: %s", exc)


async def proxy_websocket(
    request: web.Request,
    *,
    upstream_base: str,
    route: PreviewRoute,
    preview_host: str,
    preview_authority: str,
) -> web.StreamResponse:
    session = session_of(request)
    url = ws_upstream_url(upstream_base, route.upstream_path, request.query_string)
    headers = filter_request_headers(
        request,
        upstream_base=upstream_base,
        preview_host=preview_host,
        preview_authority=preview_authority,
        websocket=True,
    )
    headers.pop("Host", None)
    try:
        ws_upstream = await session.ws_connect(
            url,
            headers=headers,
            protocols=client_ws_protocols(request),
            autoping=False,
            autoclose=False,
            compress=0,
            timeout=ClientWSTimeout(ws_close=5),
        )
    except (OSError, asyncio.TimeoutError, aiohttp.ClientError, aiohttp.WebSocketError) as exc:
        log.warning("preview websocket upstream failed %s: %s", url, exc)
        return placeholder_response("failed", route.server_id)

    selected = ws_upstream.protocol
    ws_client = web.WebSocketResponse(
        protocols=(selected,) if selected else (),
        autoping=False,
        autoclose=False,
        compress=False,
    )
    sockets: set = request.app[SOCKETS_KEY]
    sockets.add(ws_client)
    sockets.add(ws_upstream)
    try:
        await ws_client.prepare(request)
        await relay_ws_pair(ws_client, ws_upstream)
    except (OSError, asyncio.TimeoutError, aiohttp.ClientError, aiohttp.WebSocketError) as exc:
        log.warning("preview websocket relay failed %s: %s", url, exc)
        if not ws_client.closed and ws_client.prepared:
            await ws_client.close(code=1011, message=b"upstream unavailable")
    finally:
        sockets.discard(ws_client)
        sockets.discard(ws_upstream)
        if not ws_client.closed:
            await ws_client.close()
        if not ws_upstream.closed:
            await ws_upstream.close()
    return ws_client
