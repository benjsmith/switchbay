"""Workspace switch returns before a large wiki finishes hydrating."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from switchbay import conversations, daemon, workspaces


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    h = tmp_path / "home"
    (h / ".config").mkdir(parents=True)
    for key, value in {
        "HOME": h,
        "USERPROFILE": h,
        "XDG_CONFIG_HOME": h / ".config",
        "XDG_DATA_HOME": h / ".local" / "share",
        "XDG_CACHE_HOME": h / ".cache",
        "XDG_STATE_HOME": h / ".local" / "state",
        "LOCALAPPDATA": h / "AppData" / "Local",
        "APPDATA": h / "AppData" / "Roaming",
    }.items():
        monkeypatch.setenv(key, str(value))
    return h


def _workspace(home: Path, name: str) -> tuple[Path, str]:
    ws = home / name
    (ws / "wiki").mkdir(parents=True)
    (ws / "wiki" / "index.md").write_text(f"# {name}\n", encoding="utf-8")
    with conversations._connect(ws):
        pass
    tid = conversations.new_thread(ws, title=name)
    workspaces.register(ws, set_active=False)
    return ws, tid


@pytest.fixture
def workspaces_pair(home: Path) -> tuple[Path, Path, str, str]:
    a, a_tid = _workspace(home, "alpha")
    b, b_tid = _workspace(home, "biocure")
    workspaces.register(a, set_active=True)
    return a, b, a_tid, b_tid


@pytest.fixture
async def client(workspaces_pair: tuple[Path, Path, str, str]):
    start, _dest, _a, _b = workspaces_pair
    app = daemon.build_app(start)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as c:
            yield c, app


def _gate_thread_lookup(monkeypatch, gate: threading.Event, target: Path) -> None:
    real = conversations.active_thread_id

    def gated(workspace: Path) -> str | None:
        if Path(workspace).resolve() == target.resolve():
            gate.wait(timeout=5)
        return real(workspace)

    monkeypatch.setattr(conversations, "active_thread_id", gated)


async def _wait_hydrated(app, timeout: float = 4) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline and app.get("workspace_hydrating"):
        await asyncio.sleep(0.05)
    assert app.get("workspace_hydrating") is False


async def test_switch_returns_before_slow_hydrate_finishes(
    client, workspaces_pair, monkeypatch,
):
    http, app = client
    _start, dest, _a_tid, dest_tid = workspaces_pair
    gate = threading.Event()
    _gate_thread_lookup(monkeypatch, gate, dest)

    resp = await http.post("/api/workspaces/switch", json={"path": str(dest), "seq": 1})
    assert resp.status == 200
    body = await resp.json()
    assert body["ok"] is True
    assert app["workspace_hydrating"] is True
    listed = await (await http.get("/api/workspaces")).json()
    assert listed["active"] == str(dest.resolve())

    gate.set()
    await _wait_hydrated(app)
    threads = await (await http.get("/api/threads")).json()
    assert threads.get("focused") == dest_tid


async def test_rapid_switch_ignores_stale_hydrate(
    client, workspaces_pair, monkeypatch,
):
    http, app = client
    start, dest, start_tid, dest_tid = workspaces_pair
    gate = threading.Event()
    _gate_thread_lookup(monkeypatch, gate, dest)

    first = asyncio.create_task(
        http.post("/api/workspaces/switch", json={"path": str(dest), "seq": 1}),
    )
    await asyncio.sleep(0.05)
    second = await http.post(
        "/api/workspaces/switch", json={"path": str(start), "seq": 2},
    )
    first_resp = await first
    assert first_resp.status == 200
    assert second.status == 200
    gate.set()
    await _wait_hydrated(app)

    assert Path(app["workspace"]).resolve() == start.resolve()
    listed = await (await http.get("/api/workspaces")).json()
    assert listed["active"] == str(start.resolve())
    assert app.get("thread_id") == start_tid
    assert app.get("thread_id") != dest_tid
    assert app.get("thread_kind")


async def test_stale_client_seq_does_not_move_the_daemon(
    client, workspaces_pair,
):
    http, app = client
    start, dest, start_tid, _dest_tid = workspaces_pair
    newer = await http.post(
        "/api/workspaces/switch", json={"path": str(dest), "seq": 2},
    )
    assert newer.status == 200
    stale = await http.post(
        "/api/workspaces/switch", json={"path": str(start), "seq": 1},
    )
    assert stale.status == 409
    listed = await (await http.get("/api/workspaces")).json()
    assert listed["active"] == str(dest.resolve())
    await _wait_hydrated(app)
    assert Path(app["workspace"]).resolve() == dest.resolve()
    assert app.get("thread_id") != start_tid


async def test_hydrate_exception_clears_hydrating_flag(
    client, workspaces_pair, monkeypatch,
):
    http, app = client
    _start, dest, _a, _b = workspaces_pair

    async def boom(*_a, **_k):
        raise RuntimeError("hydrate exploded")

    monkeypatch.setattr(
        "switchbay.httpapi.workspace_lifecycle._restore_dest_thread", boom,
    )
    resp = await http.post("/api/workspaces/switch", json={"path": str(dest), "seq": 1})
    assert resp.status == 200
    await _wait_hydrated(app)
    assert app.get("workspace_hydrating") is False
    assert Path(app["workspace"]).resolve() == dest.resolve()


async def test_dispatch_waits_for_hydrate_before_minting_a_thread(
    client, workspaces_pair, monkeypatch,
):
    http, app = client
    _start, dest, _a, dest_tid = workspaces_pair
    gate = threading.Event()
    _gate_thread_lookup(monkeypatch, gate, dest)
    resp = await http.post("/api/workspaces/switch", json={"path": str(dest), "seq": 1})
    assert resp.status == 200
    assert app.get("thread_id") is None

    waiter = asyncio.create_task(daemon.await_workspace_hydrate(app))
    await asyncio.sleep(0.05)
    assert not waiter.done()
    gate.set()
    await waiter
    assert app.get("thread_id") == dest_tid
