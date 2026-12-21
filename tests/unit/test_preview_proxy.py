"""Isolated Live Preview proxy listener on port 8769."""

from __future__ import annotations

import gzip
import hashlib
import time
from pathlib import Path

import pytest
from aiohttp import ClientSession, WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from switchbay import preview_proxy
from switchbay.preview_proxy import (
    DEFAULT_PERMISSIONS_POLICY,
    DictPreviewResolver,
    PreviewProxy,
    PreviewProxyConfig,
    PreviewTarget,
    StaticPreviewServer,
)


def _label(workspace: Path) -> str:
    return preview_proxy.preview_label_for_workspace(workspace)


def _host(label: str, port: int) -> str:
    return f"{label}.localhost:{port}"


async def _start_upstream(app: web.Application) -> TestServer:
    server = TestServer(app)
    await server.start_server()
    return server


def _upstream_origin(server: TestServer) -> str:
    return f"http://127.0.0.1:{server.port}"


# ── Label generation ─────────────────────────────────────────────────


def test_preview_label_is_dns_safe_and_deterministic(tmp_path: Path):
    ws = tmp_path / "My Project_v2"
    ws.mkdir()
    first = preview_proxy.preview_label_for_workspace(ws)
    second = preview_proxy.preview_label_for_workspace(ws)
    assert first == second
    assert first == first.lower()
    assert len(first) <= 63
    assert not first.startswith("-")
    assert not first.endswith("-")
    assert all(c.isalnum() or c == "-" for c in first)
    digest = hashlib.sha256(str(ws.resolve()).encode("utf-8")).hexdigest()[:8]
    assert first.endswith("-" + digest)
    assert first.startswith("my-project-v2-")


def test_preview_label_unique_per_resolved_path(tmp_path: Path):
    a = tmp_path / "alpha" / "app"
    b = tmp_path / "beta" / "app"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    assert preview_proxy.preview_label_for_workspace(a) != (
        preview_proxy.preview_label_for_workspace(b)
    )


def test_preview_urls_and_base_path(tmp_path: Path):
    ws = tmp_path / "demo"
    ws.mkdir()
    label = _label(ws)
    assert preview_proxy.default_preview_url(ws) == f"http://{label}.localhost:8769/"
    assert preview_proxy.companion_preview_url(ws, "telemetry") == (
        f"http://{label}.localhost:8769/_sb/telemetry/"
    )
    assert preview_proxy.preview_base_path() == "/"
    assert preview_proxy.preview_base_path("default") == "/"
    assert preview_proxy.preview_base_path("telemetry") == "/_sb/telemetry/"
    assert preview_proxy.default_preview_url(ws, port=9001) == (
        f"http://{label}.localhost:9001/"
    )


def test_preview_label_truncates_to_dns_limit(tmp_path: Path):
    ws = tmp_path / ("n" * 80)
    ws.mkdir()
    label = preview_proxy.preview_label_for_workspace(ws)
    assert len(label) <= 63
    assert preview_proxy._DNS_LABEL_RE.fullmatch(label)


def test_preview_label_non_ascii_and_symbols_fallback(tmp_path: Path):
    unicode_ws = tmp_path / "日本語"
    unicode_ws.mkdir()
    label = preview_proxy.preview_label_for_workspace(unicode_ws)
    digest = hashlib.sha256(str(unicode_ws.resolve()).encode("utf-8")).hexdigest()[:8]
    assert label == f"ws-{digest}"
    assert preview_proxy._DNS_LABEL_RE.fullmatch(label)

    symbols = tmp_path / "@@@"
    symbols.mkdir()
    symbol_label = preview_proxy.preview_label_for_workspace(symbols)
    symbol_digest = hashlib.sha256(str(symbols.resolve()).encode("utf-8")).hexdigest()[:8]
    assert symbol_label == f"ws-{symbol_digest}"


# ── Origin helper ────────────────────────────────────────────────────


