"""Remote preview paths, Tailscale identity, and the isolated preview origin."""

from __future__ import annotations

import pytest
from aiohttp import ClientSession, WSMsgType, WSServerHandshakeError, web
from aiohttp.test_utils import TestClient, TestServer

from switchbay import daemon, preview_errors, preview_manifest
from switchbay.preview_labels import preview_label_for_workspace
from switchbay.preview_proxy import (
    DictPreviewResolver,
    PreviewProxy,
    PreviewProxyConfig,
    PreviewTarget,
)
from switchbay.preview_runtime import PreviewRuntime
from switchbay.preview_remote import rewrite_remote_location
from switchbay.tailscale_identity import (
    decide_identity,
    peer_is_loopback,
    valid_login,
)
from switchbay.tailscale_serve import TailscaleServeConfig

HOST = "switchbay.example.ts.net"
LABEL = "demo-abcd1234"
UI = f"https://{HOST}:8443"
PREVIEW = f"https://{HOST}:8444"


def _trust(request: object) -> bool:
    headers = getattr(request, "headers", {})
    return headers.get("X-Test-Tailscale-Proxy") == "yes"


def _remote_headers(
    *,
    login: str | None = "ada@example.com",
    trust: bool = True,
    host: str = f"{HOST}:8444",
) -> dict[str, str]:
    headers = {"Host": host}
    if login is not None:
        headers["Tailscale-User-Login"] = login
        headers["Tailscale-User-Name"] = "Ada Lovelace"
    if trust:
        headers["X-Test-Tailscale-Proxy"] = "yes"
    return headers


async def _listen(app: web.Application) -> tuple[web.AppRunner, int]:
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, int(runner.addresses[0][1])


@pytest.fixture
async def remote_preview(tmp_path):
    seen: dict[str, object] = {}

    async def default_handler(request: web.Request) -> web.Response:
        seen["default_path"] = request.path
        seen["default_host"] = request.headers.get("Host")
        seen["default_proto"] = request.headers.get("X-Forwarded-Proto")
        seen["default_xfh"] = request.headers.get("X-Forwarded-Host")
        seen["default_login"] = request.headers.get("Tailscale-User-Login")
        seen["default_names"] = {key.lower() for key in request.headers}
        if request.path == "/page":
            return web.Response(text="<html><head></head><body>ok</body></html>", content_type="text/html")
        if request.path == "/go":
            return web.Response(status=302, headers={"Location": "/login"})
        return web.Response(text=f"default:{request.path}")

    async def companion_handler(request: web.Request) -> web.Response:
        seen["companion_path"] = request.path
        seen["companion_login"] = request.headers.get("Tailscale-User-Login")
        if request.path == "/go":
            return web.Response(status=302, headers={"Location": "/login"})
        return web.Response(text=f"companion:{request.path}")

    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        seen["ws_path"] = request.path
        seen["ws_login"] = request.headers.get("Tailscale-User-Login")
        ws = web.WebSocketResponse(autoping=False, autoclose=False)
        await ws.prepare(request)
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                await ws.send_str("echo:" + msg.data)
            elif msg.type == WSMsgType.CLOSE:
                break
        return ws

    default_app = web.Application()
    default_app.router.add_get("/{path:.*}", default_handler)
    default_app.router.add_get("/", default_handler)
    companion_app = web.Application()
    companion_app.router.add_get("/{path:.*}", companion_handler)
    companion_app.router.add_get("/", companion_handler)
    ws_app = web.Application()
    ws_app.router.add_get("/socket", ws_handler)
    ws_app.router.add_get("/_sb/telemetry/socket", ws_handler)

    default_runner, default_port = await _listen(default_app)
    companion_runner, companion_port = await _listen(companion_app)
    # One upstream serves both HTTP and the websocket paths used below.
    # The companion HTTP app is separate so a mis-route cannot look like success.
    ws_runner, ws_port = await _listen(ws_app)
    workspace = tmp_path / "demo"
    workspace.mkdir()
    resolver = DictPreviewResolver()
    resolver.set_server(
        LABEL,
        "default",
        PreviewTarget(upstream_url=f"http://127.0.0.1:{default_port}", state="running"),
    )
    resolver.set_server(
        LABEL,
        "telemetry",
        PreviewTarget(upstream_url=f"http://127.0.0.1:{companion_port}", state="running"),
    )
    resolver.set_server(
        LABEL,
        "live",
        PreviewTarget(upstream_url=f"http://127.0.0.1:{ws_port}", state="running"),
    )

    def lookup(label: str):
        return workspace if label == LABEL else None

    proxy = PreviewProxy(
        resolver,
        PreviewProxyConfig(
            port=0,
            remote_path_hosts=(HOST,),
            remote_path_port=8444,
            remote_preview_origins=(PREVIEW,),
            remote_switchbay_origins=(UI,),
            workspace_lookup=lookup,
        ),
    )
    port = await proxy.start()
    session = ClientSession()
    try:
        yield {
            "session": session,
            "port": port,
            "seen": seen,
            "workspace": workspace,
            "default_port": default_port,
            "companion_port": companion_port,
        }
    finally:
        await session.close()
        await proxy.stop()
        await default_runner.cleanup()
        await companion_runner.cleanup()
        await ws_runner.cleanup()


