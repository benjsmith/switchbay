"""Child processes owned by a live rail run.

Stop must terminate the run *and* any tool subprocess it started
(`run_command` today). The dispatch loop binds the current run id
around each `tools.execute`; handlers register a Popen so cancel
can kill it without waiting for the 120s command timeout.

Kill is SIGTERM the process group, a short grace, then SIGKILL the
whole group so a grandchild that ignored SIGTERM cannot survive.
A cancelled-run tombstone makes a late `register()` kill immediately
if Stop landed between Popen and register.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator
import asyncio
import logging
import os
import signal
import subprocess
import sys
import time

log = logging.getLogger("switchbay.run_children")

_current_run: ContextVar[str | None] = ContextVar("switchbay_run_id", default=None)
_children: dict[str, list[Any]] = {}
_cancelled: set[str] = set()
GRACE_S = 1.5


def current_run_id() -> str | None:
    return _current_run.get()


@contextmanager
def bind_run(run_id: str) -> Iterator[None]:
    token = _current_run.set(run_id)
    try:
        yield
    finally:
        _current_run.reset(token)


def is_cancelled(run_id: str | None = None) -> bool:
    rid = run_id or current_run_id()
    return bool(rid) and rid in _cancelled


def mark_cancelled(run_id: str) -> None:
    if run_id:
        _cancelled.add(run_id)


def clear_cancelled(run_id: str) -> None:
    _cancelled.discard(run_id)
    _children.pop(run_id, None)


def register(proc: Any, run_id: str | None = None) -> None:
    rid = run_id or current_run_id()
    if not rid or proc is None:
        return
    if rid in _cancelled:
        _kill_proc(proc)
        return
    _children.setdefault(rid, []).append(proc)


def unregister(proc: Any, run_id: str | None = None) -> None:
    rid = run_id or current_run_id()
    if not rid:
        return
    bucket = _children.get(rid)
    if not bucket:
        return
    try:
        bucket.remove(proc)
    except ValueError:
        pass
    if not bucket:
        _children.pop(rid, None)


def _signal_group(proc: Any, sig: int) -> None:
    pid = getattr(proc, "pid", None)
    if sys.platform != "win32" and isinstance(pid, int) and pid > 0:
        try:
            os.killpg(pid, sig)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        if sig == signal.SIGKILL:
            proc.kill()
        else:
            proc.terminate()
    except ProcessLookupError:
        return
    except Exception:  # noqa: BLE001
        log.exception("signal %s child pid=%s failed", sig, pid)


def _kill_proc(proc: Any) -> None:
    if proc is None:
        return
    pid = getattr(proc, "pid", None)
    _signal_group(proc, signal.SIGTERM)
    deadline = time.monotonic() + GRACE_S
    while time.monotonic() < deadline:
        if getattr(proc, "returncode", None) is not None:
            break
        time.sleep(0.05)
    # Always escalate: the leader may have exited while a grandchild
    # ignored SIGTERM and stayed in the same process group.
    _signal_group(proc, signal.SIGKILL)
    try:
        proc.wait(timeout=1.0)
    except Exception:  # noqa: BLE001
        pass
    if sys.platform != "win32" and isinstance(pid, int) and pid > 0:
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass


def kill_run(run_id: str) -> int:
    """Terminate every registered child of `run_id`. Returns how many."""
    mark_cancelled(run_id)
    procs = list(_children.pop(run_id, []) or [])
    for proc in procs:
        _kill_proc(proc)
    return len(procs)


async def kill_run_async(run_id: str) -> int:
    """Off-loop kill so Stop cannot block the event loop on wait()."""
    return await asyncio.to_thread(kill_run, run_id)


def popen_kwargs() -> dict[str, Any]:
    """Start children in their own process group so Stop can reap them."""
    if sys.platform == "win32":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        return {"creationflags": flags} if flags else {}
    return {"start_new_session": True}
