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


def _uv_bin() -> str:
    found = shutil.which("uv")
    assert found, "the unit suite runs under uv"
    return found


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
async def test_daemon_testserver_skill_children_are_reaped(tmp_path: Path):
    from switchbay import daemon

    ws = tmp_path / "ws"
    (ws / "wiki").mkdir(parents=True)
    (ws / "wiki" / "index.md").write_text("# cleanup\n", encoding="utf-8")
    app = daemon.build_app(ws)
    async with TestServer(app):
        # Startup launches CE / okstratr in background threads. Give a
        # spawn a chance to land so teardown has a real child to stop.
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if skill_process_cleanup.live_tracked_pids():
                break
            await asyncio.sleep(0.05)
    skill_process_cleanup.reap_tracked_skill_processes()
    assert skill_process_cleanup.live_tracked_pids() == []
    # Leave no skill server behind for later tests in this session.
    skill_process_cleanup.wait_for_starts()
    skill_process_cleanup.reap_tracked_skill_processes()
    assert skill_process_cleanup.live_tracked_pids() == []
