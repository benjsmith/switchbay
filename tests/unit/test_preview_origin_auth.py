"""Preview-origin tokens: mint, bind, expire, exchange, and cookie isolation."""

from __future__ import annotations

from pathlib import Path

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer

from switchbay import daemon, preview_origin_auth
from switchbay.preview_labels import preview_label_for_workspace
from switchbay.preview_proxy import (
    DictPreviewResolver,
    PreviewProxy,
    PreviewProxyConfig,
    PreviewTarget,
)


def _workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


async def _start_proxy(
    ws: Path,
    *,
    remote_host: str | None = None,
) -> tuple[PreviewProxy, str, int]:
    label = preview_label_for_workspace(ws)
    resolver = DictPreviewResolver()
    resolver.add_workspace(label)
    resolver.set_server(
        label,
        "default",
        PreviewTarget(upstream_url=None, state="stopped"),
    )

    def lookup(found: str) -> Path | None:
        return ws if found == label else None

    config = PreviewProxyConfig(port=0, workspace_lookup=lookup)
    host = f"{label}.localhost"
    if remote_host is not None:
        config = PreviewProxyConfig(
            port=0,
            remote_preview_hosts=(remote_host,),
            remote_preview_origins=(f"https://{remote_host}",),
            workspace_lookup=lookup,
        )
        host = remote_host
    proxy = PreviewProxy(resolver, config)
    port = await proxy.start()
    return proxy, host, port


def _set_cookie(resp) -> str:
    values = resp.headers.getall("Set-Cookie", [])
    return "\n".join(values)


