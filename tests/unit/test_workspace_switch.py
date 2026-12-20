"""Workspace switch returns before a large wiki finishes hydrating."""

from __future__ import annotations

import asyncio
import time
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


def _workspace(home: Path, name: str) -> Path:
    ws = home / name
    (ws / "wiki").mkdir(parents=True)
    (ws / "wiki" / "index.md").write_text(f"# {name}\n", encoding="utf-8")
    with conversations._connect(ws):
        pass
    conversations.new_thread(ws)
    workspaces.register(ws, set_active=False)
    return ws


@pytest.fixture
def workspaces_pair(home: Path) -> tuple[Path, Path]:
    a = _workspace(home, "alpha")
    b = _workspace(home, "biocure")
    workspaces.register(a, set_active=True)
    return a, b


@pytest.fixture
async def client(workspaces_pair: tuple[Path, Path]):
    start, _dest = workspaces_pair
    app = daemon.build_app(start)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as c:
            yield c, app


def _slow_thread_lookup(monkeypatch, delay: float = 1.2) -> None:
    real = conversations.active_thread_id

    def slow(workspace: Path) -> str | None:
        time.sleep(delay)
        return real(workspace)

    monkeypatch.setattr(conversations, "active_thread_id", slow)
    monkeypatch.setattr(daemon.conversations, "active_thread_id", slow)


async def test_switch_returns_before_slow_hydrate_finishes(
    client, workspaces_pair, monkeypatch,
):
    http, app = client
    _start, dest = workspaces_pair
    _slow_thread_lookup(monkeypatch, delay=1.2)

    t0 = time.monotonic()
    resp = await http.post("/api/workspaces/switch", json={"path": str(dest)})
    elapsed = time.monotonic() - t0
    assert resp.status == 200
    body = await resp.json()
    assert body["ok"] is True
    assert elapsed < 0.6, f"switch blocked on hydrate for {elapsed:.2f}s"

    listed = await (await http.get("/api/workspaces")).json()
    assert listed["active"] == str(dest.resolve())
    health = await (await http.get("/api/health")).json()
    assert Path(health["workspace"]).resolve() == dest.resolve()

    assert app["workspace_hydrating"] is True

    deadline = time.monotonic() + 4
    while time.monotonic() < deadline and app.get("workspace_hydrating"):
        await asyncio.sleep(0.05)
    assert app.get("workspace_hydrating") is False
    threads = await (await http.get("/api/threads")).json()
    assert threads.get("focused")


async def test_rapid_switch_ignores_stale_hydrate(
    client, workspaces_pair, monkeypatch,
):
    http, app = client
    start, dest = workspaces_pair
    _slow_thread_lookup(monkeypatch, delay=0.8)

    first = asyncio.create_task(
        http.post("/api/workspaces/switch", json={"path": str(dest)}),
    )
    await asyncio.sleep(0.05)
    second = await http.post("/api/workspaces/switch", json={"path": str(start)})
    first_resp = await first
    assert first_resp.status == 200
    assert second.status == 200

    listed = await (await http.get("/api/workspaces")).json()
    assert listed["active"] == str(start.resolve())

    deadline = time.monotonic() + 4
    while time.monotonic() < deadline and app.get("workspace_hydrating"):
        await asyncio.sleep(0.05)
    assert Path(app["workspace"]).resolve() == start.resolve()
    listed = await (await http.get("/api/workspaces")).json()
    assert listed["active"] == str(start.resolve())