def _url(stack, path: str) -> str:
    return f"http://127.0.0.1:{stack['port']}{path}"


async def test_remote_path_routes_default_and_companion(remote_preview):
    session: ClientSession = remote_preview["session"]
    default = await session.get(
        _url(remote_preview, f"/{LABEL}/index.html"),
        headers=_remote_headers(),
        allow_redirects=False,
    )
    assert default.status == 200
    assert await default.text() == "default:/index.html"
    assert remote_preview["seen"]["default_path"] == "/index.html"
    assert remote_preview["seen"]["default_proto"] == "https"
    assert remote_preview["seen"]["default_xfh"] == f"{HOST}:8444"
    assert remote_preview["seen"]["default_login"] is None
    assert "tailscale-user-login" not in remote_preview["seen"]["default_names"]
    assert str(remote_preview["seen"]["default_host"]).endswith(
        f":{remote_preview['default_port']}"
    )
    assert not str(remote_preview["seen"]["default_host"]).endswith(":8765")
    csp = default.headers["Content-Security-Policy"]
    assert UI in csp
    assert "http://127.0.0.1:8765" in csp

    companion = await session.get(
        _url(remote_preview, f"/{LABEL}/_sb/telemetry/assets/app.js"),
        headers=_remote_headers(),
        allow_redirects=False,
    )
    assert companion.status == 200
    assert await companion.text() == "companion:/assets/app.js"
    assert remote_preview["seen"]["companion_path"] == "/assets/app.js"
    assert remote_preview["seen"]["companion_login"] is None


async def test_remote_slash_redirects_keep_the_workspace_prefix(remote_preview):
    session: ClientSession = remote_preview["session"]
    root = await session.get(
        _url(remote_preview, f"/{LABEL}"),
        headers=_remote_headers(),
        allow_redirects=False,
    )
    assert root.status == 308
    assert root.headers["Location"] == f"/{LABEL}/"

    nested = await session.get(
        _url(remote_preview, f"/{LABEL}/_sb/telemetry"),
        headers=_remote_headers(),
        allow_redirects=False,
    )
    assert nested.status == 308
    assert nested.headers["Location"] == f"/{LABEL}/_sb/telemetry/"

    queried = await session.get(
        _url(remote_preview, f"/{LABEL}?x=1"),
        headers=_remote_headers(),
        allow_redirects=False,
    )
    assert queried.status == 308
    assert queried.headers["Location"] == f"/{LABEL}/?x=1"

    default_redirect = await session.get(
        _url(remote_preview, f"/{LABEL}/go"),
        headers=_remote_headers(trust=False),
        allow_redirects=False,
    )
    assert default_redirect.status == 302
    assert default_redirect.headers["Location"] == f"/{LABEL}/login"

    companion_redirect = await session.get(
        _url(remote_preview, f"/{LABEL}/_sb/telemetry/go"),
        headers=_remote_headers(trust=False),
        allow_redirects=False,
    )
    assert companion_redirect.status == 302
    assert companion_redirect.headers["Location"] == f"/{LABEL}/_sb/telemetry/login"


async def test_local_localhost_routing_stays_intact(remote_preview):
    session: ClientSession = remote_preview["session"]
    port = remote_preview["port"]
    local = await session.get(
        _url(remote_preview, "/"),
        headers={"Host": f"{LABEL}.localhost:{port}"},
        allow_redirects=False,
    )
    assert local.status == 200
    assert await local.text() == "default:/"
    companion = await session.get(
        _url(remote_preview, "/_sb/telemetry/"),
        headers={"Host": f"{LABEL}.localhost:{port}"},
        allow_redirects=False,
    )
    assert companion.status == 200
    assert await companion.text() == "companion:/"


