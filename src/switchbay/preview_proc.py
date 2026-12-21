"""Cross-platform preview process probes, start times, and tree shutdown."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("switchbay.preview_proc")

_IS_WINDOWS = os.name == "nt"


def pid_alive(pid: int) -> bool:
    """Cross-platform liveness probe. Never uses ``os.kill(pid, 0)`` on Windows."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if _IS_WINDOWS:
        import ctypes

        process_query_limited_information = 0x1000
        still_active = 259
        handle = ctypes.windll.kernel32.OpenProcess(
            process_query_limited_information, False, pid,
        )
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(
                handle, ctypes.byref(exit_code),
            )
            return bool(ok) and exit_code.value == still_active
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def get_process_start_time(pid: int) -> str | None:
    """OS process start time used to detect PID reuse.

    Linux: ``/proc/<pid>/stat`` field 22 (starttime ticks).
    macOS: ``ps -o lstart=``.
    Windows: ``GetProcessTimes`` creation FILETIME.
    """
    if not isinstance(pid, int) or pid <= 0:
        return None
    if sys.platform.startswith("linux"):
        return _linux_start_time(pid)
    if sys.platform == "darwin":
        started = _ps_lstart(pid)
        return f"macos:{started}" if started else None
    if _IS_WINDOWS:
        return _windows_start_time(pid)
    started = _ps_lstart(pid)
    return started


def _linux_start_time(pid: int) -> str | None:
    try:
        data = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return None
    rparen = data.rfind(")")
    if rparen < 0:
        return None
    fields = data[rparen + 2 :].split()
    # After comm: index 0 is state (field 3); starttime is field 22 → index 19.
    if len(fields) < 20:
        return None
    return f"linux:{fields[19]}"


def _ps_lstart(pid: int) -> str | None:
    try:
        out = subprocess.check_output(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = out.decode("utf-8", "replace").strip()
    return text or None


def _windows_start_time(pid: int) -> str | None:
    import ctypes
    from ctypes import wintypes

    class FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        created = FILETIME()
        exited = FILETIME()
        kernel = FILETIME()
        user = FILETIME()
        ok = ctypes.windll.kernel32.GetProcessTimes(
            handle,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        )
        if not ok:
            return None
        value = (int(created.dwHighDateTime) << 32) | int(created.dwLowDateTime)
        return f"win:{value}"
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def popen_kwargs() -> dict[str, Any]:
    if _IS_WINDOWS:
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        return {"creationflags": flags} if flags else {}
    return {"start_new_session": True}


def posix_group_alive(pgid: int) -> bool:
    """True when any process still belongs to ``pgid``. POSIX only."""
    if _IS_WINDOWS or pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def signal_posix_group(pgid: int, sig: int) -> None:
    """Signal a POSIX process group. Never falls back to ``os.kill(pgid)``."""
    if _IS_WINDOWS or pgid <= 0:
        return
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        return
    except PermissionError:
        log.warning("killpg pgid=%s sig=%s permission denied", pgid, sig)
    except OSError:
        log.exception("killpg pgid=%s sig=%s failed", pgid, sig)


def record_matches_live_tree(
    *,
    pid: int,
    pgid: int,
    start_time: str,
) -> bool:
    """True when a registry record still names a live preview tree.

    A live leader must match the recorded start time. On POSIX, a dead
    leader with a surviving process group is still ours: the kernel will
    not reuse that PID while any group member remains.
    """
    if pid_alive(pid):
        current = get_process_start_time(pid)
        return bool(current and start_time and current == start_time)
    if _IS_WINDOWS:
        return False
    if pgid > 0 and posix_group_alive(pgid) and not pid_alive(pgid):
        return True
    return False


def _windows_process_parents() -> dict[int, int]:
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snap in (0, 0xFFFFFFFF, ctypes.c_void_p(-1).value):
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


def windows_descendants(pid: int) -> list[int]:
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
    import ctypes

    handle = ctypes.windll.kernel32.OpenProcess(0x0001, False, pid)
    if not handle:
        return
    try:
        ctypes.windll.kernel32.TerminateProcess(handle, 1)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def windows_tree_kill(pid: int) -> None:
    """Kill ``pid`` and descendants. Do not decode taskkill OEM output."""
    try:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            capture_output=True,
            timeout=5,
        )
    except Exception:  # noqa: BLE001
        log.exception("taskkill pid=%s failed", pid)


def assign_windows_job(pid: int) -> int | None:
    """Put ``pid`` in a Job Object that dies when the handle closes."""
    if not _IS_WINDOWS or pid <= 0:
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = 0x2000
    ok = kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
    if not ok:
        kernel32.CloseHandle(job)
        return None
    proc = kernel32.OpenProcess(0x0100 | 0x0001, False, pid)
    if not proc:
        kernel32.CloseHandle(job)
        return None
    try:
        assigned = kernel32.AssignProcessToJobObject(job, proc)
    finally:
        kernel32.CloseHandle(proc)
    if not assigned:
        kernel32.CloseHandle(job)
        return None
    return int(job)


def close_windows_job(handle: int | None) -> None:
    if not handle or not _IS_WINDOWS:
        return
    import ctypes

    try:
        ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        log.exception("closing preview job object failed")


async def terminate_process_tree(
    *,
    pid: int,
    pgid: int | None,
    grace_seconds: float,
    proc: asyncio.subprocess.Process | None = None,
    job_handle: int | None = None,
) -> None:
    """Stop a preview process tree and wait until the group is gone."""
    grace = max(0.0, float(grace_seconds))
    group = int(pgid or pid)
    if _IS_WINDOWS:
        await _terminate_windows_tree(pid, grace, proc, job_handle)
        return

    if posix_group_alive(group):
        signal_posix_group(group, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if not posix_group_alive(group) and not pid_alive(pid):
            break
        if proc is not None and proc.returncode is not None and not posix_group_alive(group):
            break
        await asyncio.sleep(0.05)
    kill_sig = getattr(signal, "SIGKILL", signal.SIGTERM)
    if posix_group_alive(group):
        signal_posix_group(group, kill_sig)
    if proc is not None:
        try:
            await asyncio.wait_for(proc.wait(), timeout=1.0)
        except (asyncio.TimeoutError, ProcessLookupError):
            pass
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and (
        pid_alive(pid) or posix_group_alive(group)
    ):
        await asyncio.sleep(0.05)


async def _terminate_windows_tree(
    pid: int,
    grace: float,
    proc: asyncio.subprocess.Process | None,
    job_handle: int | None,
) -> None:
    descendants = windows_descendants(pid) if pid > 0 else []
    if pid > 0 and pid_alive(pid):
        windows_tree_kill(pid)
        for child in descendants:
            if pid_alive(child):
                _windows_terminate_pid(child)
                if pid_alive(child):
                    windows_tree_kill(child)
    if proc is not None and proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    close_windows_job(job_handle)
    deadline = time.monotonic() + max(grace, 1.0)
    while time.monotonic() < deadline and pid_alive(pid):
        await asyncio.sleep(0.05)
    if pid_alive(pid):
        windows_tree_kill(pid)
        _windows_terminate_pid(pid)
    if proc is not None:
        try:
            await asyncio.wait_for(proc.wait(), timeout=1.0)
        except (asyncio.TimeoutError, ProcessLookupError):
            pass
