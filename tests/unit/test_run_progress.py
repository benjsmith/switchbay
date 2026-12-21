"""Live run progress, Stop, and Steer for the in-thread status strip."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from switchbay import conversations, run_children, run_progress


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
    # Immediate terminal flush did not wait out the remaining throttle window.
    assert clock.t - 11.05 < 1.0


def test_normalize_steer_rejects_empty_and_multiline() -> None:
    with pytest.raises(ValueError):
        run_progress.normalize_steer_text("   ")
    with pytest.raises(ValueError):
        run_progress.normalize_steer_text("one\ntwo")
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
        self.seen: list[str] = []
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
        last = req.messages[-1].get("content") if req.messages else ""
        if isinstance(last, str):
            self.seen.append(last)
        answered = isinstance(last, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in last
        )
        steered = any(
            isinstance(m.get("content"), str) and "prefer smaller snaps" in str(m.get("content"))
            for m in req.messages
        )
        if steered:
            yield base.TextChunk(text="steered ok")
            yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)
            return
        if not answered:
            yield base.ToolUseChunk(
                id="toolu_steer", name="run_command",
                input={"argv": ["python", "-c", "import time; time.sleep(0.4)"]},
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


def _patch_provider(monkeypatch, prov) -> None:
    from switchbay import llmgateway
    monkeypatch.setattr(llmgateway, "PROVIDERS", {"openai": prov})
    monkeypatch.setattr(llmgateway, "get", lambda pid=None, *_a, **_k: prov)


async def _client(app):
    server = TestServer(app)
    client = TestClient(server)
    await client.start_server()
    return client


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
        (m.get("value") if m.get("type") == "CUSTOM" else m)
        for m in sent
        if (m.get("type") == "CUSTOM" and (m.get("value") or {}).get("type") == "run_progress")
        or m.get("type") == "run_progress"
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
    client = await _client(app)
    try:
        resp = await client.post(f"/api/threads/{tid}/stop")
        assert resp.status == 200
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5)
    finally:
        await client.close()
    snaps = [
        (m.get("value") if isinstance(m, dict) and m.get("type") == "CUSTOM" else m)
        for m in sent
    ]
    stopped = [s for s in snaps if isinstance(s, dict) and s.get("type") == "run_progress" and s.get("state") == "stopped"]
    assert stopped, "terminal stopped progress must flush immediately"
    events = conversations.list_events(ws, tid, limit=50)
    assert any(e.get("kind") == "notice" and "stopped" in str(e.get("summary") or "").lower() for e in events)


@pytest.mark.asyncio
async def test_stop_kills_child_tool_process(tmp_path: Path) -> None:
    import sys
    marker = tmp_path / "alive.txt"
    proc = __import__("subprocess").Popen(
        [sys.executable, "-c", f"import time; open({str(marker)!r}, 'w').write('1'); time.sleep(30)"],
        **run_children.popen_kwargs(),
    )
    run_children.register(proc, "run-kid")
    for _ in range(40):
        if marker.exists():
            break
        time.sleep(0.05)
    n = run_children.kill_run("run-kid")
    assert n == 1
    assert proc.poll() is not None


@pytest.mark.asyncio
async def test_steer_queues_then_delivers_between_tool_calls(tmp_path: Path, monkeypatch) -> None:
    from switchbay import daemon

    ws = tmp_path / "ws"
    ws.mkdir()
    prov = _SteerProvider()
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
        app, None, "use tools", run_id="run-steer",
        workspace_override=ws, provider_override="openai",
        thread_id_override=tid,
    ))
    for _ in range(80):
        rec = (app.get("runs") or {}).get("run-steer")
        if rec and rec.get("tool_count"):
            break
        await asyncio.sleep(0.05)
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
        await asyncio.wait_for(task, timeout=15)
    finally:
        await client.close()
    inner = [
        (m.get("value") if isinstance(m, dict) and m.get("type") == "CUSTOM" else m)
        for m in sent
    ]
    statuses = [
        s.get("status") for s in inner
        if isinstance(s, dict) and s.get("type") == "run_steer"
    ]
    assert "queued" in statuses
    assert "delivered" in statuses
    assert statuses.index("queued") < statuses.index("delivered")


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
            await asyncio.wait_for(task, timeout=5)
    finally:
        await client.close()