@pytest.mark.asyncio
async def test_daemon_mints_token_and_preview_exchanges_it(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    ws = _workspace(tmp_path)
    app = daemon.build_app(ws)
    app.on_startup.clear()
    app.on_cleanup.clear()
    proxy, host, port = await _start_proxy(ws)
    try:
        async with TestClient(TestServer(app)) as client:
            minted = await client.post("/api/preview/origin-token", json={
                "workspace": str(ws),
                "origin": f"http://{host}:{port}",
                "path": "/app",
            })
            assert minted.status == 200, await minted.text()
            body = await minted.json()
            assert body["ok"] is True
            assert body["actor"] == "local"
            assert body["origin"] == f"http://{host}:{port}"
            token = body["token"]

        async with ClientSession() as session:
            exchanged = await session.get(
                f"http://127.0.0.1:{port}/_sb/_auth",
                params={"token": token},
                headers={"Host": f"{host}:{port}"},
                allow_redirects=False,
            )
            assert exchanged.status == 303
            assert exchanged.headers["Location"] == "/app"
            assert "token" not in exchanged.headers["Location"]
            cookie = _set_cookie(exchanged)
            assert "sb_preview_session=" in cookie
            assert "HttpOnly" in cookie
            assert "SameSite=Lax" in cookie
            assert "Domain=" not in cookie
            assert token not in cookie

            replay = await session.get(
                f"http://127.0.0.1:{port}/_sb/_auth",
                params={"token": token},
                headers={"Host": f"{host}:{port}"},
                allow_redirects=False,
            )
            assert replay.status == 403
            assert "sb_preview_session=" not in _set_cookie(replay)

            fresh = preview_origin_auth.mint(
                workspace=ws,
                origin=f"http://{host}:{port}",
                actor="local",
            )
            head = await session.head(
                f"http://127.0.0.1:{port}/_sb/_auth",
                params={"token": fresh.token},
                headers={"Host": f"{host}:{port}"},
                allow_redirects=False,
            )
            assert head.status == 405
            still_good = await session.get(
                f"http://127.0.0.1:{port}/_sb/_auth",
                params={"token": fresh.token},
                headers={"Host": f"{host}:{port}"},
                allow_redirects=False,
            )
            assert still_good.status == 303
    finally:
        await proxy.stop()


@pytest.mark.asyncio
async def test_token_rejects_origin_mismatch_and_expiry(
    tmp_path: Path, monkeypatch,
) -> None:
    ws = _workspace(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    proxy, host, port = await _start_proxy(ws)
    other_label = preview_label_for_workspace(other)
    try:
        minted = preview_origin_auth.mint(
            workspace=ws,
            origin=f"http://{host}:{port}",
            actor="local",
            path="/",
        )
        async with ClientSession() as session:
            mismatch = await session.get(
                f"http://127.0.0.1:{port}/_sb/_auth",
                params={"token": minted.token},
                headers={"Host": f"{other_label}.localhost:{port}"},
                allow_redirects=False,
            )
            assert mismatch.status == 403
            assert "sb_preview_session=" not in _set_cookie(mismatch)

            expired = preview_origin_auth.mint(
                workspace=ws,
                origin=f"http://{host}:{port}",
                actor="local",
            )
            monkeypatch.setattr(
                preview_origin_auth, "_now", lambda: float(expired.exp + 5),
            )
            late = await session.get(
                f"http://127.0.0.1:{port}/_sb/_auth",
                params={"token": expired.token},
                headers={"Host": f"{host}:{port}"},
                allow_redirects=False,
            )
            assert late.status == 403
            assert "sb_preview_session=" not in _set_cookie(late)
    finally:
        await proxy.stop()


@pytest.mark.asyncio
async def test_daemon_rejects_preview_cookie_and_preview_rejects_daemon_cookie(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    ws = _workspace(tmp_path)
    label = preview_label_for_workspace(ws)
    remote_host = f"{label}.preview.example"
    app = daemon.build_app(ws)
    app.on_startup.clear()
    app.on_cleanup.clear()
    proxy, host, port = await _start_proxy(ws, remote_host=remote_host)
    try:
        async with TestClient(TestServer(app)) as client:
            blocked = await client.post(
                "/api/preview/origin-token",
                json={
                    "workspace": str(ws),
                    "origin": f"https://{host}:{port}",
                    "path": "/",
                },
                headers={"Cookie": "sb_preview_session=preview-secret"},
            )
            assert blocked.status == 403
            health = await client.get(
                "/api/health",
                headers={"Cookie": "sb_preview_session=preview-secret"},
            )
            assert health.status == 403
            minted = await client.post("/api/preview/origin-token", json={
                "workspace": str(ws),
                "origin": f"https://{host}:{port}",
                "path": "/",
            })
            assert minted.status == 200, await minted.text()
            token = (await minted.json())["token"]

        async with ClientSession() as session:
            daemon_cookie_auth = await session.get(
                f"http://127.0.0.1:{port}/_sb/_auth",
                params={"token": token},
                headers={
                    "Host": f"{host}:{port}",
                    "Cookie": "switchbay_session=daemon-secret",
                },
                allow_redirects=False,
            )
            assert daemon_cookie_auth.status == 403
            assert "sb_preview_session=" not in _set_cookie(daemon_cookie_auth)

            remote_daemon_cookie = await session.get(
                f"http://127.0.0.1:{port}/",
                headers={
                    "Host": f"{host}:{port}",
                    "Cookie": "switchbay_session=daemon-secret",
                },
                allow_redirects=False,
            )
            assert remote_daemon_cookie.status == 403

            exchanged = await session.get(
                f"http://127.0.0.1:{port}/_sb/_auth",
                params={"token": token},
                headers={"Host": f"{host}:{port}"},
                allow_redirects=False,
            )
            assert exchanged.status == 303
            cookie = exchanged.headers["Set-Cookie"]
            assert "HttpOnly" in cookie
            assert "SameSite=Lax" in cookie
            assert "Secure" in cookie
            session_value = cookie.split(";", 1)[0]

            allowed = await session.get(
                f"http://127.0.0.1:{port}/",
                headers={
                    "Host": f"{host}:{port}",
                    "Cookie": session_value,
                },
                allow_redirects=False,
            )
            assert allowed.status == 503
    finally:
        await proxy.stop()


def test_signing_key_keeps_newline_bytes(monkeypatch) -> None:
    from switchbay import statedir

    key = b"\n" + b"k" * 31
    monkeypatch.setattr(preview_origin_auth.secrets, "token_bytes", lambda _n: key)
    path = statedir.state_root() / "preview" / "origin-auth.key"
    assert not path.exists()
    assert preview_origin_auth._signing_key() == key
    assert path.read_bytes() == key
    assert preview_origin_auth._signing_key() == key


@pytest.mark.asyncio
async def test_invalid_signing_key_returns_403(tmp_path: Path) -> None:
    from switchbay import statedir

    ws = _workspace(tmp_path)
    proxy, host, port = await _start_proxy(ws)
    try:
        minted = preview_origin_auth.mint(
            workspace=ws,
            origin=f"http://{host}:{port}",
            actor="local",
        )
        key = statedir.state_root() / "preview" / "origin-auth.key"
        key.write_bytes(b"short")
        async with ClientSession() as session:
            resp = await session.get(
                f"http://127.0.0.1:{port}/_sb/_auth",
                params={"token": minted.token},
                headers={"Host": f"{host}:{port}"},
                allow_redirects=False,
            )
            assert resp.status == 403
            assert "sb_preview_session=" not in _set_cookie(resp)
    finally:
        await proxy.stop()


def test_used_origin_tokens_are_compacted(tmp_path: Path) -> None:
    from switchbay import statedir

    path = statedir.state_root() / "preview" / "used-origin-tokens.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '{"jti":"expired","exp":1}\n{"jti":"live","exp":9999999999}\n',
        encoding="utf-8",
    )
    assert preview_origin_auth._consume("fresh", 9999999999) is True
    text = path.read_text(encoding="utf-8")
    assert "expired" not in text
    assert "live" in text
    assert "fresh" in text
    assert preview_origin_auth._consume("live", 9999999999) is False


@pytest.mark.asyncio
async def test_preview_session_cookie_is_not_forwarded_upstream(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    seen: dict[str, str | None] = {}

    async def upstream(request: web.Request) -> web.Response:
        seen["cookie"] = request.headers.get("Cookie")
        return web.Response(text="ok")

    upstream_app = web.Application()
    upstream_app.router.add_get("/{path:.*}", upstream)
    server = TestServer(upstream_app)
    await server.start_server()
    label = preview_label_for_workspace(ws)
    resolver = DictPreviewResolver()
    resolver.set_server(
        label,
        "default",
        PreviewTarget(
            upstream_url=f"http://127.0.0.1:{server.port}",
            state="running",
        ),
    )
    proxy = PreviewProxy(resolver, PreviewProxyConfig(port=0))
    port = await proxy.start()
    try:
        async with ClientSession() as session:
            resp = await session.get(
                f"http://127.0.0.1:{port}/",
                headers={
                    "Host": f"{label}.localhost:{port}",
                    "Cookie": (
                        "sb_preview_session=preview-secret; "
                        "switchbay_session=daemon-secret; app=ok"
                    ),
                },
            )
            assert resp.status == 200
            assert await resp.text() == "ok"
        assert seen["cookie"] == "app=ok"
    finally:
        await proxy.stop()
        await server.close()