async def test_spoofed_identity_headers_are_rejected_on_direct_requests(remote_preview):
    session: ClientSession = remote_preview["session"]
    port = remote_preview["port"]
    spoofed_local = await session.get(
        _url(remote_preview, "/"),
        headers={
            "Host": f"{LABEL}.localhost:{port}",
            "Tailscale-User-Login": "ada@example.com",
            "X-Test-Tailscale-Proxy": "yes",
        },
        allow_redirects=False,
    )
    assert spoofed_local.status == 403

    loopback_with_login = await session.get(
        _url(remote_preview, f"/{LABEL}/"),
        headers=_remote_headers(trust=False),
        allow_redirects=False,
    )
    assert loopback_with_login.status == 200
    assert await loopback_with_login.text() == "default:/"

    extra_header_is_ignored = await session.get(
        _url(remote_preview, f"/{LABEL}/"),
        headers={
            "Host": f"{HOST}:8444",
            "Tailscale-User-Login": "ada@example.com",
            "X-Tailscale-Trusted": "1",
        },
        allow_redirects=False,
    )
    assert extra_header_is_ignored.status == 200
    await extra_header_is_ignored.release()

    missing = await session.get(
        _url(remote_preview, f"/{LABEL}/"),
        headers=_remote_headers(login=None),
        allow_redirects=False,
    )
    assert missing.status == 403
    invalid = await session.get(
        _url(remote_preview, f"/{LABEL}/"),
        headers=_remote_headers(login="not a login"),
        allow_redirects=False,
    )
    assert invalid.status == 403
    wrong_port = await session.get(
        _url(remote_preview, f"/{LABEL}/"),
        headers=_remote_headers(host=f"{HOST}:8443"),
        allow_redirects=False,
    )
    assert wrong_port.status == 403


async def test_non_loopback_peer_is_rejected_even_with_a_login():
    class _Request:
        remote = "203.0.113.9"
        headers = {"Tailscale-User-Login": "ada@example.com"}

    assert peer_is_loopback(_Request()) is False

    class _Loopback:
        remote = "127.0.0.1"

    assert peer_is_loopback(_Loopback()) is True

    class _V6:
        remote = "::1"

    assert peer_is_loopback(_V6()) is True


async def test_remote_websocket_routes_default_and_companion(remote_preview):
    session: ClientSession = remote_preview["session"]
    async with session.ws_connect(
        _url(remote_preview, f"/{LABEL}/_sb/live/socket"),
        headers=_remote_headers(),
    ) as ws:
        await ws.send_str("vite")
        msg = await ws.receive(timeout=5)
        assert msg.type == WSMsgType.TEXT
        assert msg.data == "echo:vite"
    assert remote_preview["seen"]["ws_path"] == "/socket"
    assert remote_preview["seen"]["ws_login"] is None

    with pytest.raises(WSServerHandshakeError) as raised:
        await session.ws_connect(
            _url(remote_preview, f"/{LABEL}/_sb/live/socket"),
            headers={"Host": f"{HOST}:8444"},
        )
    assert raised.value.status == 403


async def test_remote_error_bridge_ingest(remote_preview):
    session: ClientSession = remote_preview["session"]
    workspace = remote_preview["workspace"]
    preview_errors.set_error_bridge_enabled(workspace, True)
    page = await session.get(
        _url(remote_preview, f"/{LABEL}/page"),
        headers=_remote_headers(),
        allow_redirects=False,
    )
    body = await page.text()
    assert page.status == 200
    assert f"/{LABEL}/_sb/_errors" in body
    ingest = await session.post(
        _url(remote_preview, f"/{LABEL}/_sb/_errors"),
        json={"kind": "js_error", "message": "remote boom", "server_id": "default"},
        headers=_remote_headers(),
    )
    assert ingest.status == 204
    listed = preview_errors.list_preview_errors(workspace)
    assert listed["count"] == 1
    assert listed["errors"][0]["message"] == "remote boom"

    local_port = remote_preview["port"]
    local = await session.post(
        _url(remote_preview, "/_sb/_errors"),
        json={"kind": "js_error", "message": "local boom", "server_id": "default"},
        headers={"Host": f"{LABEL}.localhost:{local_port}"},
    )
    assert local.status == 204
    listed_after = preview_errors.list_preview_errors(workspace)
    assert listed_after["count"] == 2


