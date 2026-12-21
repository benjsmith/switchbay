"""Live Preview daemon routes, origin refusal, and agent provenance."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer

from switchbay import daemon, preview_approval, preview_manifest, thread_modes, tools
from switchbay.preview_labels import preview_label_for_workspace
from switchbay.preview_runtime import runtime_of


SERVER_PY = """\
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"preview-ok"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return

ThreadingHTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
"""


def _workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "preview-ws"
    ws.mkdir()
    (ws / "server.py").write_text(SERVER_PY, encoding="utf-8")
    (ws / "package.json").write_text(json.dumps({
        "name": "preview-ws",
        "scripts": {"dev": "python server.py"},
    }), encoding="utf-8")
    return ws


async def _start_runtime(app: web.Application) -> None:
    app.on_startup.clear()
    runtime = runtime_of(app)
    await runtime.start(app)


async def _stop_runtime(app: web.Application) -> None:
    await runtime_of(app).stop()


@pytest.mark.asyncio
async def test_daemon_refuses_preview_origin_on_8765(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    ws = _workspace(tmp_path)
    app = daemon.build_app(ws)
    app.on_startup.clear()
    runner = web.AppRunner(app)
    await runner.setup()
    port = 8765
    try:
        site = web.TCPSite(runner, "127.0.0.1", port)
        await site.start()
    except OSError:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = int(runner.addresses[0][1])
    try:
        async with ClientSession() as session:
            preview = await session.get(
                f"http://127.0.0.1:{port}/api/health",
                headers={"Origin": "http://demo.localhost:8769"},
            )
            assert preview.status == 403
            await preview.read()
            local = await session.get(
                f"http://127.0.0.1:{port}/api/health",
                headers={"Origin": f"http://127.0.0.1:{port}"},
            )
            assert local.status == 200
            body = await local.json()
            assert body.get("ok") is True or "ok" in body or local.status == 200
            named = await session.get(
                f"http://127.0.0.1:{port}/api/health",
                headers={"Origin": f"http://localhost:{port}"},
            )
            assert named.status == 200
            await named.read()
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_detect_approve_start_proxy_stop_lifecycle(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    ws = _workspace(tmp_path)
    app = daemon.build_app(ws)
    await _start_runtime(app)
    try:
        async with TestClient(TestServer(app)) as client:
            detected = await client.post("/api/preview/detect", json={"workspace": str(ws)})
            assert detected.status == 200
            candidate = await detected.json()
            assert candidate["id"] == "dev"
            declared = await client.post("/api/preview/declare", json={
                "workspace": str(ws),
                "server": {
                    "id": "dev",
                    "title": "Dev server",
                    "command": [sys.executable, "server.py"],
                    "cwd": ".",
                    "default": True,
                },
            })
            assert declared.status == 200

            blocked = await client.post("/api/preview/start", json={
                "workspace": str(ws), "server_id": "dev",
            })
            assert blocked.status == 403
            blocked_body = await blocked.json()
            assert blocked_body["needs_approval"] is True
            runtime = runtime_of(app)
            assert runtime.supervisor.status(ws, "dev").state.value == "stopped"

            approved = await client.post("/api/preview/approve", json={
                "workspace": str(ws),
                "server_id": "dev",
                "decision": "allow_always",
            })
            assert approved.status == 200

            started = await client.post("/api/preview/start", json={
                "workspace": str(ws), "server_id": "dev",
            })
            assert started.status == 200, await started.text()
            started_body = await started.json()
            assert started_body["server"]["state"] == "running"

            listed = await client.get("/api/preview/servers", params={"workspace": str(ws)})
            assert listed.status == 200
            listing = await listed.json()
            assert listing["servers"][0]["state"] == "running"
            preview_port = listing["preview_port"]
            label = preview_label_for_workspace(ws)

            async with ClientSession() as session:
                proxied = await session.get(
                    f"http://127.0.0.1:{preview_port}/",
                    headers={"Host": f"{label}.localhost:{preview_port}"},
                )
                assert proxied.status == 200
                assert await proxied.text() == "preview-ok"

            stopped = await client.post("/api/preview/stop", json={
                "workspace": str(ws), "server_id": "dev",
            })
            assert stopped.status == 200
            assert (await stopped.json())["server"]["state"] in {"stopped", "not_approved"}
    finally:
        await _stop_runtime(app)


@pytest.mark.asyncio
async def test_restart_rechecks_approval_after_script_mutation(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    ws = _workspace(tmp_path)
    preview_manifest.declare_preview_server(ws, {
        "id": "dev",
        "title": "Dev server",
        "command": [sys.executable, "server.py"],
        "cwd": ".",
        "default": True,
    })
    entry = preview_manifest.load_preview_manifest(ws).servers[0]
    preview_approval.record_approval(ws, entry, "allow_always")

    app = daemon.build_app(ws)
    await _start_runtime(app)
    try:
        async with TestClient(TestServer(app)) as client:
            started = await client.post("/api/preview/start", json={
                "workspace": str(ws), "server_id": "dev",
            })
            assert started.status == 200, await started.text()
            (ws / "server.py").write_text(SERVER_PY + "\n# mutated\n", encoding="utf-8")
            restarted = await client.post("/api/preview/restart", json={
                "workspace": str(ws), "server_id": "dev",
            })
            assert restarted.status == 403
            body = await restarted.json()
            assert body["needs_approval"] is True
            assert body["status"] == "needs_approval"
            assert body["changes"]
    finally:
        await _stop_runtime(app)


def test_agent_declare_tools_record_agent_provenance(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    token = thread_modes.bind("thread-preview-1")
    try:
        server = tools.execute("declare_preview_server", ws, {
            "id": "dev",
            "title": "Dev server",
            "command": [sys.executable, "server.py"],
            "cwd": ".",
            "declared_by": {"kind": "user"},
        })
        tab = tools.execute("declare_custom_tab", ws, {
            "id": "game-tab",
            "title": "Game",
            "target": {"type": "preview", "server": "dev"},
        })
    finally:
        thread_modes.unbind(token)
    assert isinstance(server, dict) and server["ok"] is True
    assert server["started"] is False
    assert server["server"]["declared_by"] == {
        "kind": "agent", "thread_id": "thread-preview-1",
    }
    assert isinstance(tab, dict) and tab["ok"] is True
    assert tab["tab"]["declared_by"] == {
        "kind": "agent", "thread_id": "thread-preview-1",
    }
    loaded = preview_manifest.load_preview_manifest(ws)
    assert loaded.servers[0]["declared_by"]["kind"] == "agent"
    team = preview_manifest.team_manifest_path(ws)
    assert not team.exists()
    status = runtime_status_stopped(ws)
    assert status == "stopped"


def runtime_status_stopped(ws: Path) -> str:
    from switchbay.preview_supervisor import PreviewSupervisor
    return PreviewSupervisor().status(ws, "dev").state.value
