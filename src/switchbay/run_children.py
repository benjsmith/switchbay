"""Child processes owned by a live rail run.

Stop must terminate the run *and* any tool subprocess it started
(`run_command` today). The dispatch loop binds the current run id
around each `tools.execute`; handlers register a Popen so cancel
can kill it without waiting for the 120s command timeout.

On POSIX, kill is SIGTERM the process group, a short grace, then
SIGKILL the whole group so a grandchild that ignored SIGTERM cannot
survive. On Windows (`os.name == "nt"`) `signal.SIGKILL` and
`os.killpg` do not exist. `proc.terminate()` only ends the leader,
so Stop snapshots the descendant tree first and then
`taskkill /T /F` while the leader is still alive. Killing the
leader first reparents grandchildren and leaves them running.

A cancelled-run tombstone makes a late `register()` kill immediately
if Stop landed between Popen and register.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator
import asyncio
import ctypes
import logging
import os
import signal
import subprocess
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


def _windows_process_parents() -> dict[int, int]:
    """Map pid -> parent pid from a Toolhelp snapshot."""
    from ctypes import wintypes

    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap in (0, INVALID_HANDLE_VALUE, -1):
        return {}
    parents: dict[int, int] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            return {}
        while True:
            parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snap)
    return parents


def _windows_descendants(pid: int) -> list[int]:
    """Child PIDs of `pid`, walked while the leader is still alive."""
    if pid <= 0:
        return []
    children: dict[int, list[int]] = {}
    for child, parent in _windows_process_parents().items():
        children.setdefault(parent, []).append(child)
    out: list[int] = []
    stack = list(children.get(pid, []))
    seen: set[int] = set()
    while stack:
        cur = stack.pop()
        if cur in seen or cur <= 0:
            continue
        seen.add(cur)
        out.append(cur)
        stack.extend(children.get(cur, []))
    return out


def _windows_terminate_pid(pid: int) -> None:
    PROCESS_TERMINATE = 0x0001
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
    if not handle:
        return
    try:
        ctypes.windll.kernel32.TerminateProcess(handle, 1)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _windows_tree_kill(pid: int) -> None:
    """Kill `pid` and every descendant. Do not decode taskkill output.

    Windows taskkill writes OEM/UTF-16 text that is not valid in the
    process locale (cp1252), so `text=True` raises UnicodeDecodeError
    on the subprocess reader thread.
    """
    try:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            capture_output=True, timeout=5,
        )
    except Exception:  # noqa: BLE001
        log.exception("taskkill pid=%s failed", pid)


def _kill_windows_tree(proc: Any, pid: int | None) -> None:
    """Reap a Windows process tree without orphaning grandchildren."""
    descendants: list[int] = []
    if isinstance(pid, int) and pid > 0:
        descendants = _windows_descendants(pid)
        # Tree-kill while the leader is still alive so Windows can
        # still walk parent links to grandchildren.
        _windows_tree_kill(pid)
        for child in descendants:
            if pid_alive(child):
                _windows_terminate_pid(child)
                if pid_alive(child):
                    _windows_tree_kill(child)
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
    if isinstance(pid, int) and pid > 0:
        deadline = time.monotonic() + 1.0
        pending = [child for child in descendants if pid_alive(child)]
        while pending and time.monotonic() < deadline:
            time.sleep(0.05)
            pending = [child for child in pending if pid_alive(child)]
        for child in pending:
            _windows_terminate_pid(child)
            _windows_tree_kill(child)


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
        _kill_windows_tree(proc, pid if isinstance(pid, int) else None)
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
