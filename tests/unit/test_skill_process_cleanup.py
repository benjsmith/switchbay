"""Unit suite cleanup must stop skill servers that hold the uv cache lock."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from aiohttp.test_utils import TestServer

_UNIT_DIR = str(Path(__file__).resolve().parent)
if _UNIT_DIR not in sys.path:
    sys.path.insert(0, _UNIT_DIR)

import skill_process_cleanup  # noqa: E402
from switchbay.preview_proc import pid_alive  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CHILD_PID_ENV = "SWITCHBAY_TEST_SKILL_PID_FILE"
_SKILL_MARKERS = ("viewer_server.py", "viewer.sh", "okstratr")


def _uv_bin() -> str:
    found = shutil.which("uv")
    assert found, "the unit suite runs under uv"
    return found


def _cmdline(pid: int) -> str:
    if sys.platform.startswith("linux"):
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            return ""
        return raw.replace(b"\x00", b" ").decode("utf-8", "replace")
    if sys.platform == "darwin":
        return skill_process_cleanup._real_output(
            ["ps", "-o", "command=", "-p", str(pid)]
        )
    return ""


def _is_skill_child(pid: int) -> bool:
    text = _cmdline(pid)
    if not text and os.name == "nt":
        return pid_alive(pid)
    return any(marker in text for marker in _SKILL_MARKERS)


def test_fake_popen_pid_is_not_tracked(monkeypatch):
    class FakeProc:
        pid = 99

        def poll(self):
            return None

    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_k: FakeProc())
    proc = subprocess.Popen(["uv", "run", "--no-project", "python3", "viewer_server.py"])
    assert proc.pid == 99
    assert 99 not in skill_process_cleanup._TRACKED
    skill_process_cleanup.reap_tracked_skill_processes()
    assert 99 not in skill_process_cleanup.live_tracked_pids()


def test_reap_leaves_unrelated_process_named_only_in_pid_files(
    tmp_path, monkeypatch
):
    home = tmp_path / "home"
    state = home / ".local" / "state" / "switchbay"
    state.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
    )
    try:
        (state / "okstratr.pid").write_text(f"{proc.pid}\n", encoding="utf-8")
        (state / "ce-viewer.pid").write_text(f"{proc.pid}\n", encoding="utf-8")
        skill_process_cleanup.reap_tracked_skill_processes()
        assert proc.poll() is None
        assert pid_alive(proc.pid)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_reap_stops_a_uv_run_child_and_releases_the_process():
    uv = _uv_bin()
    kwargs: dict = {}
    if os.name != "nt":
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(
        [uv, "run", "--no-project", "python", "-c", "import time; time.sleep(60)"],
        **kwargs,
    )
    skill_process_cleanup.track_pid(proc.pid)
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and proc.poll() is None:
            if skill_process_cleanup.live_tracked_pids() == [proc.pid]:
                break
            time.sleep(0.05)
        assert proc.poll() is None
        skill_process_cleanup.reap_tracked_skill_processes()
        proc.wait(timeout=5)
        assert proc.returncode is not None
        assert not pid_alive(proc.pid)
        assert skill_process_cleanup.live_tracked_pids() == []
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


@pytest.mark.asyncio
async def test_daemon_starts_a_skill_child(tmp_path: Path):
    """Fail unless the daemon actually starts a skill server.

    Leave that child running. Session-end cleanup is what stops it.
    """
    from switchbay import daemon

    ws = tmp_path / "ws"
    (ws / "wiki").mkdir(parents=True)
    (ws / "wiki" / "index.md").write_text("# cleanup\n", encoding="utf-8")
    app = daemon.build_app(ws)
    async with TestServer(app):
        deadline = time.monotonic() + 45
        started: list[int] = []
        while time.monotonic() < deadline:
            started = [
                pid
                for pid in skill_process_cleanup.live_tracked_pids()
                if _is_skill_child(pid)
            ]
            if started:
                break
            await asyncio.sleep(0.05)
        assert started, "daemon started no Curiosity Engine viewer or okstratr child"
        pid_file = os.environ.get(_CHILD_PID_ENV)
        if pid_file:
            Path(pid_file).write_text(
                f"{started[0]}\n{ws}\n",
                encoding="utf-8",
            )


def test_session_end_stops_daemon_skill_children(tmp_path: Path):
    """A nested pytest session must reap the daemon skill child it started."""
    pid_file = tmp_path / "skill.pid"
    env = os.environ.copy()
    env[_CHILD_PID_ENV] = str(pid_file)
    env.pop("XAI_API_KEY", None)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/unit/test_skill_process_cleanup.py::test_daemon_starts_a_skill_child",
            "-q",
        ],
        cwd=_REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert pid_file.is_file(), "daemon test did not record a skill child"
    recorded = pid_file.read_text(encoding="utf-8").splitlines()
    pid = int(recorded[0].strip())
    workspace = recorded[1].strip() if len(recorded) > 1 else ""
    assert pid > 1
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and pid_alive(pid):
        time.sleep(0.05)
    assert not pid_alive(pid), f"session-end cleanup left skill child {pid} running"
    leftovers = _skill_processes_for(workspace)
    assert leftovers == [], f"session-end cleanup left skill processes: {leftovers}"


def _skill_processes_for(workspace: str) -> list[str]:
    if os.name == "nt" or not workspace:
        return []
    found: list[str] = []
    proc = subprocess.run(
        ["ps", "-eo", "pid=,cmd="],
        capture_output=True,
        text=True,
        check=False,
    )
    for line in proc.stdout.splitlines():
        if workspace in line and any(marker in line for marker in _SKILL_MARKERS):
            found.append(line.strip())
    return found
