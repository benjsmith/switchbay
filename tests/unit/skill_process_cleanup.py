"""Stop core-skill processes that the unit suite starts.

The daemon leaves the Curiosity Engine viewer and okstratr running on
shutdown so a restart can re-attach. Unit tests start those same
servers through ``daemon.build_app`` and workspace hydrate, then the
pytest process exits. A leftover ``uv run`` viewer holds the uv cache
lock, so the CI post-job ``uv cache prune`` waits five minutes and
exits 2.

Track the PIDs those supervisors spawn and kill the process trees when
the session finishes, before ``uv cache prune`` runs.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from switchbay.preview_proc import get_process_start_time, pid_alive

_TRACKED: dict[int, str | None] = {}
_STOP_GRACE_S = 5.0
_START_WAIT_S = 15.0
_IN_FLIGHT = 0
_IN_FLIGHT_LOCK = threading.Lock()


def track_pid(pid: int) -> None:
    """Remember a supervisor child so teardown can stop it."""
    if not isinstance(pid, int) or pid <= 0:
        return
    _TRACKED[pid] = get_process_start_time(pid)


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
    for pid, started in list(_TRACKED.items()):
        if _same_process(pid, started):
            live.append(pid)
    return live


def reap_tracked_skill_processes() -> None:
    """Kill every tracked skill process tree and drop dead entries."""
    _reap_once()
    # start() runs in a daemon background thread. Killing the child
    # makes that thread return; wait so the next test does not inherit
    # a late pid/workspace write.
    wait_for_starts()
    _reap_once()


def _reap_once() -> None:
    _collect_supervisor_pid_files()
    for pid, started in list(_TRACKED.items()):
        if _same_process(pid, started):
            _kill_tree(pid)
        _reap_child(pid)
        if not _same_process(pid, started):
            _TRACKED.pop(pid, None)


def _collect_supervisor_pid_files() -> None:
    """Pick up a spawn whose ``start()`` call has not returned yet."""
    from switchbay import ce_viewer_supervisor, okstratr_supervisor

    for read_pid in (
        ce_viewer_supervisor._read_pid,
        okstratr_supervisor._read_pid,
    ):
        try:
            pid = read_pid()
        except Exception:  # noqa: BLE001
            pid = None
        if pid:
            track_pid(pid)


def _same_process(pid: int, started: str | None) -> bool:
    if not _really_alive(pid):
        return False
    if started is None:
        return True
    now = get_process_start_time(pid)
    return now is None or now == started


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
        try:
            out = subprocess.check_output(
                ["ps", "-o", "stat=", "-p", str(pid)],
                text=True,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.CalledProcessError):
            return False
        return "Z" in out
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
    try:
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