def test_is_preview_origin_matches_workspace_localhost():
    assert preview_proxy.is_preview_origin("http://demo-abcd1234.localhost:8769")
    assert preview_proxy.is_preview_origin("http://demo-abcd1234.localhost:8769/")
    assert not preview_proxy.is_preview_origin("http://127.0.0.1:8765")
    assert not preview_proxy.is_preview_origin("http://localhost:8765")
    assert not preview_proxy.is_preview_origin("http://localhost:8769")
    assert preview_proxy.is_preview_origin(
        "https://preview.example:443",
        remote_preview_origins=("https://preview.example:443",),
    )
    assert preview_proxy.is_preview_origin("http://a.b.localhost:8769")


# ── Listener: Host checks, routing, headers, cookies, WS ─────────────


@pytest.fixture
async def preview_stack(tmp_path: Path):
    """Default + companion upstreams behind a port-0 preview listener."""
    seen: dict[str, object] = {}

    async def default_handler(request: web.Request) -> web.Response:
        seen["default_path"] = request.path
        seen["default_host"] = request.headers.get("Host")
        seen["default_xfh"] = request.headers.get("X-Forwarded-Host")
        seen["default_xfp"] = request.headers.get("X-Forwarded-Proto")
        seen["default_cookie"] = request.headers.get("Cookie")
        headers = {
            "X-Upstream": "default",
            "Set-Cookie": "hostonly=1; Path=/",
        }
        if request.path == "/cookies":
            resp = web.Response(text="cookies", headers={"X-Upstream": "default"})
            resp.headers.add("Set-Cookie", "hostonly=1; Path=/")
            resp.headers.add("Set-Cookie", "wide=1; Domain=.localhost; Path=/")
            resp.headers.add("Set-Cookie", "evil=1; Domain=evil.com; Path=/")
            resp.headers.add(
                "Set-Cookie",
                f"ok=1; Domain={seen['preview_host']}; Path=/",
            )
            return resp
        if request.path == "/csp":
            return web.Response(
                text="<html>csp</html>",
                content_type="text/html",
                headers={
                    "Content-Security-Policy": "default-src 'self'; frame-ancestors *",
                },
            )
        if request.path == "/@vite/client" or request.path == "/assets/app.js":
            return web.Response(text=f"asset:{request.path}", headers=headers)
        return web.Response(text=f"default:{request.path}", headers=headers)

    async def companion_handler(request: web.Request) -> web.Response:
        seen["companion_path"] = request.path
        seen["companion_host"] = request.headers.get("Host")
        return web.Response(text=f"companion:{request.path}")

    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(autoping=False, autoclose=False)
        await ws.prepare(request)
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                await ws.send_str("echo:" + msg.data)
            elif msg.type == WSMsgType.BINARY:
                await ws.send_bytes(b"echo:" + msg.data)
            elif msg.type == WSMsgType.PING:
                await ws.pong(msg.data)
            elif msg.type == WSMsgType.CLOSE:
                await ws.close()
                break
        return ws

    default_app = web.Application()
    default_app.router.add_get("/ws-hmr", ws_handler)
    default_app.router.add_route("*", "/", default_handler)
    default_app.router.add_route("*", "/{path:.*}", default_handler)
    default_server = await _start_upstream(default_app)

    companion_app = web.Application()
    companion_app.router.add_route("*", "/", companion_handler)
    companion_app.router.add_route("*", "/{path:.*}", companion_handler)
    companion_server = await _start_upstream(companion_app)

    ws = tmp_path / "workspace"
    ws.mkdir()
    label = _label(ws)
    resolver = DictPreviewResolver()
    resolver.set_server(
        label,
        "default",
        PreviewTarget(upstream_url=_upstream_origin(default_server), state="running"),
    )
    resolver.set_server(
        label,
        "telemetry",
        PreviewTarget(
            upstream_url=_upstream_origin(companion_server),
            state="running",
        ),
    )
    resolver.set_server(
        label,
        "gated",
        PreviewTarget(
            upstream_url=_upstream_origin(default_server),
            state="running",
            permissions_policy="camera=(self), microphone=(), geolocation=()",
        ),
    )
    resolver.set_server(
        label,
        "down",
        PreviewTarget(upstream_url=None, state="stopped"),
    )

    proxy = PreviewProxy(
        resolver,
        PreviewProxyConfig(port=0, daemon_port=8765),
    )
    port = await proxy.start()
    seen["preview_host"] = f"{label}.localhost"
    seen["label"] = label
    seen["port"] = port
    session = ClientSession()
    try:
        yield {
            "session": session,
            "port": port,
            "label": label,
            "seen": seen,
            "proxy": proxy,
            "resolver": resolver,
            "workspace": ws,
        }
    finally:
        await session.close()
        await proxy.stop()
        await default_server.close()
        await companion_server.close()