async def test_remote_preview_traversal_and_unknown_workspace_are_not_proxied(remote_preview):
    session: ClientSession = remote_preview["session"]
    escaped = await session.get(
        _url(remote_preview, f"/{LABEL}/../other/"),
        headers=_remote_headers(),
        allow_redirects=False,
    )
    assert escaped.status == 404
    unknown = await session.get(
        _url(remote_preview, "/other-abcd9999/"),
        headers=_remote_headers(),
        allow_redirects=False,
    )
    assert unknown.status == 404


def test_identity_decision_rejects_spoofed_headers_and_requires_a_login():
    headers = {"Tailscale-User-Login": "ada@example.com"}
    assert decide_identity(
        headers, remote_request=False, via_trusted_proxy=True,
    ).kind == "spoofed"
    assert decide_identity(
        headers, remote_request=True, via_trusted_proxy=False,
    ).kind == "untrusted"
    assert decide_identity(
        {}, remote_request=True, via_trusted_proxy=True,
    ).kind == "missing"
    trusted = decide_identity(
        headers, remote_request=True, via_trusted_proxy=True,
    )
    assert trusted.kind == "trusted"
    assert trusted.login == "ada@example.com"
    assert decide_identity({}, remote_request=False, via_trusted_proxy=False).kind == "none"
    assert valid_login("ada@github")
    assert not valid_login("ada")
    assert not valid_login("ada@example.com\n")
    name_only = {"Tailscale-User-Name": "Ada"}
    assert decide_identity(
        name_only, remote_request=False, via_trusted_proxy=False,
    ).kind == "spoofed"


def test_allowlist_rejects_a_login_that_is_not_listed():
    headers = {"Tailscale-User-Login": "ada@example.com"}
    denied = decide_identity(
        headers,
        remote_request=True,
        via_trusted_proxy=True,
        allowed_users=("grace@example.com",),
    )
    assert denied.kind == "denied"
    allowed = decide_identity(
        headers,
        remote_request=True,
        via_trusted_proxy=True,
        allowed_users=("ada@example.com",),
    )
    assert allowed.kind == "trusted"


def test_remote_location_rewrite_keeps_the_workspace_prefix():
    assert rewrite_remote_location("/login", f"/{LABEL}") == f"/{LABEL}/login"
    assert rewrite_remote_location("/login?next=/", f"/{LABEL}") == (
        f"/{LABEL}/login?next=/"
    )
    assert rewrite_remote_location(
        "/login", f"/{LABEL}/_sb/telemetry",
    ) == f"/{LABEL}/_sb/telemetry/login"
    assert rewrite_remote_location(f"/{LABEL}/login", f"/{LABEL}") == f"/{LABEL}/login"
    assert rewrite_remote_location("login", f"/{LABEL}") == "login"
    foreign = "https://accounts.google.com/o/oauth2/auth?x=1"
    assert rewrite_remote_location(
        foreign,
        f"/{LABEL}",
        upstream_base="http://127.0.0.1:5173",
        preview_origin=PREVIEW,
    ) == foreign
    protocol_relative = "//cdn.example.com/a.js"
    assert rewrite_remote_location(
        protocol_relative,
        f"/{LABEL}",
        upstream_base="http://127.0.0.1:5173",
        preview_origin=PREVIEW,
    ) == protocol_relative
    assert rewrite_remote_location(
        "http://127.0.0.1:5173/login",
        f"/{LABEL}",
        upstream_base="http://127.0.0.1:5173",
        preview_origin=PREVIEW,
    ) == f"/{LABEL}/login"
    assert rewrite_remote_location(
        f"{PREVIEW}/login",
        f"/{LABEL}",
        upstream_base="http://127.0.0.1:5173",
        preview_origin=PREVIEW,
    ) == f"/{LABEL}/login"


