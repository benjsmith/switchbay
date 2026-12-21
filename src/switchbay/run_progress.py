"""Live per-run progress snapshots for the in-thread status strip.

The daemon emits a `run_progress` WebSocket event whenever a tracked
field changes, throttled to at most once per second. Terminal states
(`stopped`, `done`, `failed`) always flush immediately so the final
file and tool counts are exact. The latest snapshot is kept per
thread so a browser reload mid-run still paints the strip.

Steer queueing force-publishes the `steering` snapshot so the strip
updates immediately; that one emit is allowed to skip the 1/s throttle.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable
import asyncio
import logging
import time
import uuid

log = logging.getLogger("switchbay.run_progress")

STATES = frozenset({"running", "steering", "stopped", "done", "failed"})
TERMINAL = frozenset({"stopped", "done", "failed"})
ACTIVE = frozenset({"running", "steering"})
MIN_INTERVAL_S = 1.0
FILES_CAP = 40
MAX_STEER_CHARS = 500
STEER_STATUSES = frozenset({"queued", "delivered", "not_delivered"})
THREAD_CAP = 64
PRUNE_GRACE_S = 30.0

WRITE_TOOLS = frozenset({
    "Write", "Edit", "MultiEdit", "NotebookEdit",
    "propose_wiki_page", "propose_page_edit", "propose_charter_edit",
    "propose_split", "create_report", "save_report_to_library",
    "write_slideshow", "author_slideshow", "slideshow_from_md",
    "author_sketch", "save_skill", "sheet_set_formula",
    "create_plot", "save_plot", "write_worksheet",
})
PATH_KEYS = (
    "file_path", "path", "notebook_path", "filepath", "target",
    "dest", "destination", "rel", "page",
)

Clock = Callable[[], float]


def iso_utc(ts: float | None = None) -> str:
    t = time.time() if ts is None else ts
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def workspace_rel(workspace: Path | str | None, raw: Any) -> str | None:
    """Return a workspace-relative POSIX path, or None if it escapes."""
    text = str(raw or "").strip()
    if not text:
        return None
    text = text.replace("\\", "/")
    if workspace is None:
        if text.startswith("/") or (len(text) > 1 and text[1] == ":"):
            return None
        cleaned = text.lstrip("./")
        return cleaned or None
    root = Path(workspace)
    try:
        candidate = Path(text)
        if candidate.is_absolute():
            rel = candidate.resolve().relative_to(root.resolve())
        else:
            rel = Path(text)
            # Reject `..` hops that would leave the workspace.
            joined = (root / rel).resolve()
            joined.relative_to(root.resolve())
            rel = joined.relative_to(root.resolve())
        out = str(rel).replace("\\", "/")
        if not out or out == "." or out.startswith(".."):
            return None
        return out
    except (OSError, ValueError):
        return None


def paths_from_tool(
    name: str,
    payload: dict[str, Any] | None,
    output: Any = None,
    *,
    workspace: Path | str | None = None,
) -> list[str]:
    """Collect workspace-relative paths a write/edit tool touched."""
    tool = str(name or "")
    mutating = tool in WRITE_TOOLS or tool.startswith((
        "propose_", "create_", "write_", "save_", "author_",
    )) or tool.endswith(("_edit", "_write"))
    if not mutating:
        return []
    found: list[str] = []
    blobs: list[Any] = []
    if isinstance(payload, dict):
        blobs.append(payload)
    if isinstance(output, dict):
        blobs.append(output)
    for blob in blobs:
        for key in PATH_KEYS:
            if key not in blob:
                continue
            rel = workspace_rel(workspace, blob.get(key))
            if rel and rel not in found:
                found.append(rel)
        writes = blob.get("writes")
        if isinstance(writes, list):
            for item in writes:
                if isinstance(item, dict):
                    rel = workspace_rel(workspace, item.get("path") or item.get("file_path"))
                    if rel and rel not in found:
                        found.append(rel)
    return found


class SteerItem:
    __slots__ = (
        "id", "text", "status", "run_id", "thread_id",
        "queued_at", "delivered_at",
    )

    def __init__(self, *, text: str, run_id: str, thread_id: str) -> None:
        self.id = f"steer-{uuid.uuid4().hex[:10]}"
        self.text = text
        self.status = "queued"
        self.run_id = run_id
        self.thread_id = thread_id
        self.queued_at = time.time()
        self.delivered_at: float | None = None

    def as_dict(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "id": self.id,
            "text": self.text,
            "status": self.status,
            "run_id": self.run_id,
            "thread_id": self.thread_id,
            "queued_at": self.queued_at,
        }
        if self.delivered_at is not None:
            body["delivered_at"] = self.delivered_at
        return body


class RunProgress:
    """Mutable snapshot + throttle state for one run."""

    def __init__(
        self,
        *,
        thread_id: str,
        run_id: str,
        workspace: Path | str | None = None,
        step: str = "",
        started_at: float | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.thread_id = thread_id
        self.run_id = run_id
        self.workspace = Path(workspace) if workspace else None
        self.state = "running"
        self.step = (step or "Working").strip() or "Working"
        self.started_at = started_at if started_at is not None else time.time()
        self.started_at_iso = iso_utc(self.started_at)
        self.ended_at: float | None = None
        self._files: list[str] = []
        self._file_set: set[str] = set()
        self.tool_calls = 0
        self.clock: Clock = clock or time.monotonic
        self.last_emit_at = 0.0
        self.last_payload: dict[str, Any] | None = None
        self._flush_task: asyncio.Task | None = None
        self._emit: Callable | None = None
        self._dirty = False

    def snapshot(self) -> dict[str, Any]:
        files = list(self._files[:FILES_CAP])
        body: dict[str, Any] = {
            "type": "run_progress",
            "thread_id": self.thread_id,
            "run_id": self.run_id,
            "state": self.state,
            "step": self.step,
            "started_at": self.started_at_iso,
            "files_touched": files,
            "files_touched_count": len(self._files),
            "tool_calls": int(self.tool_calls),
        }
        if self.ended_at is not None:
            body["ended_at"] = iso_utc(self.ended_at)
            body["elapsed_s"] = max(0.0, self.ended_at - self.started_at)
        return body

    def set_step(self, step: str) -> bool:
        text = (step or "").strip()
        if not text or text == self.step:
            return False
        self.step = text[:200]
        self._dirty = True
        return True

    def set_state(self, state: str) -> bool:
        if state not in STATES:
            raise ValueError(f"invalid run_progress state: {state}")
        if state == self.state:
            return False
        # Terminal states are sticky: a late steer must not revive a
        # finished tracker back to running/steering.
        if self.state in TERMINAL:
            return False
        self.state = state
        if state in TERMINAL and self.ended_at is None:
            self.ended_at = time.time()
        self._dirty = True
        return True

    def add_tool_call(self, step: str | None = None) -> None:
        self.tool_calls += 1
        self._dirty = True
        if step:
            self.set_step(step)

    def add_files(self, paths: list[str]) -> bool:
        changed = False
        for raw in paths:
            rel = workspace_rel(self.workspace, raw) if self.workspace else str(raw)
            if not rel or rel in self._file_set:
                continue
            self._file_set.add(rel)
            self._files.append(rel)
            changed = True
        if changed:
            self._dirty = True
        return changed

    def bind_emit(self, emit: Callable) -> None:
        self._emit = emit

    def cancel_flush(self) -> None:
        task = self._flush_task
        self._flush_task = None
        if task is not None and not task.done():
            task.cancel()

    async def publish(self, *, force: bool = False) -> dict[str, Any] | None:
        """Emit if dirty. Terminal states and `force` skip the throttle."""
        if not self._dirty and not force:
            return None
        snap = self.snapshot()
        if snap == self.last_payload and not force:
            self._dirty = False
            return None
        now = self.clock()
        terminal = self.state in TERMINAL
        due = terminal or force or self.last_emit_at <= 0 or (
            now - self.last_emit_at
        ) >= MIN_INTERVAL_S
        if due:
            await self._flush(snap, now)
            return snap
        self._schedule_flush()
        return None

    def _schedule_flush(self) -> None:
        if self._flush_task is not None and not self._flush_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        delay = max(0.0, MIN_INTERVAL_S - (self.clock() - self.last_emit_at))
        self._flush_task = loop.create_task(self._delayed_flush(delay))

    async def _delayed_flush(self, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        if not self._dirty:
            return
        snap = self.snapshot()
        await self._flush(snap, self.clock())

    async def _flush(self, snap: dict[str, Any], now: float) -> None:
        self.last_emit_at = now
        self.last_payload = dict(snap)
        self._dirty = False
        emit = self._emit
        if emit is None:
            return
        try:
            result = emit(snap)
            if asyncio.iscoroutine(result):
                await result
        except Exception:  # noqa: BLE001
            log.exception("run_progress emit failed")
            # Keep the snapshot dirty so a lost terminal frame can retry.
            self._dirty = True
            self.last_payload = None


def _store(app: Any) -> dict[str, RunProgress]:
    return app.setdefault("run_progress", {})


def _thread_store(app: Any) -> dict[str, dict[str, Any]]:
    return app.setdefault("thread_run_progress", {})


def _steer_store(app: Any) -> dict[str, list[SteerItem]]:
    return app.setdefault("run_steers", {})


def _thread_steers(app: Any) -> dict[str, list[dict[str, Any]]]:
    return app.setdefault("thread_run_steers", {})


def get(app: Any, run_id: str) -> RunProgress | None:
    rec = _store(app).get(run_id)
    return rec if isinstance(rec, RunProgress) else None


def thread_snapshot(app: Any, thread_id: str | None) -> dict[str, Any] | None:
    if not thread_id:
        return None
    snap = _thread_store(app).get(thread_id)
    return dict(snap) if isinstance(snap, dict) else None


def thread_steer_list(app: Any, thread_id: str | None) -> list[dict[str, Any]]:
    if not thread_id:
        return []
    rows = _thread_steers(app).get(thread_id) or []
    return [dict(r) for r in rows]


def _remember_thread(app: Any, tracker: RunProgress) -> None:
    _thread_store(app)[tracker.thread_id] = tracker.snapshot()


async def _broadcast_snap(app: Any, snap: dict[str, Any]) -> None:
    from switchbay.httpapi._ns import _daemon_ns
    from switchbay import protocol

    await _daemon_ns._broadcast(app, protocol.custom(snap))


def start(
    app: Any,
    *,
    thread_id: str,
    run_id: str,
    workspace: Path | str | None = None,
    step: str = "",
    started_at: float | None = None,
) -> RunProgress:
    tracker = RunProgress(
        thread_id=thread_id,
        run_id=run_id,
        workspace=workspace,
        step=step or "Working",
        started_at=started_at,
    )

    async def _emit(snap: dict[str, Any]) -> None:
        _remember_thread(app, tracker)
        await _broadcast_snap(app, snap)

    tracker.bind_emit(_emit)
    _store(app)[run_id] = tracker
    _steer_store(app).setdefault(run_id, [])
    _thread_steers(app).setdefault(thread_id, [])
    _remember_thread(app, tracker)
    _cap_thread_maps(app)
    return tracker


async def publish(app: Any, run_id: str, *, force: bool = False) -> None:
    tracker = get(app, run_id)
    if tracker is None:
        return
    await tracker.publish(force=force)
    _remember_thread(app, tracker)


async def note_step(app: Any, run_id: str, step: str) -> None:
    tracker = get(app, run_id)
    if tracker is None:
        return
    if tracker.set_step(step):
        await publish(app, run_id)


async def note_tool(
    app: Any,
    run_id: str,
    name: str,
    payload: dict[str, Any] | None = None,
    *,
    summary: str | None = None,
) -> None:
    tracker = get(app, run_id)
    if tracker is None:
        return
    label = summary or name
    tracker.add_tool_call(label)
    paths = paths_from_tool(name, payload, workspace=tracker.workspace)
    if paths:
        tracker.add_files(paths)
    await publish(app, run_id)


async def note_tool_result(
    app: Any,
    run_id: str,
    name: str,
    payload: dict[str, Any] | None,
    output: Any,
) -> None:
    tracker = get(app, run_id)
    if tracker is None:
        return
    paths = paths_from_tool(
        name, payload, output, workspace=tracker.workspace,
    )
    if paths and tracker.add_files(paths):
        await publish(app, run_id)


def _cap_thread_maps(app: Any) -> None:
    for store in (_thread_store(app), _thread_steers(app)):
        overflow = len(store) - THREAD_CAP
        if overflow > 0:
            for key in list(store)[:overflow]:
                store.pop(key, None)


def _schedule_prune(app: Any, run_id: str) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        _store(app).pop(run_id, None)
        _steer_store(app).pop(run_id, None)
        return

    async def _go() -> None:
        try:
            await asyncio.sleep(PRUNE_GRACE_S)
        except asyncio.CancelledError:
            return
        tracker = get(app, run_id)
        if tracker is not None and tracker.state in TERMINAL:
            _store(app).pop(run_id, None)
            _steer_store(app).pop(run_id, None)

    loop.create_task(_go())


async def settle_queued_steers(app: Any, run_id: str) -> list[SteerItem]:
    """Flip still-queued steers to not_delivered and broadcast/persist."""
    leftover = pending_steers(app, run_id)
    if not leftover:
        return []
    tracker = get(app, run_id)
    workspace = tracker.workspace if tracker is not None else None
    thread_id = tracker.thread_id if tracker is not None else leftover[0].thread_id
    settled: list[SteerItem] = []
    for item in leftover:
        item.status = "not_delivered"
        rows = _thread_steers(app).get(item.thread_id) or []
        for row in rows:
            if row.get("id") == item.id:
                row["status"] = "not_delivered"
        await emit_steer(app, item)
        if workspace is not None:
            from switchbay.httpapi._ns import _daemon_ns
            _daemon_ns._append_event(
                app, workspace, thread_id, "run_steer", item.text,
                source="user", actor="user",
                payload={"id": item.id, "status": "not_delivered"},
                ref_id=item.id, run_id=run_id,
            )
        settled.append(item)
    live = _steer_store(app).get(run_id) or []
    _steer_store(app)[run_id] = [s for s in live if s.status == "queued"]
    return settled


async def finish(app: Any, run_id: str, state: str) -> None:
    tracker = get(app, run_id)
    if tracker is None:
        return
    await settle_queued_steers(app, run_id)
    if tracker.state in TERMINAL:
        await tracker.publish(force=True)
        _remember_thread(app, tracker)
        tracker.cancel_flush()
        _schedule_prune(app, run_id)
        return
    tracker.set_state(state)
    await tracker.publish(force=True)
    _remember_thread(app, tracker)
    tracker.cancel_flush()
    _schedule_prune(app, run_id)


def active_run_for_thread(app: Any, thread_id: str) -> dict[str, Any] | None:
    runs: dict[str, dict[str, Any]] = app.get("runs") or {}
    busy = {
        "running", "planning", "merging", "verifying", "expanding",
        "synthesizing", "waiting_limits",
    }
    for rec in runs.values():
        if rec.get("thread_id") == thread_id and rec.get("status") in busy:
            return rec
    return None


def steerable_run_for_thread(
    app: Any, thread_id: str, *, workspace: Any = None,
) -> dict[str, Any] | None:
    """Busy run on this thread that owns a live delivery loop/tracker."""
    runs: dict[str, dict[str, Any]] = app.get("runs") or {}
    busy = {
        "running", "planning", "merging", "verifying", "expanding",
        "synthesizing", "waiting_limits",
    }
    want_ws = None
    if workspace is not None:
        try:
            want_ws = str(Path(workspace).resolve())
        except OSError:
            want_ws = str(workspace)
    chosen: dict[str, Any] | None = None
    for rec in runs.values():
        if rec.get("thread_id") != thread_id or rec.get("status") not in busy:
            continue
        run_id = str(rec.get("run_id") or "")
        tracker = get(app, run_id)
        if tracker is None or tracker.state in TERMINAL:
            continue
        if want_ws:
            rec_ws = str(rec.get("workspace") or "")
            try:
                rec_ws = str(Path(rec_ws).resolve()) if rec_ws else ""
            except OSError:
                pass
            if rec_ws and rec_ws != want_ws:
                continue
        chosen = rec
        break
    return chosen


def normalize_steer_text(text: Any) -> str:
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    if "\n" in text or "\r" in text:
        raise ValueError("steer text must be a single line")
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("text required")
    if len(cleaned) > MAX_STEER_CHARS:
        raise ValueError(f"text must be at most {MAX_STEER_CHARS} characters")
    return cleaned


def queue_steer(app: Any, thread_id: str, text: str) -> SteerItem:
    rec = steerable_run_for_thread(app, thread_id)
    if rec is None:
        raise LookupError("no steerable run on this thread")
    run_id = str(rec.get("run_id") or "")
    tracker = get(app, run_id)
    if tracker is None or tracker.state in TERMINAL:
        raise LookupError("no steerable run on this thread")
    item = SteerItem(text=text, run_id=run_id, thread_id=thread_id)
    _steer_store(app).setdefault(run_id, []).append(item)
    rows = _thread_steers(app).setdefault(thread_id, [])
    rows.append(item.as_dict())
    tracker.set_state("steering")
    tracker.set_step(f"Steer queued: {text[:80]}")
    return item


def pending_steers(app: Any, run_id: str) -> list[SteerItem]:
    return [s for s in (_steer_store(app).get(run_id) or []) if s.status == "queued"]


def take_queued(app: Any, run_id: str) -> list[SteerItem]:
    """Return queued steers without marking them delivered."""
    return list(pending_steers(app, run_id))


def mark_delivered(app: Any, item: SteerItem) -> None:
    item.status = "delivered"
    item.delivered_at = time.time()
    rows = _thread_steers(app).get(item.thread_id) or []
    for row in rows:
        if row.get("id") == item.id:
            row["status"] = "delivered"
            row["delivered_at"] = item.delivered_at
            row["queued_at"] = item.queued_at


def steer_label(status: str) -> str:
    if status == "delivered":
        return "Delivered"
    if status == "not_delivered":
        return "Not delivered"
    return "Queued for next step"


async def emit_steer(app: Any, item: SteerItem) -> None:
    from switchbay.httpapi._ns import _daemon_ns
    from switchbay import protocol

    await _daemon_ns._broadcast(app, protocol.custom({
        "type": "run_steer",
        "id": item.id,
        "thread_id": item.thread_id,
        "run_id": item.run_id,
        "text": item.text,
        "status": item.status,
        "label": steer_label(item.status),
        "queued_at": item.queued_at,
        "delivered_at": item.delivered_at,
    }))


def queue_steer_for_run(app: Any, run_id: str, text: str) -> SteerItem:
    """Queue a steer onto one specific run, not merely the thread."""
    tracker = get(app, run_id)
    if tracker is None or tracker.state in TERMINAL:
        raise LookupError("no steerable run on this thread")
    rec = (app.get("runs") or {}).get(run_id)
    if rec is None:
        raise LookupError("no steerable run on this thread")
    item = SteerItem(text=text, run_id=run_id, thread_id=tracker.thread_id)
    _steer_store(app).setdefault(run_id, []).append(item)
    rows = _thread_steers(app).setdefault(tracker.thread_id, [])
    rows.append(item.as_dict())
    tracker.set_state("steering")
    tracker.set_step(f"Steer queued: {text[:80]}")
    return item


async def mark_delivered_and_emit(app: Any, items: list[SteerItem]) -> None:
    """Call only after the steer text is on the conversation/messages."""
    if not items:
        return
    run_id = items[0].run_id
    for item in items:
        mark_delivered(app, item)
        await emit_steer(app, item)
    tracker = get(app, run_id)
    if tracker is not None:
        tracker.set_state("running")
        tracker.set_step(f"Steered: {items[-1].text[:80]}")
        await publish(app, run_id, force=True)
    live = _steer_store(app).get(run_id) or []
    _steer_store(app)[run_id] = [s for s in live if s.status == "queued"]


async def take_and_deliver(app: Any, run_id: str) -> list[SteerItem]:
    """Compatibility wrapper: take queued items and mark delivered.

    Callers that append to the model messages must use take_queued +
    mark_delivered_and_emit so Delivered is not broadcast early.
    """
    queued = take_queued(app, run_id)
    if not queued:
        tracker = get(app, run_id)
        if tracker is not None and tracker.state == "steering":
            tracker.set_state("running")
            await publish(app, run_id)
        return []
    await mark_delivered_and_emit(app, queued)
    return queued
