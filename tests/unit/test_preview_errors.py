"""Live Preview error bridge: opt-in, store, inject, ingest, listing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from aiohttp import ClientSession, web

from switchbay import preview_errors, statedir
from switchbay.preview_proxy import (
    DictPreviewResolver,
    PreviewProxy,
    PreviewProxyConfig,
    PreviewTarget,
    preview_label_for_workspace,
)


def _assert_mandatory_headers(resp) -> None:
    csp = resp.headers.get("Content-Security-Policy") or ""
    assert "frame-ancestors" in csp
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("Referrer-Policy") == "no-referrer"
    assert "Permissions-Policy" in resp.headers


def _workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "preview-app"
    ws.mkdir()
    (ws / "index.html").write_text("<html><head></head><body>app</body></html>", encoding="utf-8")
    return ws


def test_error_bridge_is_off_by_default(tmp_path: Path):
    ws = _workspace(tmp_path)
    assert preview_errors.is_error_bridge_enabled(ws) is False
    assert not preview_errors.error_bridge_config_path(ws).exists()


def test_error_bridge_toggle_round_trip(tmp_path: Path):
    ws = _workspace(tmp_path)
    preview_errors.set_error_bridge_enabled(ws, True)
    assert preview_errors.is_error_bridge_enabled(ws) is True
    path = preview_errors.error_bridge_config_path(ws)
    assert path == statedir.workspace_state_dir(ws) / "config" / "preview_errors.json"
    preview_errors.set_error_bridge_enabled(ws, False)
    assert preview_errors.is_error_bridge_enabled(ws) is False


def test_html_injection_does_not_touch_workspace_files(tmp_path: Path):
    ws = _workspace(tmp_path)
    original = (ws / "index.html").read_text(encoding="utf-8")
    transform = preview_errors.build_error_bridge_transform(server_id="default")
    injected = transform(original)
    assert preview_errors.BRIDGE_MARKER in injected
    assert "window.onerror" in injected
    assert "unhandledrejection" in injected
    assert "webglcontextlost" in injected
    assert "compileShader" in injected
    assert "resource_404" in injected
    assert "/_sb/_errors" in injected
    assert (ws / "index.html").read_text(encoding="utf-8") == original
    assert list(ws.iterdir()) == [ws / "index.html"]


def test_inject_is_idempotent():
    html = "<html><head><title>x</title></head><body></body></html>"
    once = preview_errors.inject_error_bridge(html, server_id="telemetry")
    twice = preview_errors.inject_error_bridge(once, server_id="telemetry")
    assert once == twice
    assert '"telemetry"' in once


def test_inject_matches_real_head_tag_not_header_or_comment():
    marker = preview_errors.BRIDGE_MARKER
    header_only = "<html><body><header>nav</header></body></html>"
    injected_header = preview_errors.inject_error_bridge(header_only)
    assert marker in injected_header
    assert injected_header.index(marker) < injected_header.index("<body>")
    assert "<header>nav</header>" in injected_header

    commented = "<!-- <head> --><html><head lang='en'><title>x</title></head></html>"
    injected_comment = preview_errors.inject_error_bridge(commented)
    comment_end = injected_comment.index("-->")
    assert marker not in injected_comment[:comment_end]
    assert injected_comment.index("<head lang='en'>") < injected_comment.index(marker)

    upper = "<HTML><HEAD><TITLE>x</TITLE></HEAD></HTML>"
    injected_upper = preview_errors.inject_error_bridge(upper)
    assert injected_upper.index("<HEAD>") < injected_upper.index(marker)

    no_head = "<html><body>plain</body></html>"
    injected_plain = preview_errors.inject_error_bridge(no_head)
    assert injected_plain.index("<html>") < injected_plain.index(marker)

    bare = "<body>no html tag</body>"
    injected_bare = preview_errors.inject_error_bridge(bare)
    assert injected_bare.startswith("<script ")
    assert marker in injected_bare


def test_ingest_size_cap_and_field_validation(tmp_path: Path):
    ws = _workspace(tmp_path)
    preview_errors.set_error_bridge_enabled(ws, True)
    preview_errors.record_preview_error(
        ws,
        {
            "kind": "js_error",
            "message": "boom",
            "source": "app.js",
            "line": 4,
            "column": 2,
            "stack": "Error: boom",
            "url": "http://example/",
            "server_id": "default",
        },
    )
    listed = preview_errors.list_preview_errors(ws)
    assert listed["count"] == 1
    row = listed["errors"][0]
    assert row["kind"] == "js_error"
    assert row["message"] == "boom"
    assert row["line"] == 4
    assert row["id"]
    assert row["timestamp"]


def test_ring_buffer_keeps_newest_fifty(tmp_path: Path):
    ws = _workspace(tmp_path)
    for i in range(55):
        preview_errors.record_preview_error(
            ws, {"kind": "js_error", "message": f"err-{i}"}
        )
    stored = json.loads(preview_errors.errors_store_path(ws).read_text(encoding="utf-8"))
    messages = [row["message"] for row in stored["errors"]]
    assert len(messages) == 50
    assert messages[0] == "err-5"
    assert messages[-1] == "err-54"
    listed = preview_errors.list_preview_errors(ws, limit=3)
    assert [row["message"] for row in listed["errors"]] == ["err-54", "err-53", "err-52"]


def test_list_preview_errors_is_read_only_and_filters_kind(tmp_path: Path):
    ws = _workspace(tmp_path)
    preview_errors.record_preview_error(ws, {"kind": "js_error", "message": "a"})
    preview_errors.record_preview_error(
        ws, {"kind": "resource_404", "message": "missing"}
    )
    before = preview_errors.errors_store_path(ws).read_text(encoding="utf-8")
    listed = preview_errors.list_preview_errors(ws, kind="resource_404")
    after = preview_errors.errors_store_path(ws).read_text(encoding="utf-8")
    assert before == after
    assert listed["count"] == 1
    assert listed["errors"][0]["kind"] == "resource_404"
    unknown = preview_errors.list_preview_errors(ws, kind="nope")
    assert unknown["errors"] == []
    assert preview_errors.errors_store_path(ws).read_text(encoding="utf-8") == before


def test_format_preview_error_message_is_concise():
    text = preview_errors.format_preview_error_message({
        "kind": "js_error",
        "message": "Cannot read property x",
        "source": "app.js",
        "line": 12,
        "column": 3,
        "url": "http://demo.localhost:8769/",
        "server_id": "default",
        "stack": "Error: Cannot read property x\n    at foo (app.js:12:3)",
    })
    assert text.startswith("Live Preview js_error: Cannot read property x")
    assert "at app.js:12:3" in text
    assert "server: default" in text
    assert "stack:" in text


@pytest.mark.asyncio
async def test_ingest_handler_rejects_oversize_and_disabled(tmp_path: Path):
    ws = _workspace(tmp_path)
    app = web.Application()

    async def ingest(request: web.Request) -> web.StreamResponse:
        return await preview_errors.handle_preview_error_ingest(request, ws)

    app.router.add_post("/_sb/_errors", ingest)
    from aiohttp.test_utils import TestClient, TestServer

    async with TestClient(TestServer(app)) as client:
        disabled = await client.post(
            "/_sb/_errors",
            json={"kind": "js_error", "message": "nope"},
        )
        assert disabled.status == 403
        _assert_mandatory_headers(disabled)

        preview_errors.set_error_bridge_enabled(ws, True)
        huge = {"kind": "js_error", "message": "x" * (preview_errors.MAX_INGEST_BYTES)}
        over = await client.post("/_sb/_errors", json=huge)
        assert over.status == 413
        _assert_mandatory_headers(over)

        bad = await client.post("/_sb/_errors", json={"kind": "js_error"})
        assert bad.status == 400

        ok = await client.post(
            "/_sb/_errors",
            json={"kind": "unhandled_rejection", "message": "rejected"},
        )
        assert ok.status == 204
        _assert_mandatory_headers(ok)
        listed = preview_errors.list_preview_errors(ws)
        assert listed["errors"][0]["kind"] == "unhandled_rejection"


async def _chunked_bytes(payload: bytes, size: int = 1024):
    for index in range(0, len(payload), size):
        yield payload[index : index + size]


@pytest.mark.asyncio
async def test_ingest_reads_chunked_bodies_to_eof(tmp_path: Path):
    ws = _workspace(tmp_path)
    preview_errors.set_error_bridge_enabled(ws, True)
    app = web.Application()

    async def ingest(request: web.Request) -> web.StreamResponse:
        return await preview_errors.handle_preview_error_ingest(request, ws)

    app.router.add_post("/_sb/_errors", ingest)
    from aiohttp.test_utils import TestClient, TestServer

    ok_payload = json.dumps({
        "kind": "js_error",
        "message": "m" * (12 * 1024),
        "stack": "s" * 200,
    }).encode("utf-8")
    assert len(ok_payload) >= 12 * 1024
    assert len(ok_payload) < preview_errors.MAX_INGEST_BYTES

    over_payload = json.dumps({
        "kind": "js_error",
        "message": "x" * (30 * 1024),
    }).encode("utf-8")
    assert len(over_payload) > 30 * 1024

    async with TestClient(TestServer(app)) as client:
        ok = await client.post(
            "/_sb/_errors",
            data=_chunked_bytes(ok_payload),
            headers={"Content-Type": "application/json"},
        )
        assert ok.status == 204
        _assert_mandatory_headers(ok)
        listed = preview_errors.list_preview_errors(ws)
        assert listed["count"] == 1

        over = await client.post(
            "/_sb/_errors",
            data=_chunked_bytes(over_payload),
            headers={"Content-Type": "application/json"},
        )
        assert over.status == 413
        _assert_mandatory_headers(over)
        listed_after = preview_errors.list_preview_errors(ws)
        assert listed_after["count"] == 1


async def _start_html_upstream(html: str) -> tuple[web.AppRunner, int]:
    app = web.Application()

    async def page(_request: web.Request) -> web.Response:
        return web.Response(text=html, content_type="text/html")

    app.router.add_get("/", page)
    app.router.add_get("/{path:.*}", page)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = int(runner.addresses[0][1])
    return runner, port


@pytest.mark.asyncio
async def test_preview_proxy_injects_script_and_ingests_errors(tmp_path: Path):
    ws = _workspace(tmp_path)
    label = preview_label_for_workspace(ws)
    html = (ws / "index.html").read_text(encoding="utf-8")
    runner, up_port = await _start_html_upstream(html)
    resolver = DictPreviewResolver()
    resolver.set_server(
        label,
        "default",
        PreviewTarget(upstream_url=f"http://127.0.0.1:{up_port}", state="running"),
    )
    proxy = PreviewProxy(
        resolver,
        PreviewProxyConfig(
            port=0,
            workspace_lookup=lambda lab: ws if lab == label else None,
        ),
    )
    port = await proxy.start()
    host = f"{label}.localhost:{port}"
    try:
        async with ClientSession() as session:
            off = await session.get(
                f"http://127.0.0.1:{port}/",
                headers={"Host": host},
            )
            off_body = await off.text()
            assert off.status == 200
            assert preview_errors.BRIDGE_MARKER not in off_body
            await off.release()

            preview_errors.set_error_bridge_enabled(ws, True)
            on = await session.get(
                f"http://127.0.0.1:{port}/",
                headers={"Host": host},
            )
            on_body = await on.text()
            assert on.status == 200
            assert preview_errors.BRIDGE_MARKER in on_body
            assert "window.onerror" in on_body
            _assert_mandatory_headers(on)
            await on.release()
            assert (ws / "index.html").read_text(encoding="utf-8") == html

            ingest = await session.post(
                f"http://127.0.0.1:{port}/_sb/_errors",
                json={
                    "kind": "webgl_error",
                    "message": "shader compile failed",
                    "server_id": "default",
                },
                headers={"Host": host},
            )
            assert ingest.status == 204
            _assert_mandatory_headers(ingest)
            await ingest.release()
            listed = preview_errors.list_preview_errors(ws, kind="webgl_error")
            assert listed["count"] == 1
            assert listed["errors"][0]["message"] == "shader compile failed"
    finally:
        await proxy.stop()
        await runner.cleanup()
