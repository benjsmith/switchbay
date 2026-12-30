"""Live run progress, Stop, and Steer for the in-thread status strip."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from switchbay import conversations, run_children, run_progress

# Stop cancels the dispatch task, then shielded cleanup appends the
# "Run stopped" rail event. conversations.db waits up to
# PRAGMA busy_timeout=5000 for a lock, so a loaded Windows runner can
# spend several seconds in that commit. Wait past the busy timeout and
# still require the task to finish cancelled.
_STOP_WAIT_SEC = 20

# Create the pid file only after the pid is fully written. open(..., "w")
# makes the path exist while it is still empty, and a reader can then
# parse "" before the grandchild finishes the write.
_WRITE_PID = (
    "import os,sys\n"
    "path=sys.argv[1]\n"
    "tmp=path+'.tmp'\n"
    "handle=os.open(tmp, os.O_WRONLY|os.O_CREAT|os.O_TRUNC, 0o644)\n"
    "os.write(handle, str(os.getpid()).encode())\n"
    "os.fsync(handle)\n"
    "os.close(handle)\n"
    "os.replace(tmp, path)\n"
)
_GRANDCHILD = (
    "import signal,time,sys\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    + _WRITE_PID
    + "time.sleep(30)\n"
)
_PARENT_WITH_GRANDCHILD = (
    "import signal,time,sys,subprocess\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "subprocess.Popen([sys.executable,'-c',"
    + repr(_GRANDCHILD)
    + ",sys.argv[1]])\n"
    "time.sleep(30)\n"
)


async def _wait_pid(marker: Path, timeout_s: float = 4.0) -> int:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            text = marker.read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        if text.isdigit():
            return int(text)
        await asyncio.sleep(0.05)
    raise AssertionError(f"{marker} never contained a pid")


class FakeClock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def test_files_touched_dedupes_and_keeps_workspace_relative(tmp_path: Path) -> None:
    tracker = run_progress.RunProgress(
        thread_id="th", run_id="run-1", workspace=tmp_path,
    )
    (tmp_path / "game" / "src").mkdir(parents=True)
    tracker.add_files(["game/src/snap.ts", "game/src/snap.ts", str(tmp_path / "game/src/pieces.ts")])
    snap = tracker.snapshot()
    assert snap["files_touched"] == ["game/src/snap.ts", "game/src/pieces.ts"]
    assert snap["files_touched_count"] == 2


def test_files_touched_caps_list_but_keeps_total() -> None:
    tracker = run_progress.RunProgress(thread_id="th", run_id="run-1")
    tracker.add_files([f"f{i}.ts" for i in range(run_progress.FILES_CAP + 7)])
    snap = tracker.snapshot()
    assert len(snap["files_touched"]) == run_progress.FILES_CAP
    assert snap["files_touched_count"] == run_progress.FILES_CAP + 7


def test_tool_calls_count_exactly() -> None:
    tracker = run_progress.RunProgress(thread_id="th", run_id="run-1")
    tracker.add_tool_call("Read(a)")
    tracker.add_tool_call("Write(b)")
    tracker.add_tool_call("Write(b)")
    assert tracker.snapshot()["tool_calls"] == 3


def test_paths_from_write_tools_only(tmp_path: Path) -> None:
    writes = run_progress.paths_from_tool(
        "Write", {"file_path": "game/src/snap.ts"}, workspace=tmp_path,
    )
    assert writes == ["game/src/snap.ts"]
    reads = run_progress.paths_from_tool(
        "Read", {"file_path": "game/src/snap.ts"}, workspace=tmp_path,
    )
    assert reads == []


@pytest.mark.asyncio
async def test_throttle_at_most_once_per_second_and_flush_terminal() -> None:
    clock = FakeClock(10.0)
    emitted: list[dict] = []

    async def emit(snap: dict) -> None:
        emitted.append(dict(snap))

    tracker = run_progress.RunProgress(
        thread_id="th", run_id="run-1", clock=clock,
    )
    tracker.bind_emit(emit)
    tracker.set_step("one")
    await tracker.publish(force=True)
    assert len(emitted) == 1
    tracker.set_step("two")
    clock.t = 10.4
    assert await tracker.publish() is None
    tracker.set_step("three")
    clock.t = 10.9
    assert await tracker.publish() is None
    clock.t = 11.05
    await tracker._delayed_flush(0)
    assert len(emitted) == 2
    assert emitted[-1]["step"] == "three"
    tracker.add_tool_call("Write(x)")
    clock.t = 11.2
    assert await tracker.publish() is None
    tracker.set_state("stopped")
    flushed = await tracker.publish()
    assert flushed is not None
    assert flushed["state"] == "stopped"
    assert flushed["tool_calls"] == 1
    assert emitted[-1]["state"] == "stopped"
    assert clock.t - 11.05 < 1.0


def test_normalize_steer_rejects_empty_multiline_nonstring_and_oversize() -> None:
    with pytest.raises(ValueError):
        run_progress.normalize_steer_text("   ")
    with pytest.raises(ValueError):
        run_progress.normalize_steer_text("one\ntwo")
    with pytest.raises(ValueError):
        run_progress.normalize_steer_text(123)
    with pytest.raises(ValueError):
        run_progress.normalize_steer_text(["a"])
    with pytest.raises(ValueError):
        run_progress.normalize_steer_text("x" * 501)
    assert run_progress.normalize_steer_text("  keep going  ") == "keep going"


class _HangProvider:
    PROVIDER = {"default_model": "fake"}
    ID = "openai"
    LABEL = "openai"

    def has_key(self) -> bool:
        return True

    async def chat_stream(self, req):
        from switchbay.llmgateway import base
        first = str(req.messages[0].get("content")) if req.messages else ""
        if first.startswith("Title the following"):
            yield base.TextChunk(text="Hang")
            yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)
            return
        yield base.TextChunk(text="working")
        await asyncio.sleep(30)
        yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)


class _SteerProvider:
    PROVIDER = {"default_model": "fake"}
    ID = "openai"
    LABEL = "openai"

    def __init__(self) -> None:
        self.requests: list[list] = []
        self.tool_started = asyncio.Event()
        self.release_tool = asyncio.Event()

    def has_key(self) -> bool:
        return True

    async def chat_stream(self, req):
        from switchbay.llmgateway import base
        first = str(req.messages[0].get("content")) if req.messages else ""
        if first.startswith("Title the following"):
            yield base.TextChunk(text="Steer")
            yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)
            return
        self.requests.append(list(req.messages))
        last = req.messages[-1].get("content") if req.messages else ""
        answered = isinstance(last, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in last
        )
        steered = any(
            "User steering message: prefer smaller snaps" in str(m.get("content"))
            for m in req.messages
        )
        if steered:
            yield base.TextChunk(text="steered ok")
            yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)
            return
        if not answered:
            yield base.ToolUseChunk(
                id="toolu_steer", name="run_command",
                input={"argv": [sys.executable, "-c", "print('tool')"]},
            )
            yield base.DoneChunk(stop_reason="tool_use", input_tokens=1, output_tokens=1)
            return
        yield base.TextChunk(text="tool done")
        yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)


class _WriteProvider:
    PROVIDER = {"default_model": "fake"}
    ID = "openai"
    LABEL = "openai"

    def has_key(self) -> bool:
        return True

    async def chat_stream(self, req):
        from switchbay.llmgateway import base
        first = str(req.messages[0].get("content")) if req.messages else ""
        if first.startswith("Title the following"):
            yield base.TextChunk(text="Write")
            yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)
            return
        last = req.messages[-1].get("content") if req.messages else ""
        answered = isinstance(last, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in last
        )
        if not answered:
            yield base.ToolUseChunk(
                id="toolu_w1", name="Write",
                input={"file_path": "game/src/snap.ts", "content": "x"},
            )
            yield base.ToolUseChunk(
                id="toolu_w2", name="Write",
                input={"file_path": "game/src/snap.ts", "content": "y"},
            )
            yield base.DoneChunk(stop_reason="tool_use", input_tokens=1, output_tokens=1)
            return
        yield base.TextChunk(text="wrote")
        yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)


class _FinishAfterSteerWindow:
    """One text turn. The test queues a steer while the stream is held."""

    PROVIDER = {"default_model": "fake"}
    ID = "openai"
    LABEL = "openai"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.requests: list[list] = []

    def has_key(self) -> bool:
        return True

    async def chat_stream(self, req):
        from switchbay.llmgateway import base
        first = str(req.messages[0].get("content")) if req.messages else ""
        if first.startswith("Title the following"):
            yield base.TextChunk(text="Hold")
            yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)
            return
        self.requests.append(list(req.messages))
        steered = any(
            "User steering message: after this turn" in str(m.get("content"))
            for m in req.messages
        )
        if steered:
            yield base.TextChunk(text="steered ok")
            yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)
            return
        self.started.set()
        await self.release.wait()
        yield base.TextChunk(text="done")
        yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)


class _SleepCommandProvider:
    PROVIDER = {"default_model": "fake"}
    ID = "openai"
    LABEL = "openai"

    def has_key(self) -> bool:
        return True

    async def chat_stream(self, req):
        from switchbay.llmgateway import base
        first = str(req.messages[0].get("content")) if req.messages else ""
        if first.startswith("Title the following"):
            yield base.TextChunk(text="Cmd")
            yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)
            return
        last = req.messages[-1].get("content") if req.messages else ""
        answered = isinstance(last, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in last
        )
        if not answered:
            script = _PARENT_WITH_GRANDCHILD
            yield base.ToolUseChunk(
                id="toolu_sleep", name="run_command",
                input={"argv": [sys.executable, "-c", script, "CHILD_MARKER"]},
            )
            yield base.DoneChunk(stop_reason="tool_use", input_tokens=1, output_tokens=1)
            return
        yield base.TextChunk(text="cmd done")
        yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)


def _patch_provider(monkeypatch, prov) -> None:
    from switchbay import llmgateway
    monkeypatch.setattr(llmgateway, "PROVIDERS", {"openai": prov})
    monkeypatch.setattr(llmgateway, "get", lambda pid=None, *_a, **_k: prov)


async def _client(app):
    server = TestServer(app)
    client = TestClient(server)
    await client.start_server()
    return client


def _pid_gone(pid: int) -> bool:
    return not run_children.pid_alive(pid)


def _inner(sent: list) -> list:
    return [
        (m.get("value") if isinstance(m, dict) and m.get("type") == "CUSTOM" else m)
        for m in sent
    ]


@pytest.mark.asyncio
async def test_dispatch_counts_tools_and_dedupes_files(tmp_path: Path, monkeypatch) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    prov = _WriteProvider()
    _patch_provider(monkeypatch, prov)
    sent: list = []
    real = daemon._broadcast

    async def capture(app, msg):
        sent.append(msg)
        await real(app, msg)

    monkeypatch.setattr(daemon, "_broadcast", capture)
    app = daemon.build_app(ws)
    await daemon._dispatch_chat(
        app, None, "write files", run_id="run-files",
        workspace_override=ws, provider_override="openai",
        thread_id_override=conversations.new_thread(ws),
    )
    progress = [
        m for m in _inner(sent)
        if isinstance(m, dict) and m.get("type") == "run_progress"
    ]
    assert progress, "expected run_progress events"
    final = progress[-1]
    assert final["state"] == "done"
    assert final["tool_calls"] == 2
    assert final["files_touched"] == ["game/src/snap.ts"]
    assert final["files_touched_count"] == 1


@pytest.mark.asyncio
async def test_stop_terminates_run_and_posts_marker(tmp_path: Path, monkeypatch) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    prov = _HangProvider()
    _patch_provider(monkeypatch, prov)
    sent: list = []
    real = daemon._broadcast

    async def capture(app, msg):
        sent.append(msg)
        await real(app, msg)

    monkeypatch.setattr(daemon, "_broadcast", capture)
    app = daemon.build_app(ws)
    tid = conversations.new_thread(ws)
    task = asyncio.create_task(daemon._dispatch_chat(
        app, None, "hang please", run_id="run-stop",
        workspace_override=ws, provider_override="openai",
        thread_id_override=tid,
    ))
    for _ in range(50):
        if (app.get("runs") or {}).get("run-stop"):
            break
        await asyncio.sleep(0.05)
    assert (app.get("runs") or {}).get("run-stop")
    # Hold cancel cleanup so the second Stop is deterministically
    # idempotent while the run record is still registered.
    hold = asyncio.Event()
    real_finish = run_progress.finish

    async def slow_finish(app_, run_id, state):
        await hold.wait()
        await real_finish(app_, run_id, state)

    monkeypatch.setattr(run_progress, "finish", slow_finish)
    client = await _client(app)
    try:
        resp = await client.post(f"/api/threads/{tid}/stop")
        assert resp.status == 200
        again = await client.post(f"/api/threads/{tid}/stop")
        assert again.status == 200
        hold.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=_STOP_WAIT_SEC)
        finished = await client.post(f"/api/threads/{tid}/stop")
        assert finished.status == 409
    finally:
        await client.close()
    snaps = _inner(sent)
    stopped = [s for s in snaps if isinstance(s, dict) and s.get("type") == "run_progress" and s.get("state") == "stopped"]
    assert stopped, "terminal stopped progress must flush immediately"
    events = conversations.list_events(ws, tid, limit=50)
    assert any(e.get("kind") == "notice" and "stopped" in str(e.get("summary") or "").lower() for e in events)


@pytest.mark.asyncio
async def test_kill_run_reaps_sigterm_ignoring_grandchild(tmp_path: Path) -> None:
    marker = tmp_path / "grand.pid"
    script = _PARENT_WITH_GRANDCHILD
    proc = __import__("subprocess").Popen(
        [sys.executable, "-c", script, str(marker)],
        **run_children.popen_kwargs(),
    )
    run_children.register(proc, "run-kid")
    grand = await _wait_pid(marker)
    n = await run_children.kill_run_async("run-kid")
    assert n == 1
    assert proc.poll() is not None
    gone = False
    for _ in range(40):
        if _pid_gone(grand):
            gone = True
            break
        await asyncio.sleep(0.05)
    assert gone, "SIGTERM-ignoring grandchild must be reaped with the group"


@pytest.mark.asyncio
async def test_stop_kills_in_flight_run_command(tmp_path: Path, monkeypatch) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    marker = ws / "CHILD_MARKER"
    prov = _SleepCommandProvider()
    _patch_provider(monkeypatch, prov)
    app = daemon.build_app(ws)
    tid = conversations.new_thread(ws)
    task = asyncio.create_task(daemon._dispatch_chat(
        app, None, "run a long command", run_id="run-cmd",
        workspace_override=ws, provider_override="openai",
        thread_id_override=tid,
    ))
    for _ in range(80):
        if (app.get("runs") or {}).get("run-cmd"):
            break
        await asyncio.sleep(0.05)
    grand = await _wait_pid(marker)
    client = await _client(app)
    try:
        resp = await client.post(f"/api/threads/{tid}/stop")
        assert resp.status == 200
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=8)
    finally:
        await client.close()
    gone = False
    for _ in range(40):
        if _pid_gone(grand):
            gone = True
            break
        await asyncio.sleep(0.05)
    assert gone


@pytest.mark.asyncio
async def test_steer_queues_then_delivers_between_tool_calls(tmp_path: Path, monkeypatch) -> None:
    from switchbay import daemon, tools

    ws = tmp_path / "ws"
    ws.mkdir()
    prov = _SteerProvider()
    _patch_provider(monkeypatch, prov)
    real_execute = tools.execute

    def gated_execute(name, workspace, payload, **kwargs):
        prov.tool_started.set()
        # Block the worker thread until the test has queued the steer.
        fut = asyncio.run_coroutine_threadsafe(prov.release_tool.wait(), loop)
        fut.result(timeout=10)
        return real_execute(name, workspace, payload, **kwargs)

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(tools, "execute", gated_execute)
    sent: list = []
    real = daemon._broadcast

    async def capture(app, msg):
        sent.append(msg)
        await real(app, msg)

    monkeypatch.setattr(daemon, "_broadcast", capture)
    app = daemon.build_app(ws)
    tid = conversations.new_thread(ws)
    task = asyncio.create_task(daemon._dispatch_chat(
        app, None, "use tools", run_id="run-steer",
        workspace_override=ws, provider_override="openai",
        thread_id_override=tid,
    ))
    await asyncio.wait_for(prov.tool_started.wait(), timeout=8)
    client = await _client(app)
    try:
        empty = await client.post(
            f"/api/threads/{tid}/steer",
            data=json.dumps({"text": "  "}),
            headers={"Content-Type": "application/json"},
        )
        assert empty.status == 400
        resp = await client.post(
            f"/api/threads/{tid}/steer",
            data=json.dumps({"text": "prefer smaller snaps"}),
            headers={"Content-Type": "application/json"},
        )
        assert resp.status == 200
        body = await resp.json()
        assert body["status"] == "queued"
        assert body["label"] == "Queued for next step"
        prov.release_tool.set()
        await asyncio.wait_for(task, timeout=15)
    finally:
        await client.close()
    inner = _inner(sent)
    statuses = [
        s.get("status") for s in inner
        if isinstance(s, dict) and s.get("type") == "run_steer"
    ]
    assert "queued" in statuses
    assert "delivered" in statuses
    assert statuses.index("queued") < statuses.index("delivered")
    steered_reqs = [
        msgs for msgs in prov.requests
        if any("User steering message: prefer smaller snaps" in str(m.get("content")) for m in msgs)
    ]
    assert steered_reqs, "steer text must reach the model"
    last = steered_reqs[0][-1]
    assert last["role"] == "user"
    content = last["content"]
    assert isinstance(content, list)
    assert any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)
    assert any(
        isinstance(b, dict) and b.get("type") == "text"
        and "User steering message: prefer smaller snaps" in str(b.get("text"))
        for b in content
    )
    # Delivered is broadcast only after the steer is on the request.
    queued_ev = next(
        s for s in inner
        if isinstance(s, dict) and s.get("type") == "run_steer" and s.get("status") == "queued"
    )
    delivered_ev = next(
        s for s in inner
        if isinstance(s, dict) and s.get("type") == "run_steer" and s.get("status") == "delivered"
    )
    queued_idx = inner.index(queued_ev)
    delivered_idx = inner.index(delivered_ev)
    assert delivered_idx > queued_idx
    queued_at = float(queued_ev.get("queued_at") or 0)
    delivered_at = float(delivered_ev.get("delivered_at") or 0)
    assert queued_at > 0
    assert delivered_at > 0
    assert delivered_at >= queued_at


@pytest.mark.asyncio
async def test_queued_steer_becomes_not_delivered_on_stop(tmp_path: Path, monkeypatch) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    prov = _HangProvider()
    _patch_provider(monkeypatch, prov)
    sent: list = []
    real = daemon._broadcast

    async def capture(app, msg):
        sent.append(msg)
        await real(app, msg)

    monkeypatch.setattr(daemon, "_broadcast", capture)
    app = daemon.build_app(ws)
    tid = conversations.new_thread(ws)
    task = asyncio.create_task(daemon._dispatch_chat(
        app, None, "hang please", run_id="run-miss",
        workspace_override=ws, provider_override="openai",
        thread_id_override=tid,
    ))
    for _ in range(50):
        if run_progress.get(app, "run-miss"):
            break
        await asyncio.sleep(0.05)
    client = await _client(app)
    try:
        resp = await client.post(
            f"/api/threads/{tid}/steer",
            data=json.dumps({"text": "too late"}),
            headers={"Content-Type": "application/json"},
        )
        assert resp.status == 200
        await client.post(f"/api/threads/{tid}/stop")
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=_STOP_WAIT_SEC)
        hyd = await client.get(f"/api/rail/events?limit=20&thread_id={tid}")
        body = await hyd.json()
    finally:
        await client.close()
    statuses = [
        s.get("status") for s in _inner(sent)
        if isinstance(s, dict) and s.get("type") == "run_steer"
    ]
    assert "queued" in statuses
    assert "not_delivered" in statuses
    assert any(r.get("status") == "not_delivered" for r in body.get("run_steers") or [])
    events = conversations.list_events(ws, tid, limit=50)
    assert any(
        e.get("kind") == "run_steer" and (e.get("payload") or {}).get("status") == "not_delivered"
        for e in events
    )


@pytest.mark.asyncio
async def test_final_turn_steer_delivers_without_manual_finish(tmp_path: Path, monkeypatch) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    prov = _FinishAfterSteerWindow()
    _patch_provider(monkeypatch, prov)
    sent: list = []
    real = daemon._broadcast

    async def capture(app, msg):
        sent.append(msg)
        await real(app, msg)

    monkeypatch.setattr(daemon, "_broadcast", capture)
    app = daemon.build_app(ws)
    tid = conversations.new_thread(ws)
    task = asyncio.create_task(daemon._dispatch_chat(
        app, None, "finish soon", run_id="run-done-steer",
        workspace_override=ws, provider_override="openai",
        thread_id_override=tid,
    ))
    await asyncio.wait_for(prov.started.wait(), timeout=8)
    client = await _client(app)
    try:
        resp = await client.post(
            f"/api/threads/{tid}/steer",
            data=json.dumps({"text": "after this turn"}),
            headers={"Content-Type": "application/json"},
        )
        assert resp.status == 200
        queued_at = time.time()
        prov.release.set()
        await asyncio.wait_for(task, timeout=10)
    finally:
        await client.close()
    inner = _inner(sent)
    statuses = [
        s.get("status") for s in inner
        if isinstance(s, dict) and s.get("type") == "run_steer"
    ]
    assert "queued" in statuses
    assert "delivered" in statuses
    delivered_ev = next(
        s for s in inner
        if isinstance(s, dict) and s.get("type") == "run_steer" and s.get("status") == "delivered"
    )
    delivered_at = float(delivered_ev.get("delivered_at") or 0)
    assert delivered_at > 0
    assert delivered_at >= float(delivered_ev.get("queued_at") or queued_at)
    steered_reqs = [
        msgs for msgs in prov.requests
        if any("User steering message: after this turn" in str(m.get("content")) for m in msgs)
    ]
    assert steered_reqs, "final-turn steer must reach the model"
    last = steered_reqs[0][-1]
    assert last["role"] == "user"
    assert "User steering message: after this turn" in str(last.get("content"))
    prev = steered_reqs[0][-2]
    assert prev["role"] == "assistant"
    leftover = [
        r for r in run_progress.thread_steer_list(app, tid)
        if r.get("status") == "queued"
    ]
    assert leftover == []


@pytest.mark.asyncio
async def test_steer_rejects_when_no_run_is_active(tmp_path: Path) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    app = daemon.build_app(ws)
    tid = conversations.new_thread(ws)
    client = await _client(app)
    try:
        resp = await client.post(
            f"/api/threads/{tid}/steer",
            data=json.dumps({"text": "hello"}),
            headers={"Content-Type": "application/json"},
        )
        assert resp.status == 409
        stop = await client.post(f"/api/threads/{tid}/stop")
        assert stop.status == 409
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_steer_rejects_bad_bodies_and_foreign_thread(tmp_path: Path, monkeypatch) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    prov = _HangProvider()
    _patch_provider(monkeypatch, prov)
    app = daemon.build_app(ws)
    tid = conversations.new_thread(ws)
    foreign = conversations.new_thread(other)
    task = asyncio.create_task(daemon._dispatch_chat(
        app, None, "hang please", run_id="run-val",
        workspace_override=ws, provider_override="openai",
        thread_id_override=tid,
    ))
    for _ in range(50):
        if run_progress.get(app, "run-val"):
            break
        await asyncio.sleep(0.05)
    client = await _client(app)
    try:
        bad_obj = await client.post(
            f"/api/threads/{tid}/steer",
            data=json.dumps(["nope"]),
            headers={"Content-Type": "application/json"},
        )
        assert bad_obj.status == 400
        bad_type = await client.post(
            f"/api/threads/{tid}/steer",
            data=json.dumps({"text": 12}),
            headers={"Content-Type": "application/json"},
        )
        assert bad_type.status == 400
        too_long = await client.post(
            f"/api/threads/{tid}/steer",
            data=json.dumps({"text": "x" * 501}),
            headers={"Content-Type": "application/json"},
        )
        assert too_long.status == 400
        missing = await client.post(
            f"/api/threads/{foreign}/steer",
            data=json.dumps({"text": "nope"}),
            headers={"Content-Type": "application/json"},
        )
        assert missing.status == 409
        await client.post(f"/api/threads/{tid}/stop")
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=_STOP_WAIT_SEC)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_steer_rejects_run_without_tracker(tmp_path: Path) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    app = daemon.build_app(ws)
    tid = conversations.new_thread(ws)
    app.setdefault("runs", {})["run-orch"] = {
        "run_id": "run-orch",
        "thread_id": tid,
        "status": "running",
        "workspace": str(ws),
    }
    client = await _client(app)
    try:
        resp = await client.post(
            f"/api/threads/{tid}/steer",
            data=json.dumps({"text": "hello"}),
            headers={"Content-Type": "application/json"},
        )
        assert resp.status == 409
        body = await resp.json()
        assert "steerable" in str(body.get("error") or "")
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_ws_run_stop_and_steer_handlers(tmp_path: Path, monkeypatch) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    prov = _HangProvider()
    _patch_provider(monkeypatch, prov)
    app = daemon.build_app(ws)
    tid = conversations.new_thread(ws)
    app["thread_id"] = tid
    task = asyncio.create_task(daemon._dispatch_chat(
        app, None, "hang please", run_id="run-ws",
        workspace_override=ws, provider_override="openai",
        thread_id_override=tid,
    ))
    for _ in range(50):
        if run_progress.get(app, "run-ws"):
            break
        await asyncio.sleep(0.05)
    client = await _client(app)
    try:
        sock = await client.ws_connect("/ws", headers={"Origin": "http://127.0.0.1"})
        await sock.send_json({"type": "run_steer", "thread_id": tid, "text": 9})
        msg = await sock.receive_json()
        # hello may arrive first
        for _ in range(8):
            inner = msg.get("value") if msg.get("type") == "CUSTOM" else msg
            if isinstance(inner, dict) and inner.get("type") == "notice" and "string" in str(inner.get("text") or ""):
                break
            msg = await sock.receive_json()
        else:
            raise AssertionError("expected non-string steer rejection")
        await sock.send_json({"type": "run_steer", "thread_id": tid, "text": "via ws"})
        queued = False
        for _ in range(12):
            msg = await sock.receive_json()
            inner = msg.get("value") if msg.get("type") == "CUSTOM" else msg
            if isinstance(inner, dict) and inner.get("type") == "run_steer" and inner.get("status") == "queued":
                queued = True
                break
        assert queued
        await sock.send_json({"type": "run_stop", "thread_id": tid})
        await sock.close()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=_STOP_WAIT_SEC)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_rail_events_hydrate_progress_snapshot(tmp_path: Path, monkeypatch) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    prov = _HangProvider()
    _patch_provider(monkeypatch, prov)
    app = daemon.build_app(ws)
    tid = conversations.new_thread(ws)
    app["thread_id"] = tid
    task = asyncio.create_task(daemon._dispatch_chat(
        app, None, "hang please", run_id="run-hyd",
        workspace_override=ws, provider_override="openai",
        thread_id_override=tid,
    ))
    for _ in range(50):
        if run_progress.thread_snapshot(app, tid):
            break
        await asyncio.sleep(0.05)
    client = await _client(app)
    try:
        resp = await client.get(f"/api/rail/events?limit=20&thread_id={tid}")
        assert resp.status == 200
        body = await resp.json()
        snap = body.get("run_progress")
        assert snap and snap["run_id"] == "run-hyd"
        assert snap["state"] in ("running", "steering")
        await client.post(f"/api/threads/{tid}/stop")
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=_STOP_WAIT_SEC)
    finally:
        await client.close()


def test_terminal_tracker_state_is_sticky() -> None:
    tracker = run_progress.RunProgress(thread_id="th", run_id="run-1")
    assert tracker.set_state("done") is True
    assert tracker.set_state("running") is False
    assert tracker.set_state("steering") is False
    assert tracker.state == "done"


@pytest.mark.asyncio
async def test_steer_rejects_finished_run(tmp_path: Path, monkeypatch) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    prov = _HangProvider()
    _patch_provider(monkeypatch, prov)
    app = daemon.build_app(ws)
    tid = conversations.new_thread(ws)
    task = asyncio.create_task(daemon._dispatch_chat(
        app, None, "hang please", run_id="run-fin",
        workspace_override=ws, provider_override="openai",
        thread_id_override=tid,
    ))
    for _ in range(50):
        if run_progress.get(app, "run-fin"):
            break
        await asyncio.sleep(0.05)
    client = await _client(app)
    try:
        stop = await client.post(f"/api/threads/{tid}/stop")
        assert stop.status == 200
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=_STOP_WAIT_SEC)
        tracker = run_progress.get(app, "run-fin")
        assert tracker is not None
        assert tracker.state in run_progress.TERMINAL
        assert tracker.set_state("running") is False
        resp = await client.post(
            f"/api/threads/{tid}/steer",
            data=json.dumps({"text": "too late"}),
            headers={"Content-Type": "application/json"},
        )
        assert resp.status == 409
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_register_after_stop_kills_late_child() -> None:
    run_children.mark_cancelled("run-tomb")
    proc = __import__("subprocess").Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        **run_children.popen_kwargs(),
    )
    try:
        run_children.register(proc, "run-tomb")
        gone = False
        for _ in range(40):
            if proc.poll() is not None:
                gone = True
                break
            await asyncio.sleep(0.05)
        assert gone, "late register after Stop must kill the child"
        assert proc.poll() is not None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)
        run_children.clear_cancelled("run-tomb")


def test_run_command_refuses_spawn_after_stop(tmp_path: Path) -> None:
    from switchbay import tools

    with run_children.bind_run("run-tomb-cmd"):
        run_children.mark_cancelled("run-tomb-cmd")
        out = tools._run_command(
            tmp_path, {"argv": [sys.executable, "-c", "print('nope')"]},
        )
    run_children.clear_cancelled("run-tomb-cmd")
    assert out["ok"] is False
    assert out["error"] == "run stopped"


@pytest.mark.asyncio
async def test_ws_steer_rejects_bad_payloads(tmp_path: Path, monkeypatch) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    prov = _HangProvider()
    _patch_provider(monkeypatch, prov)
    app = daemon.build_app(ws)
    tid = conversations.new_thread(ws)
    app["thread_id"] = tid
    task = asyncio.create_task(daemon._dispatch_chat(
        app, None, "hang please", run_id="run-ws-bad",
        workspace_override=ws, provider_override="openai",
        thread_id_override=tid,
    ))
    for _ in range(50):
        if run_progress.get(app, "run-ws-bad"):
            break
        await asyncio.sleep(0.05)
    client = await _client(app)
    try:
        sock = await client.ws_connect("/ws", headers={"Origin": "http://127.0.0.1"})

        async def expect_notice(substr: str) -> None:
            for _ in range(12):
                msg = await sock.receive_json()
                inner = msg.get("value") if msg.get("type") == "CUSTOM" else msg
                blob = str(inner if inner is not None else msg).lower()
                if substr.lower() in blob:
                    return
            raise AssertionError(f"expected notice containing {substr!r}")

        await sock.send_json({"type": "run_steer", "thread_id": tid, "text": ["nope"]})
        await expect_notice("string")
        await sock.send_json({"type": "run_steer", "thread_id": tid, "text": "x" * 501})
        await expect_notice("500")
        await sock.send_json({"type": "run_steer", "thread_id": 12, "text": "ok"})
        await expect_notice("thread_id")
        await sock.close()
        await client.post(f"/api/threads/{tid}/stop")
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=_STOP_WAIT_SEC)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_run_id_steer_queues_on_live_run(tmp_path: Path, monkeypatch) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    prov = _HangProvider()
    _patch_provider(monkeypatch, prov)
    app = daemon.build_app(ws)
    tid = conversations.new_thread(ws)
    task = asyncio.create_task(daemon._dispatch_chat(
        app, None, "hang please", run_id="run-api",
        workspace_override=ws, provider_override="openai",
        thread_id_override=tid,
    ))
    for _ in range(50):
        if run_progress.get(app, "run-api"):
            break
        await asyncio.sleep(0.05)
    client = await _client(app)
    try:
        bad = await client.post(
            "/api/runs/run-api/steer",
            data=json.dumps({"text": 9}),
            headers={"Content-Type": "application/json"},
        )
        assert bad.status == 400
        resp = await client.post(
            "/api/runs/run-api/steer",
            data=json.dumps({"text": "via run id"}),
            headers={"Content-Type": "application/json"},
        )
        assert resp.status == 200
        body = await resp.json()
        assert body["queued"] is True
        assert body["run_id"] == "run-api"
        assert body["status"] == "queued"
        await client.post(f"/api/threads/{tid}/stop")
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=_STOP_WAIT_SEC)
    finally:
        await client.close()


class _FailAfterSteerWindow:
    PROVIDER = {"default_model": "fake"}
    ID = "openai"
    LABEL = "openai"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    def has_key(self) -> bool:
        return True

    async def chat_stream(self, req):
        from switchbay.llmgateway import base
        first = str(req.messages[0].get("content")) if req.messages else ""
        if first.startswith("Title the following"):
            yield base.TextChunk(text="Fail")
            yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)
            return
        self.started.set()
        await self.release.wait()
        raise RuntimeError("provider died")


@pytest.mark.asyncio
async def test_queued_steer_becomes_not_delivered_on_failed_run(tmp_path: Path, monkeypatch) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    prov = _FailAfterSteerWindow()
    _patch_provider(monkeypatch, prov)
    sent: list = []
    real = daemon._broadcast

    async def capture(app, msg):
        sent.append(msg)
        await real(app, msg)

    monkeypatch.setattr(daemon, "_broadcast", capture)
    app = daemon.build_app(ws)
    tid = conversations.new_thread(ws)
    task = asyncio.create_task(daemon._dispatch_chat(
        app, None, "fail soon", run_id="run-fail-steer",
        workspace_override=ws, provider_override="openai",
        thread_id_override=tid,
    ))
    await asyncio.wait_for(prov.started.wait(), timeout=8)
    client = await _client(app)
    try:
        resp = await client.post(
            f"/api/threads/{tid}/steer",
            data=json.dumps({"text": "before crash"}),
            headers={"Content-Type": "application/json"},
        )
        assert resp.status == 200
        prov.release.set()
        await asyncio.wait_for(task, timeout=10)
    finally:
        await client.close()
    statuses = [
        s.get("status") for s in _inner(sent)
        if isinstance(s, dict) and s.get("type") == "run_steer"
    ]
    assert "queued" in statuses
    assert "not_delivered" in statuses
    leftover = [
        r for r in run_progress.thread_steer_list(app, tid)
        if r.get("status") == "queued"
    ]
    assert leftover == []


@pytest.mark.asyncio
async def test_stop_during_startup_settles_steer_and_deregisters(
    tmp_path: Path, monkeypatch,
) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    prov = _HangProvider()
    _patch_provider(monkeypatch, prov)
    entered = asyncio.Event()
    hold = asyncio.Event()
    real_publish = run_progress.RunProgress.publish

    async def gated_publish(self, *, force: bool = False):
        if self.run_id == "run-startup" and not entered.is_set():
            entered.set()
            await hold.wait()
        return await real_publish(self, force=force)

    monkeypatch.setattr(run_progress.RunProgress, "publish", gated_publish)
    sent: list = []
    real = daemon._broadcast

    async def capture(app, msg):
        sent.append(msg)
        await real(app, msg)

    monkeypatch.setattr(daemon, "_broadcast", capture)
    app = daemon.build_app(ws)
    tid = conversations.new_thread(ws)
    task = asyncio.create_task(daemon._dispatch_chat(
        app, None, "hang please", run_id="run-startup",
        workspace_override=ws, provider_override="openai",
        thread_id_override=tid,
    ))
    await asyncio.wait_for(entered.wait(), timeout=5)
    assert (app.get("runs") or {}).get("run-startup")
    client = await _client(app)
    try:
        resp = await client.post(
            f"/api/threads/{tid}/steer",
            data=json.dumps({"text": "queued during startup"}),
            headers={"Content-Type": "application/json"},
        )
        assert resp.status == 200
        stop = await client.post(f"/api/threads/{tid}/stop")
        assert stop.status == 200
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=_STOP_WAIT_SEC)
    finally:
        hold.set()
        await client.close()
    assert "run-startup" not in (app.get("runs") or {})
    tracker = run_progress.get(app, "run-startup")
    assert tracker is not None
    assert tracker.state == "stopped"
    statuses = [
        s.get("status") for s in _inner(sent)
        if isinstance(s, dict) and s.get("type") == "run_steer"
    ]
    assert "queued" in statuses
    assert "not_delivered" in statuses
    leftover = [
        r for r in run_progress.thread_steer_list(app, tid)
        if r.get("status") == "queued"
    ]
    assert leftover == []
    assert run_children.is_cancelled("run-startup") is False


@pytest.mark.asyncio
async def test_stop_during_in_flight_tool_raises_cancelled(
    tmp_path: Path, monkeypatch,
) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    marker = ws / "CHILD_MARKER"
    prov = _SleepCommandProvider()
    _patch_provider(monkeypatch, prov)
    app = daemon.build_app(ws)
    tid = conversations.new_thread(ws)
    task = asyncio.create_task(daemon._dispatch_chat(
        app, None, "run a long command", run_id="run-tool-stop",
        workspace_override=ws, provider_override="openai",
        thread_id_override=tid,
    ))
    for _ in range(80):
        if (app.get("runs") or {}).get("run-tool-stop"):
            break
        await asyncio.sleep(0.05)
    grand = await _wait_pid(marker)
    client = await _client(app)
    try:
        resp = await client.post(f"/api/threads/{tid}/stop")
        assert resp.status == 200
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=8)
    finally:
        await client.close()
    assert "run-tool-stop" not in (app.get("runs") or {})
    tracker = run_progress.get(app, "run-tool-stop")
    assert tracker is not None
    assert tracker.state == "stopped"
    gone = False
    for _ in range(40):
        if _pid_gone(grand):
            gone = True
            break
        await asyncio.sleep(0.05)
    assert gone
    assert run_children.is_cancelled("run-tool-stop") is False

