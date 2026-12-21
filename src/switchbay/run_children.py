"""Child processes owned by a live rail run.

Stop must terminate the run *and* any tool subprocess it started
(`run_command` today). The dispatch loop binds the current run id
around each `tools.execute`; handlers register a Popen so cancel
can kill it without waiting for the 120s command timeout.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator
import logging
import os
import signal
import subprocess
import sys

log = logging.getLogger("switchbay.run_children")

_current_run: ContextVar[str | None] = ContextVar("switchbay_run_id", default=None)
_children: dict[str, list[Any]] = {}


def current_run_id() -> str | None:
    return _current_run.get()


@contextmanager
def bind_run(run_id: str) -> Iterator[None]:
    token = _current_run.set(run_id)
    try:
        yield
    finally:
        _current_run.reset(token)


def register(proc: Any, run_id: str | None = None) -> None:
    rid = run_id or current_run_id()
    if not rid or proc is None:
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


def _kill_proc(proc: Any) -> None:
    if proc is None:
        return
    if getattr(proc, "returncode", None) is not None:
        return
    pid = getattr(proc, "pid", None)
    try:
        if sys.platform != "win32" and isinstance(pid, int) and pid > 0:
            try:
                os.killpg(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                proc.terminate()
        else:
            proc.terminate()
    except ProcessLookupError:
        return
    except Exception:  # noqa: BLE001
        log.exception("terminate child pid=%s failed", pid)
    try:
        proc.wait(timeout=1.5)
        return
    except Exception:  # noqa: BLE001
        pass
    try:
        if sys.platform != "win32" and isinstance(pid, int) and pid > 0:
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                proc.kill()
        else:
            proc.kill()
    except ProcessLookupError:
        return
    except Exception:  # noqa: BLE001
        log.exception("kill child pid=%s failed", pid)


def kill_run(run_id: str) -> int:
    """Terminate every registered child of `run_id`. Returns how many."""
    procs = list(_children.pop(run_id, []) or [])
    for proc in procs:
        _kill_proc(proc)
    return len(procs)


def popen_kwargs() -> dict[str, Any]:
    """Start children in their own process group so Stop can reap them."""
    if sys.platform == "win32":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        return {"creationflags": flags} if flags else {}
    return {"start_new_session": True}