async def _get(stack, path: str, *, host: str | None = None, **kwargs):
    session: ClientSession = stack["session"]
    port = stack["port"]
    headers = dict(kwargs.pop("headers", {}))
    headers["Host"] = host if host is not None else _host(stack["label"], port)
    return await session.get(
        f"http://127.0.0.1:{port}{path}",
        headers=headers,
        **kwargs,
    )


def _assert_mandatory_headers(resp, *, permissions: str = DEFAULT_PERMISSIONS_POLICY):
    csp = resp.headers.get("Content-Security-Policy", "")
    assert "frame-ancestors" in csp
    assert "http://127.0.0.1:8765" in csp
    assert "http://localhost:8765" in csp
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("Referrer-Policy") == "no-referrer"
    assert resp.headers.get("Permissions-Policy") == permissions


@pytest.mark.asyncio
async def test_bare_localhost_and_loopback_hosts_refused(preview_stack):
    port = preview_stack["port"]
    for host in (
        "localhost",
        f"localhost:{port}",
        "127.0.0.1",
        f"127.0.0.1:{port}",
        "[::1]",
        f"[::1]:{port}",
        "evil.example",
    ):
        resp = await _get(preview_stack, "/", host=host)
        assert resp.status == 403, host
        _assert_mandatory_headers(resp)
        await resp.release()


@pytest.mark.asyncio
async def test_malformed_host_is_400(preview_stack):
    resp = await _get(preview_stack, "/", host="not a host")
    assert resp.status == 400
    _assert_mandatory_headers(resp)
    await resp.release()


@pytest.mark.asyncio
async def test_unknown_workspace_and_companion_are_404(preview_stack):
    port = preview_stack["port"]
    resp = await _get(preview_stack, "/", host=f"no-such-ws.localhost:{port}")
    assert resp.status == 404
    _assert_mandatory_headers(resp)
    await resp.release()

    resp = await _get(preview_stack, "/_sb/missing/")
    assert resp.status == 404
    _assert_mandatory_headers(resp)
    await resp.release()


@pytest.mark.asyncio
async def test_api_and_ws_on_preview_port_never_reach_daemon(preview_stack):
    port = preview_stack["port"]
    # No matching workspace: reserved daemon paths 404 on the preview listener.
    for path in ("/api/health", "/api/tree", "/ws"):
        resp = await _get(
            preview_stack, path, host=f"unknown-label.localhost:{port}"
        )
        assert resp.status == 404, path
        body = await resp.text()
        assert "switchbay" not in body.lower()
        await resp.release()

    # Bare loopback never reaches a daemon route table either.
    resp = await _get(preview_stack, "/api/health", host=f"127.0.0.1:{port}")
    assert resp.status == 403
    await resp.release()


@pytest.mark.asyncio
async def test_default_server_root_and_root_relative_assets(preview_stack):
    resp = await _get(preview_stack, "/")
    assert resp.status == 200
    assert await resp.text() == "default:/"
    _assert_mandatory_headers(resp)
    await resp.release()

    resp = await _get(preview_stack, "/@vite/client")
    assert resp.status == 200
    assert await resp.text() == "asset:/@vite/client"
    await resp.release()

    resp = await _get(preview_stack, "/assets/app.js")
    assert resp.status == 200
    assert await resp.text() == "asset:/assets/app.js"
    await resp.release()

    seen = preview_stack["seen"]
    assert seen["default_path"] == "/assets/app.js"


