"""Stop core-skill processes that the unit suite starts.

The daemon leaves the Curiosity Engine viewer and okstratr running on
shutdown so a restart can re-attach. Unit tests start those same
servers through ``daemon.build_app`` and workspace hydrate, then the
pytest process exits. A leftover ``uv run`` viewer holds the uv cache
lock, so the CI post-job ``uv cache prune`` waits five minutes and
exits 2.

Track only PIDs this suite spawned through a real ``subprocess.Popen``
and kill those process trees when the session finishes, before
``uv cache prune`` runs. Do not read supervisor pid files: those can
name a process the developer already had running.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from switchbay.preview_proc import pid_alive

# Captured at import, before any test replaces subprocess.Popen.
REAL_POPEN = subprocess.Popen

_TRACKED: dict[int, str | None] = {}
_STOP_GRACE_S = 5.0
_START_WAIT_S = 15.0
_IN_FLIGHT = 0
_IN_FLIGHT_LOCK = threading.Lock()


def track_pid(pid: int) -> None:
    """Remember a real supervisor child so session teardown can stop it."""
    if not isinstance(pid, int) or pid <= 1 or pid == os.getpid():
        return
    _TRACKED[pid] = _process_token(pid)


def begin_start() -> None:
    """Mark a supervisor ``start()`` call that is still running."""
    global _IN_FLIGHT
    with _IN_FLIGHT_LOCK:
        _IN_FLIGHT += 1


def end_start() -> None:
    global _IN_FLIGHT
    with _IN_FLIGHT_LOCK:
        _IN_FLIGHT = max(0, _IN_FLIGHT - 1)


def wait_for_starts(timeout: float = _START_WAIT_S) -> None:
    """Wait until background ``start()`` threads have returned."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with _IN_FLIGHT_LOCK:
            pending = _IN_FLIGHT
        if pending <= 0:
            return
        time.sleep(0.05)


def live_tracked_pids() -> list[int]:
    """PIDs we started that are still the same live process."""
    live: list[int] = []
    for pid, token in list(_TRACKED.items()):
        if _still_ours(pid, token):
            live.append(pid)
    return live


def reap_tracked_skill_processes() -> None:
    """Kill every tracked skill process tree and drop dead entries."""
    _reap_once()
    # start() runs in a daemon background thread. Killing the child
    # makes that thread return; wait so a late spawn is still tracked.
    wait_for_starts()
    _reap_once()


def _reap_once() -> None:
    for pid, token in list(_TRACKED.items()):
        if _still_ours(pid, token):
            _kill_tree(pid)
        _reap_child(pid)
        if not _still_ours(pid, token):
            _TRACKED.pop(pid, None)


def _still_ours(pid: int, token: str | None) -> bool:
    if not _really_alive(pid):
        return False
    if token is None:
        return True
    now = _process_token(pid)
    return now is None or now == token


def _process_token(pid: int) -> str | None:
    """Start-time token that does not use a test-stubbed subprocess.Popen."""
    if sys.platform.startswith("linux"):
        try:
            data = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        except OSError:
            return None
        rparen = data.rfind(")")
        if rparen < 0:
            return None
        fields = data[rparen + 2 :].split()
        # After comm: index 0 is state; starttime is field 22 → index 19.
        if len(fields) < 20:
            return None
        return f"linux:{fields[19]}"
    if sys.platform == "darwin":
        out = _real_output(["ps", "-o", "lstart=", "-p", str(pid)])
        text = out.strip()
        return f"darwin:{text}" if text else None
    if os.name == "nt":
        return _windows_start_time(pid)
    return None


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
        return f"win:{created.dwHighDateTime}:{created.dwLowDateTime}"
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _real_output(argv: list[str]) -> str:
    """Run a probe with the original Popen, ignoring test stubs."""
    try:
        proc = REAL_POPEN(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except OSError:
        return ""
    try:
        out, _err = proc.communicate(timeout=2)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return ""
    return out or ""


def _really_alive(pid: int) -> bool:
    """True when ``pid`` is running. Zombies count as dead.

    ``preview_proc.pid_alive`` uses ``os.kill(pid, 0)``, which still
    succeeds for a zombie. After we kill a supervisor child, pytest
    has not always waited on that Popen yet, so the zombie would look
    alive and teardown would stall.
    """
    if not pid_alive(pid):
        return False
    return not _is_zombie(pid)


def _is_zombie(pid: int) -> bool:
    if sys.platform.startswith("linux"):
        try:
            data = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        except OSError:
            return False
        rparen = data.rfind(")")
        if rparen < 0:
            return False
        fields = data[rparen + 2 :].split()
        return bool(fields) and fields[0] == "Z"
    if sys.platform == "darwin":
        return "Z" in _real_output(["ps", "-o", "stat=", "-p", str(pid)])
    return False


def _reap_child(pid: int) -> None:
    if os.name == "nt":
        return
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return
    except OSError:
        return


def _kill_tree(pid: int) -> None:
    if pid <= 1 or pid == os.getpid():
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            check=False,
        )
        _wait_gone(pid)
        return
    _signal_tree(pid, signal.SIGTERM)
    if _wait_gone(pid):
        _reap_child(pid)
        return
    kill_sig = getattr(signal, "SIGKILL", signal.SIGTERM)
    _signal_tree(pid, kill_sig)
    _wait_gone(pid)
    _reap_child(pid)


def _signal_tree(pid: int, sig: int) -> None:
    """Signal a tracked tree. Never ``killpg`` the test runner's group."""
    try:
        pgid = os.getpgid(pid)
        own_pgid = os.getpgid(0)
    except OSError:
        pgid = None
        own_pgid = None
    try:
        if pgid == pid and pgid != own_pgid:
            os.killpg(pid, sig)
            return
    except OSError:
        pass
    try:
        os.kill(pid, sig)
    except OSError:
        return


def _wait_gone(pid: int) -> bool:
    deadline = time.monotonic() + _STOP_GRACE_S
    while time.monotonic() < deadline:
        _reap_child(pid)
        if not _really_alive(pid):
            return True
        time.sleep(0.05)
    _reap_child(pid)
    return not _really_alive(pid)
