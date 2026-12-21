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
        "/api/workspaces/switch",
        json={"path": str(dest), "seq": 2, "client_id": "tab-a"},
    )
    assert newer.status == 200
    stale = await http.post(
        "/api/workspaces/switch",
        json={"path": str(start), "seq": 1, "client_id": "tab-a"},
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


async def test_fresh_client_can_switch_after_another_client(
    client, workspaces_pair,
):
    http, app = client
    start, dest, _a, _b = workspaces_pair
    for n in (1, 2, 3):
        path = dest if n % 2 else start
        resp = await http.post(
            "/api/workspaces/switch",
            json={"path": str(path), "seq": n, "client_id": "tab-old"},
        )
        assert resp.status == 200
    fresh = await http.post(
        "/api/workspaces/switch",
        json={"path": str(dest), "seq": 1, "client_id": "tab-new"},
    )
    assert fresh.status == 200
    listed = await (await http.get("/api/workspaces")).json()
    assert listed["active"] == str(dest.resolve())
    await _wait_hydrated(app)


async def test_workspace_client_seq_is_capped(client, workspaces_pair):
    http, app = client
    start, dest, _a, _b = workspaces_pair
    for i in range(130):
        path = dest if i % 2 else start
        resp = await http.post(
            "/api/workspaces/switch",
            json={"path": str(path), "seq": 1, "client_id": f"tab-{i}"},
        )
        assert resp.status == 200
    seen = app.get("workspace_client_seq") or {}
    assert len(seen) <= 128
    assert "tab-0" not in seen
    assert "tab-129" in seen
    await _wait_hydrated(app)


async def test_stale_hydrate_does_not_write_after_newer_switch(
    client, workspaces_pair, monkeypatch,
):
    http, app = client
    start, dest, start_tid, dest_tid = workspaces_pair
    gate = threading.Event()
    started = threading.Event()
    real_lookup = conversations.active_thread_id
    logs: list[str] = []
    ce_calls: list[str] = []
    reports: list[str] = []

    def gated_lookup(workspace: Path):
        if Path(workspace).resolve() == dest.resolve():
            started.set()
            gate.wait(timeout=5)
        return real_lookup(workspace)

    def record_ce(workspace: Path):
        ce_calls.append(str(Path(workspace).resolve()))
        return {"ok": True}

    real_log = daemon._log_workspace_switch

    def record_log(app_, path):
        logs.append(str(Path(path).resolve()))
        return real_log(app_, path)

    real_report = __import__("switchbay.tabstore", fromlist=["add_report_tab"]).add_report_tab

    def record_report(workspace: Path):
        reports.append(str(Path(workspace).resolve()))
        return real_report(workspace)

    monkeypatch.setattr(conversations, "active_thread_id", gated_lookup)
    monkeypatch.setattr("switchbay.ce_viewer_supervisor.start", record_ce)
    monkeypatch.setattr(
        "switchbay.httpapi.workspace_lifecycle._log_workspace_switch", record_log,
    )
    monkeypatch.setattr("switchbay.tabstore.add_report_tab", record_report)
    monkeypatch.setattr("switchbay.proposals.has_proposed", lambda _ws: True)

    first = asyncio.create_task(
        http.post("/api/workspaces/switch", json={"path": str(dest), "client_id": "tab-a", "seq": 1}),
    )
    assert await asyncio.to_thread(started.wait, 5)
    prev = app.get("workspace_hydrate_task")
    second = await http.post(
        "/api/workspaces/switch",
        json={"path": str(start), "client_id": "tab-a", "seq": 2},
    )
    assert (await first).status == 200
    assert second.status == 200
    assert isinstance(prev, asyncio.Task)
    await asyncio.wait({prev}, timeout=1)
    assert prev.cancelled()
    await _wait_hydrated(app)
    gate.set()
    await asyncio.sleep(0.2)
    leftover = app.get("workspace_hydrate_prev_task")
    if leftover is not None:
        await asyncio.wait({leftover})

    assert Path(app["workspace"]).resolve() == start.resolve()
    assert app.get("thread_id") == start_tid
    assert app.get("thread_id") != dest_tid
    assert str(dest.resolve()) not in logs
    assert str(start.resolve()) in logs
    assert str(dest.resolve()) not in reports
    assert not ce_calls or ce_calls[-1] == str(start.resolve())
    assert str(dest.resolve()) not in ce_calls or ce_calls.index(str(start.resolve())) < len(ce_calls)


async def test_aba_hydrate_writers_do_not_overlap(
    client, workspaces_pair, monkeypatch,
):
    http, app = client
    start, dest, _a, _b = workspaces_pair
    current = 0
    peak = 0
    lock = threading.Lock()
    started = threading.Event()
    release = threading.Event()
    real = __import__("switchbay.skillkit", fromlist=["mirror_into_workspace"]).mirror_into_workspace

    def slow_mirror(workspace: Path):
        nonlocal current, peak
        if Path(workspace).resolve() != start.resolve():
            return real(workspace)
        with lock:
            current += 1
            peak = max(peak, current)
        started.set()
        try:
            release.wait(timeout=5)
            return real(workspace)
        finally:
            with lock:
                current -= 1

    monkeypatch.setattr("switchbay.skillkit.mirror_into_workspace", slow_mirror)
    assert (await http.post(
        "/api/workspaces/switch",
        json={"path": str(dest), "client_id": "tab-a", "seq": 1},
    )).status == 200
    assert (await http.post(
        "/api/workspaces/switch",
        json={"path": str(start), "client_id": "tab-a", "seq": 2},
    )).status == 200
    assert await asyncio.to_thread(started.wait, 5)
    assert (await http.post(
        "/api/workspaces/switch",
        json={"path": str(dest), "client_id": "tab-a", "seq": 3},
    )).status == 200
    assert (await http.post(
        "/api/workspaces/switch",
        json={"path": str(start), "client_id": "tab-a", "seq": 4},
    )).status == 200
    await asyncio.sleep(0.2)
    release.set()
    await _wait_hydrated(app)
    prev = app.get("workspace_hydrate_prev_task")
    if prev is not None:
        await asyncio.wait({prev})
    assert peak == 1


async def test_ce_retarget_is_serialized_and_skips_stale(
    client, workspaces_pair, monkeypatch,
):
    http, app = client
    start, dest, _a, _b = workspaces_pair
    current = 0
    peak = 0
    calls: list[str] = []
    lock = threading.Lock()

    def slow_start(workspace: Path):
        nonlocal current, peak
        with lock:
            current += 1
            peak = max(peak, current)
            calls.append(str(Path(workspace).resolve()))
        try:
            threading.Event().wait(0.1)
            return {"ok": True}
        finally:
            with lock:
                current -= 1

    monkeypatch.setattr("switchbay.ce_viewer_supervisor.start", slow_start)
    first = asyncio.create_task(http.post(
        "/api/workspaces/switch",
        json={"path": str(dest), "client_id": "tab-a", "seq": 1},
    ))
    await asyncio.sleep(0.02)
    second = await http.post(
        "/api/workspaces/switch",
        json={"path": str(start), "client_id": "tab-a", "seq": 2},
    )
    assert (await first).status == 200
    assert second.status == 200
    deadline = asyncio.get_running_loop().time() + 4
    while asyncio.get_running_loop().time() < deadline and (
        not calls or calls[-1] != str(start.resolve())
    ):
        await asyncio.sleep(0.05)
    assert peak == 1
    assert calls[-1] == str(start.resolve())


async def test_restore_dest_thread_skips_a_stale_seq(
    client, workspaces_pair,
):
    _http, app = client
    start, dest, start_tid, dest_tid = workspaces_pair
    await daemon._activate(app, dest)
    dest_seq = int(app["workspace_switch_seq"])
    await daemon._activate(app, start)
    # `_activate` awaits hello while hydrate runs, so the start thread
    # may already be restored by the time the switch returns.
    assert app.get("thread_id") in (None, start_tid)
    outcome = await daemon._restore_dest_thread(app, dest, dest_seq)
    assert outcome == "superseded"
    assert app.get("thread_id") != dest_tid
    await _wait_hydrated(app)
    assert app.get("thread_id") == start_tid


async def test_dispatch_unblocks_before_ce_retarget(
    client, workspaces_pair, monkeypatch,
):
    http, app = client
    _start, dest, _a, dest_tid = workspaces_pair
    gate = threading.Event()

    def slow_ce(_workspace: Path):
        gate.wait(timeout=5)
        return {"ok": True}

    monkeypatch.setattr("switchbay.ce_viewer_supervisor.start", slow_ce)
    resp = await http.post(
        "/api/workspaces/switch",
        json={"path": str(dest), "client_id": "tab-a", "seq": 1},
    )
    assert resp.status == 200
    await daemon.await_workspace_hydrate(app)
    assert app.get("thread_id") == dest_tid
    assert app.get("workspace_hydrating") is False
    gate.set()