@pytest.mark.asyncio
async def test_companion_prefix_stripped(preview_stack):
    resp = await _get(preview_stack, "/_sb/telemetry/")
    assert resp.status == 200
    assert await resp.text() == "companion:/"
    await resp.release()

    resp = await _get(preview_stack, "/_sb/telemetry/metrics")
    assert resp.status == 200
    assert await resp.text() == "companion:/metrics"
    assert preview_stack["seen"]["companion_path"] == "/metrics"
    await resp.release()

    resp = await _get(preview_stack, "/_sb/telemetry", allow_redirects=False)
    assert resp.status == 308
    assert resp.headers["Location"].endswith("/_sb/telemetry/")
    _assert_mandatory_headers(resp)
    await resp.release()


@pytest.mark.asyncio
async def test_forwarded_host_and_rewritten_upstream_host(preview_stack):
    resp = await _get(preview_stack, "/who")
    assert resp.status == 200
    await resp.release()
    seen = preview_stack["seen"]
    port = preview_stack["port"]
    label = preview_stack["label"]
    assert seen["default_host"] == f"127.0.0.1:{seen['default_host'].split(':')[1]}"
    assert str(seen["default_host"]).startswith("127.0.0.1:")
    assert seen["default_xfh"] == f"{label}.localhost:{port}"
    assert seen["default_xfp"] == "http"


@pytest.mark.asyncio
async def test_foreign_set_cookie_stripped_host_only_passes(preview_stack):
    resp = await _get(preview_stack, "/cookies")
    assert resp.status == 200
    cookies = resp.headers.getall("Set-Cookie")
    joined = "\n".join(cookies)
    assert "hostonly=1" in joined
    assert "ok=1" in joined
    assert "Domain=.localhost" not in joined
    assert "evil.com" not in joined
    assert "wide=1" not in joined
    assert "evil=1" not in joined
    await resp.release()


@pytest.mark.asyncio
async def test_daemon_session_cookies_are_not_forwarded(preview_stack):
    resp = await _get(
        preview_stack,
        "/cookie-in",
        headers={"Cookie": "switchbay_session=secret; app=ok"},
    )
    assert resp.status == 200
    await resp.release()
    forwarded = preview_stack["seen"]["default_cookie"]
    assert forwarded == "app=ok"

    resp = await _get(
        preview_stack,
        "/cookie-in",
        headers={"Cookie": "session=abc; foo=1"},
    )
    assert resp.status == 200
    await resp.release()
    assert preview_stack["seen"]["default_cookie"] == "session=abc; foo=1"


@pytest.mark.asyncio
async def test_permissions_policy_override(preview_stack):
    resp = await _get(preview_stack, "/_sb/gated/")
    assert resp.status == 200
    _assert_mandatory_headers(
        resp,
        permissions="camera=(self), microphone=(), geolocation=()",
    )
    await resp.release()


@pytest.mark.asyncio
async def test_upstream_csp_frame_ancestors_not_weakened(preview_stack):
    resp = await _get(preview_stack, "/csp")
    assert resp.status == 200
    csp = resp.headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "frame-ancestors" in csp
    assert "*" not in csp.split("frame-ancestors", 1)[1]
    assert "http://127.0.0.1:8765" in csp
    _assert_mandatory_headers(resp)
    await resp.release()


@pytest.mark.asyncio
async def test_stopped_server_returns_placeholder(preview_stack):
    resp = await _get(preview_stack, "/_sb/down/")
    assert resp.status == 503
    body = await resp.text()
    assert "stopped" in body
    assert "companion preview server down" in body
    _assert_mandatory_headers(resp)
    await resp.release()


