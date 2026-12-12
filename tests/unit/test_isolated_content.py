"""Agent-written HTML must never run with the daemon's origin.

A page the model wrote (report, slideshow, library report package, an
exported SVG or HTML file) is opened inside a sandboxed iframe in the UI.
Browsing straight to its URL has to give the same isolation: the daemon
sends a `Content-Security-Policy: sandbox` header without
`allow-same-origin`, so script in the page gets an opaque origin and
cannot call `/api/*`. These tests fetch each route that can return such
content, the way a browser navigating to the URL would.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from switchbay import daemon, reports

HOSTILE_HTML = "<!doctype html><script>fetch('/api/file?path=x')</script><p>hi</p>"
HOSTILE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg">'
    "<script>fetch('/api/tree')</script></svg>"
)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    (ws / "wiki" / "figures" / "_assets").mkdir(parents=True)
    (ws / "figures").mkdir()
    (ws / "slideshows" / "demo").mkdir(parents=True)
    (ws / "slideshows" / "demo" / "index.html").write_text(HOSTILE_HTML)
    (ws / "slideshows" / "demo" / "notes.html").write_text(HOSTILE_HTML)
    (ws / "slideshows" / "demo" / "logo.svg").write_text(HOSTILE_SVG)
    (ws / "slideshows" / "demo" / "app.js").write_text("console.log(1)")
    (ws / "reports" / "pkg").mkdir(parents=True)
    (ws / "reports" / "pkg" / "index.html").write_text(HOSTILE_HTML)
    (ws / "reports" / "pkg" / "chart.svg").write_text(HOSTILE_SVG)
    (ws / "notes.html").write_text(HOSTILE_HTML)
    (ws / "drawing.svg").write_text(HOSTILE_SVG)
    (ws / "figures" / "drawing.svg").write_text(HOSTILE_SVG)
    (ws / "wiki" / "figures" / "_assets" / "drawing.svg").write_text(HOSTILE_SVG)
    return ws


def _app(workspace: Path):
    """The real route table and middleware, without the startup hooks
    (CE install, supervisors, schedulers) a request test has no use for."""
    app = daemon.build_app(workspace)
    app.on_startup.clear()
    return app


@pytest.fixture
async def client(workspace: Path):
    app = _app(workspace)
    async with TestServer(app) as server:
        async with TestClient(server) as c:
            yield c


def _sandboxed(resp) -> bool:
    policy = resp.headers.get("Content-Security-Policy", "")
    directives = [d.strip().split() for d in policy.split(";") if d.strip()]
    sandbox = next((d for d in directives if d[0] == "sandbox"), None)
    return sandbox is not None and "allow-same-origin" not in sandbox


def _routes(workspace: Path) -> list[str]:
    meta = reports.save(
        workspace, title="t", summary="s", html=HOSTILE_HTML,
    )
    return [
        "/api/slideshows/demo",
        "/api/slideshows/demo/index.html",
        "/api/slideshows/demo/notes.html",
        "/api/slideshows/demo/logo.svg",
        "/api/report/" + meta["id"],
        "/api/report-packages/pkg",
        "/api/report-packages/pkg/index.html",
        "/api/report-packages/pkg/chart.svg",
        "/api/fs/raw?path=notes.html",
        "/api/fs/raw?path=drawing.svg",
        "/figures/drawing.svg",
    ]


async def test_direct_navigation_gets_an_opaque_origin(client, workspace):
    for route in _routes(workspace):
        resp = await client.get(route)
        assert resp.status == 200, route
        assert _sandboxed(resp), (
            f"{route} is served without a sandbox CSP: "
            f"{resp.headers.get('Content-Security-Policy')!r}"
        )
        assert resp.headers.get("X-Content-Type-Options") == "nosniff", route


async def test_direct_navigation_cannot_be_framed_by_another_site(client, workspace):
    for route in _routes(workspace):
        resp = await client.get(route)
        policy = resp.headers.get("Content-Security-Policy", "")
        assert re.search(r"frame-ancestors 'self'", policy), route


async def test_slideshow_keeps_scripts_and_local_media_working(client):
    """The deck iframe and the PDF renderer load the same URL, so the
    policy must still let the deck run its own script and show its own
    media."""
    resp = await client.get("/api/slideshows/demo/index.html")
    policy = resp.headers["Content-Security-Policy"]
    assert "allow-scripts" in policy
    assert re.search(r"script-src[^;]*'unsafe-inline'", policy)
    assert re.search(r"img-src[^;]*'self'", policy)
    assert re.search(r"media-src[^;]*'self'", policy)
    assert re.search(r"connect-src 'none'", policy)


async def test_plain_files_still_served_with_their_type(client):
    resp = await client.get("/api/slideshows/demo/app.js")
    assert resp.status == 200
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert "javascript" in resp.headers["Content-Type"]


async def test_the_app_shell_is_not_sandboxed(workspace, tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>")
    monkeypatch.setenv("SWITCHBAY_FRONTEND_DIST", str(dist))
    app = _app(workspace)
    async with TestServer(app) as server:
        async with TestClient(server) as c:
            resp = await c.get("/")
            assert resp.status == 200
            assert "sandbox" not in resp.headers.get("Content-Security-Policy", "")


async def test_a_sandboxed_page_cannot_call_the_api(client):
    """A script in a sandboxed page sends `Origin: null`."""
    for method, path in (("get", "/api/tree"), ("post", "/api/quit")):
        resp = await getattr(client, method)(path, headers={"Origin": "null"})
        assert resp.status == 403, path


async def test_cross_site_requests_are_refused(client):
    """A page on another site can send a request with no Origin header
    (a no-cors GET or a navigation) but the browser labels it."""
    resp = await client.get("/api/tree", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"})
    assert resp.status == 403
    resp = await client.post("/api/quit", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"})
    assert resp.status == 403
    resp = await client.get("/api/health", headers={"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"})
    assert resp.status == 200
    resp = await client.get("/api/health", headers={"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate"})
    assert resp.status == 200
    # A link on another site may open the app shell, and the OAuth
    # redirect lands on its callback. It may not open an API route.
    resp = await client.get("/api/health", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"})
    assert resp.status == 403
    resp = await client.get("/api/streams/oauth/callback", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"})
    assert resp.status == 200
    resp = await client.get("/", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"})
    assert resp.status != 403


async def test_a_folder_symlinked_outside_is_not_served(client, workspace, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "index.html").write_text("secret")
    (workspace / "slideshows" / "leak").symlink_to(outside, target_is_directory=True)
    (workspace / "reports" / "leak").symlink_to(outside, target_is_directory=True)
    for route in ("/api/slideshows/leak/index.html", "/api/report-packages/leak/index.html"):
        resp = await client.get(route)
        assert resp.status == 404, route
        assert "secret" not in await resp.text()


async def test_the_oauth_callback_page_does_not_echo_markup(client):
    """The provider's error text arrives in the query string; a link to
    this page must not be able to put script into it."""
    payload = "<script>fetch('/api/tree')<\/script>"
    resp = await client.get("/api/streams/oauth/callback", params={"error": payload})
    body = await resp.text()
    assert "<script>" not in body
    assert "&lt;script&gt;" in body
    assert _sandboxed(resp)


async def test_the_websocket_refuses_a_sandboxed_page_and_another_site(client):
    for headers in (
        {"Origin": "null"},
        {"Origin": "https://evil.example"},
        {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "websocket"},
    ):
        resp = await client.get("/ws", headers=headers)
        assert resp.status == 403, headers


async def test_a_rebound_hostname_cannot_read_a_page(client):
    resp = await client.get("/api/slideshows/demo/index.html", headers={"Host": "evil.example"})
    assert resp.status == 403