def test_runtime_surfaces_remote_preview_urls(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    workspace = tmp_path / "demo"
    workspace.mkdir()
    preview_manifest.declare_preview_server(workspace, {
        "id": "web",
        "title": "Web",
        "command": ["python", "serve.py"],
        "cwd": ".",
        "default": True,
    })
    preview_manifest.declare_preview_server(workspace, {
        "id": "docs",
        "title": "Docs",
        "command": ["python", "docs.py"],
        "cwd": ".",
    })
    config = TailscaleServeConfig(
        magic_dns_host=HOST,
        active=True,
        trusted_proxy=_trust,
    )
    runtime = PreviewRuntime(tailscale=config)
    runtime.remember_workspace(workspace)
    label = preview_label_for_workspace(workspace)
    loaded = preview_manifest.load_preview_manifest(workspace)
    web = next(row for row in loaded.servers if row["id"] == "web")
    docs = next(row for row in loaded.servers if row["id"] == "docs")
    web_snap = runtime.snapshot_server(workspace, web)
    docs_snap = runtime.snapshot_server(workspace, docs)
    assert web_snap["url"].startswith("http://")
    assert ".localhost:" in web_snap["url"]
    assert web_snap["remote_url"] == f"https://{HOST}:8444/{label}/"
    assert docs_snap["remote_url"] == f"https://{HOST}:8444/{label}/_sb/docs/"
    assert runtime.remote_catalog() == {
        "remote_ui_origin": UI,
        "remote_preview_origin": PREVIEW,
    }
    plain = PreviewRuntime()
    assert plain.remote_public_url(workspace, web) is None
    assert plain.snapshot_server(workspace, web)["remote_url"] is None


async def test_daemon_refuses_remote_preview_origin(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    config = TailscaleServeConfig(magic_dns_host=HOST, active=True, trusted_proxy=_trust)
    app = daemon.build_app(workspace, tailscale=config)
    app.on_startup.clear()
    async with TestClient(TestServer(app)) as client:
        blocked = await client.get(
            "/api/health",
            headers={"Origin": PREVIEW, "Host": "127.0.0.1"},
        )
        assert blocked.status == 403
        allowed = await client.get(
            "/api/health",
            headers={"Origin": "http://127.0.0.1:8765", "Host": "127.0.0.1"},
        )
        assert allowed.status == 200


def test_daemon_shutdown_turns_serve_ports_off(tmp_path, monkeypatch):
    from switchbay import daemon

    workspace = tmp_path / "ws"
    workspace.mkdir()
    config = TailscaleServeConfig(magic_dns_host=HOST, active=True)
    seen: list[object] = []

    monkeypatch.setattr(daemon.workspaces, "is_within_home", lambda _path: True)
    monkeypatch.setattr(daemon.workspaces, "set_active_only", lambda _path: None)
    monkeypatch.setattr(daemon.demo_workspace, "should_prefer", lambda _path: False)
    monkeypatch.setattr(daemon.workspaces, "load", lambda: {})
    monkeypatch.setattr(
        "switchbay.tailscale_serve.activate_tailscale_serve",
        lambda **_kwargs: config,
    )
    monkeypatch.setattr(daemon, "build_app", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(daemon.service, "write_daemon_pid", lambda: None)
    monkeypatch.setattr(daemon.service, "clear_daemon_pid", lambda: None)
    monkeypatch.setattr(daemon.web, "run_app", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        "switchbay.tailscale_serve.deactivate_tailscale_serve",
        lambda cfg: seen.append(cfg),
    )
    monkeypatch.setattr("switchbay.daemonlog.configure", lambda: tmp_path / "daemon.log")
    monkeypatch.setattr("switchbay.http.install_gates", lambda: None)
    monkeypatch.setattr("switchbay.runtime.apply_to_environ", lambda: None)

    assert daemon.run(workspace, host="127.0.0.1", port=8765) == 0
    assert seen == [config]


async def test_origin_guard_trusts_only_the_tailnet_ui_proxy(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    config = TailscaleServeConfig(
        magic_dns_host=HOST,
        active=True,
        allowed_users=("ada@example.com",),
    )
    app = daemon.build_app(workspace, tailscale=config)
    app.on_startup.clear()
    async with TestClient(TestServer(app)) as client:
        allowed = await client.get(
            "/api/health",
            headers={
                "Host": f"{HOST}:8443",
                "Origin": UI,
                "Tailscale-User-Login": "ada@example.com",
            },
        )
        assert allowed.status == 200
        spoofed = await client.get(
            "/api/health",
            headers={
                "Host": "127.0.0.1",
                "Origin": "http://127.0.0.1:8765",
                "Tailscale-User-Login": "ada@example.com",
            },
        )
        assert spoofed.status == 403
        preview_origin = await client.get(
            "/api/health",
            headers={
                "Host": f"{HOST}:8443",
                "Origin": PREVIEW,
                "Tailscale-User-Login": "ada@example.com",
            },
        )
        assert preview_origin.status == 403
        missing = await client.get(
            "/api/health",
            headers={"Host": f"{HOST}:8443", "Origin": UI},
        )
        assert missing.status == 403
        other_user = await client.get(
            "/api/health",
            headers={
                "Host": f"{HOST}:8443",
                "Origin": UI,
                "Tailscale-User-Login": "grace@example.com",
            },
        )
        assert other_user.status == 403