@pytest.mark.asyncio
async def test_websocket_upgrade_forwarding(preview_stack):
    session: ClientSession = preview_stack["session"]
    port = preview_stack["port"]
    host = _host(preview_stack["label"], port)
    async with session.ws_connect(
        f"http://127.0.0.1:{port}/ws-hmr",
        headers={"Host": host},
        autoping=False,
        autoclose=False,
    ) as ws:
        await ws.send_str("vite")
        msg = await ws.receive(timeout=5)
        assert msg.type == WSMsgType.TEXT
        assert msg.data == "echo:vite"
        await ws.send_bytes(b"bin")
        msg = await ws.receive(timeout=5)
        assert msg.type == WSMsgType.BINARY
        assert msg.data == b"echo:bin"
        await ws.ping(b"p")
        pong = await ws.receive(timeout=5)
        assert pong.type == WSMsgType.PONG
        assert pong.data == b"p"
        await ws.close()


# ── Daemon :8765 preview-origin refusal ──────────────────────────────


@pytest.mark.asyncio
async def test_reject_preview_origins_middleware_blocks_preview_origin():
    async def handler(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    app = web.Application(
        middlewares=[preview_proxy.reject_preview_origins_middleware()],
    )
    app.router.add_get("/api/health", handler)

    async with TestClient(TestServer(app)) as client:
        blocked = await client.get(
            "/api/health",
            headers={"Origin": "http://demo-abcd1234.localhost:8769"},
        )
        assert blocked.status == 403

        allowed_ip = await client.get(
            "/api/health",
            headers={"Origin": "http://127.0.0.1:8765"},
        )
        assert allowed_ip.status == 200
        assert (await allowed_ip.json())["ok"] is True

        allowed_local = await client.get(
            "/api/health",
            headers={"Origin": "http://localhost:8765"},
        )
        assert allowed_local.status == 200


# ── StaticPreviewServer ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_static_preview_server_serves_index_and_blocks_traversal(tmp_path: Path):
    root = tmp_path / "dist"
    root.mkdir()
    (root / "index.html").write_text("<html>home</html>", encoding="utf-8")
    (root / "app.js").write_text("console.log(1)", encoding="utf-8")
    secret = tmp_path / "secret.txt"
    secret.write_text("nope", encoding="utf-8")

    server = StaticPreviewServer(root)
    port = await server.start()
    try:
        async with ClientSession() as session:
            home = await session.get(f"http://127.0.0.1:{port}/")
            assert home.status == 200
            assert "home" in await home.text()

            asset = await session.get(f"http://127.0.0.1:{port}/app.js")
            assert asset.status == 200
            assert "console.log" in await asset.text()

            traversal = await session.get(
                f"http://127.0.0.1:{port}/../secret.txt"
            )
            # aiohttp may normalize ../ before the handler; either way
            # the secret must not be served.
            body = await traversal.text()
            assert "nope" not in body
            assert traversal.status in (404, 400)

            encoded = await session.get(
                f"http://127.0.0.1:{port}/%2e%2e/secret.txt"
            )
            encoded_body = await encoded.text()
            assert "nope" not in encoded_body
            assert encoded.status == 404
    finally:
        await server.stop()


# ── Regression tests for review defects 1–7 ───────────────────────────


async def _proxy_with_upstream(handler_setup, *, target_kwargs=None, server_id="default"):
    up_app = web.Application()
    handler_setup(up_app)
    up_server = await _start_upstream(up_app)
    resolver = DictPreviewResolver()
    kwargs = {"upstream_url": _upstream_origin(up_server), "state": "running"}
    if target_kwargs:
        kwargs.update(target_kwargs)
    resolver.set_server("reg-label", server_id, PreviewTarget(**kwargs))
    if server_id != "default":
        resolver.set_server(
            "reg-label",
            "default",
            PreviewTarget(upstream_url=_upstream_origin(up_server), state="running"),
        )
    proxy = PreviewProxy(resolver, PreviewProxyConfig(port=0))
    port = await proxy.start()
    session = ClientSession()
    return {
        "session": session,
        "port": port,
        "proxy": proxy,
        "up_server": up_server,
        "host": f"reg-label.localhost:{port}",
    }


async def _close_reg(stack) -> None:
    await stack["session"].close()
    await stack["proxy"].stop()
    await stack["up_server"].close()


@pytest.mark.asyncio
async def test_websocket_subprotocol_and_extensions_are_negotiated():
    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(protocols=("vite-hmr",), compress=True)
        await ws.prepare(request)
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                await ws.send_str("echo:" + msg.data)
            elif msg.type == WSMsgType.CLOSE:
                break
        return ws

    def setup(app: web.Application) -> None:
        app.router.add_get("/hmr", ws_handler)

    stack = await _proxy_with_upstream(setup)
    try:
        async with stack["session"].ws_connect(
            f"http://127.0.0.1:{stack['port']}/hmr",
            headers={"Host": stack["host"]},
            protocols=("vite-hmr",),
            compress=15,
        ) as ws:
            assert ws.protocol == "vite-hmr"
            await ws.send_str("vite")
            msg = await ws.receive(timeout=5)
            assert msg.type == WSMsgType.TEXT
            assert msg.data == "echo:vite"
    finally:
        await _close_reg(stack)


@pytest.mark.asyncio
async def test_preview_proxy_stop_closes_open_websockets_promptly():
    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for _msg in ws:
            pass
        return ws

    def setup(app: web.Application) -> None:
        app.router.add_get("/hold", ws_handler)

    stack = await _proxy_with_upstream(setup)
    ws = await stack["session"].ws_connect(
        f"http://127.0.0.1:{stack['port']}/hold",
        headers={"Host": stack["host"]},
    )
    started = time.monotonic()
    await stack["proxy"].stop()
    elapsed = time.monotonic() - started
    assert elapsed < 5.0
    await ws.close()
    await stack["session"].close()
    await stack["up_server"].close()


@pytest.mark.asyncio
async def test_upstream_client_error_returns_failed_placeholder():
    def setup(app: web.Application) -> None:
        async def ok(_request: web.Request) -> web.Response:
            return web.Response(text="ok")

        app.router.add_get("/ok", ok)

    stack = await _proxy_with_upstream(setup, server_id="telemetry")
    await stack["up_server"].close()
    try:
        resp = await stack["session"].get(
            f"http://127.0.0.1:{stack['port']}/_sb/telemetry/ok",
            headers={"Host": stack["host"]},
        )
        assert resp.status == 503
        body = await resp.text()
        assert "failed" in body
        assert "companion preview server telemetry" in body
        _assert_mandatory_headers(resp)
        await resp.release()
    finally:
        await stack["session"].close()
        await stack["proxy"].stop()


@pytest.mark.asyncio
async def test_post_forwards_content_length():
    seen: dict[str, str | None] = {}

    async def post_handler(request: web.Request) -> web.Response:
        seen["content_length"] = request.headers.get("Content-Length")
        seen["transfer_encoding"] = request.headers.get("Transfer-Encoding")
        body = await request.read()
        return web.Response(text=body.decode("utf-8"))

    def setup(app: web.Application) -> None:
        app.router.add_post("/submit", post_handler)

    stack = await _proxy_with_upstream(setup)
    try:
        resp = await stack["session"].post(
            f"http://127.0.0.1:{stack['port']}/submit",
            data=b"hello",
            headers={"Host": stack["host"], "Content-Length": "5"},
        )
        assert resp.status == 200
        assert await resp.text() == "hello"
        assert seen["content_length"] == "5"
        assert seen.get("transfer_encoding") in (None, "")
    finally:
        await _close_reg(stack)


@pytest.mark.asyncio
async def test_html_transform_decompresses_gzip_upstream():
    async def gz_handler(_request: web.Request) -> web.Response:
        raw = b"<html>hello</html>"
        return web.Response(
            body=gzip.compress(raw),
            headers={
                "Content-Type": "text/html",
                "Content-Encoding": "gzip",
            },
        )

    def setup(app: web.Application) -> None:
        app.router.add_get("/page", gz_handler)

    stack = await _proxy_with_upstream(
        setup,
        target_kwargs={"html_transform": lambda html: html.replace("hello", "world")},
    )
    try:
        resp = await stack["session"].get(
            f"http://127.0.0.1:{stack['port']}/page",
            headers={"Host": stack["host"], "Accept-Encoding": "gzip"},
        )
        assert resp.status == 200
        body = await resp.text()
        assert "world" in body
        assert "hello" not in body
        encoding = (resp.headers.get("Content-Encoding") or "").lower()
        assert encoding in ("", "identity")
    finally:
        await _close_reg(stack)


@pytest.mark.asyncio
async def test_multiple_upstream_csp_headers_are_preserved():
    async def csp_handler(_request: web.Request) -> web.Response:
        resp = web.Response(text="<html>csp</html>", content_type="text/html")
        resp.headers.add("Content-Security-Policy", "default-src 'none'")
        resp.headers.add("Content-Security-Policy", "frame-ancestors *")
        return resp

    def setup(app: web.Application) -> None:
        app.router.add_get("/csp2", csp_handler)

    stack = await _proxy_with_upstream(setup)
    try:
        resp = await stack["session"].get(
            f"http://127.0.0.1:{stack['port']}/csp2",
            headers={"Host": stack["host"]},
        )
        assert resp.status == 200
        joined = " ".join(resp.headers.getall("Content-Security-Policy"))
        assert "default-src 'none'" in joined
        assert "*" not in joined.split("frame-ancestors", 1)[-1]
        _assert_mandatory_headers(resp)
        await resp.release()
    finally:
        await _close_reg(stack)


async def _ws_upgrade(session, port: int, path: str, host: str):
    return await session.get(
        f"http://127.0.0.1:{port}{path}",
        headers={
            "Host": host,
            "Upgrade": "websocket",
            "Connection": "Upgrade",
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
            "Sec-WebSocket-Version": "13",
        },
    )


@pytest.mark.asyncio
async def test_websocket_upgrade_to_refused_upstream_returns_placeholder():
    def setup(app: web.Application) -> None:
        async def ok(_request: web.Request) -> web.Response:
            return web.Response(text="ok")

        app.router.add_get("/ws", ok)

    default_stack = await _proxy_with_upstream(setup)
    await default_stack["up_server"].close()
    try:
        resp = await _ws_upgrade(
            default_stack["session"],
            default_stack["port"],
            "/ws",
            default_stack["host"],
        )
        assert resp.status == 503
        body = await resp.text()
        assert "failed" in body
        assert "default preview server" in body
        _assert_mandatory_headers(resp)
        await resp.release()
    finally:
        await default_stack["session"].close()
        await default_stack["proxy"].stop()

    companion_stack = await _proxy_with_upstream(setup, server_id="telemetry")
    await companion_stack["up_server"].close()
    try:
        resp = await _ws_upgrade(
            companion_stack["session"],
            companion_stack["port"],
            "/_sb/telemetry/ws",
            companion_stack["host"],
        )
        assert resp.status == 503
        body = await resp.text()
        assert "failed" in body
        assert "companion preview server telemetry" in body
        _assert_mandatory_headers(resp)
        await resp.release()
    finally:
        await companion_stack["session"].close()
        await companion_stack["proxy"].stop()


@pytest.mark.asyncio
async def test_html_transform_malformed_deflate_returns_placeholder():
    async def bad_deflate(_request: web.Request) -> web.Response:
        return web.Response(
            body=b"not-deflate",
            headers={
                "Content-Type": "text/html",
                "Content-Encoding": "deflate",
            },
        )

    def setup(app: web.Application) -> None:
        app.router.add_get("/page", bad_deflate)

    stack = await _proxy_with_upstream(
        setup,
        target_kwargs={"html_transform": lambda html: html},
    )
    try:
        resp = await stack["session"].get(
            f"http://127.0.0.1:{stack['port']}/page",
            headers={"Host": stack["host"]},
        )
        assert resp.status == 503
        body = await resp.text()
        assert "failed" in body
        _assert_mandatory_headers(resp)
        await resp.release()
    finally:
        await _close_reg(stack)
