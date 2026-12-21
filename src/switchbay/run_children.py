"""Child processes owned by a live rail run.

Stop must terminate the run *and* any tool subprocess it started
(`run_command` today). The dispatch loop binds the current run id
around each `tools.execute`; handlers register a Popen so cancel
can kill it without waiting for the 120s command timeout.

On POSIX, kill is SIGTERM the process group, a short grace, then
SIGKILL the whole group so a grandchild that ignored SIGTERM cannot
survive. On Windows (`os.name == "nt"`) `signal.SIGKILL` and
`os.killpg` do not exist, so Stop uses `proc.terminate()` /
`proc.kill()` and `taskkill /T /F` to reap the tree.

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
_IS_WINDOWS = os.name == "nt"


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


def pid_alive(pid: int) -> bool:
    """Cross-platform liveness probe. Never uses os.kill(pid, 0) on Windows."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if _IS_WINDOWS:
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid,
        )
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(
                handle, ctypes.byref(exit_code),
            )
            return bool(ok) and exit_code.value == STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _windows_tree_kill(pid: int) -> None:
    try:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            capture_output=True, text=True, timeout=5,
        )
    except Exception:  # noqa: BLE001
        log.exception("taskkill pid=%s failed", pid)


def _signal_group(proc: Any, sig: int) -> None:
    pid = getattr(proc, "pid", None)
    if not _IS_WINDOWS and isinstance(pid, int) and pid > 0:
        try:
            os.killpg(pid, sig)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        kill_sig = getattr(signal, "SIGKILL", None)
        if kill_sig is not None and sig == kill_sig:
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
    if _IS_WINDOWS:
        try:
            proc.terminate()
        except ProcessLookupError:
            return
        except Exception:  # noqa: BLE001
            log.exception("terminate child pid=%s failed", pid)
        deadline = time.monotonic() + GRACE_S
        while time.monotonic() < deadline:
            if getattr(proc, "returncode", None) is not None:
                break
            time.sleep(0.05)
        if isinstance(pid, int) and pid > 0:
            _windows_tree_kill(pid)
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        except Exception:  # noqa: BLE001
            log.exception("kill child pid=%s failed", pid)
        try:
            proc.wait(timeout=1.0)
        except Exception:  # noqa: BLE001
            pass
        return
    _signal_group(proc, signal.SIGTERM)
    deadline = time.monotonic() + GRACE_S
    while time.monotonic() < deadline:
        if getattr(proc, "returncode", None) is not None:
            break
        time.sleep(0.05)
    # Always escalate: the leader may have exited while a grandchild
    # ignored SIGTERM and stayed in the same process group.
    kill_sig = getattr(signal, "SIGKILL", signal.SIGTERM)
    _signal_group(proc, kill_sig)
    try:
        proc.wait(timeout=1.0)
    except Exception:  # noqa: BLE001
        pass
    if isinstance(pid, int) and pid > 0:
        try:
            os.killpg(pid, kill_sig)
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
    if _IS_WINDOWS:
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        return {"creationflags": flags} if flags else {}
    return {"start_new_session": True}
