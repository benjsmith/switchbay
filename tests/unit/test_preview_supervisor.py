"""Preview server supervisor: lifecycle, scrubbed env, reaping, logs."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from switchbay import preview_supervisor as preview
from switchbay.preview_registry import load_registry, upsert_record
from switchbay.preview_supervisor import PreviewSupervisor, PreviewSupervisorError
from switchbay.preview_types import ServerState


HTTP_SERVER = r"""
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

port = int(os.environ["PORT"])
ready_delay = float(os.environ.get("READY_DELAY", "0"))
crash_after = float(os.environ.get("CRASH_AFTER", "0"))
dump_env = os.environ.get("DUMP_ENV_PATH", "")
child_pid_path = os.environ.get("CHILD_PID_PATH", "")
started = time.time()

if ready_delay:
    time.sleep(ready_delay)

if child_pid_path:
    import subprocess
    child = subprocess.Popen(
        [sys.executable, "-c",
         "import os,signal,sys,time\n"
         "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
         "open(sys.argv[1],'w').write(str(os.getpid()))\n"
         "time.sleep(60)\n",
         child_pid_path],
    )

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/env"):
            body = json.dumps(dict(os.environ)).encode()
        elif self.path.startswith("/base"):
            body = os.environ.get("SWITCHBAY_PREVIEW_BASE_PATH", "").encode()
        else:
            body = b"ok"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        sys.stdout.write("log:" + (fmt % args) + "\n")
        sys.stdout.flush()

_crash_armed = False

def _arm_crash():
    # Exit only after the first response is fully shut down. A timer
    # started at bind races Windows, where connect() to a closed port
    # can take the whole readiness timeout and miss the listen window.
    global _crash_armed
    if not crash_after or _crash_armed:
        return
    _crash_armed = True
    import threading
    def _die():
        time.sleep(crash_after)
        os._exit(9)
    threading.Thread(target=_die, daemon=True).start()

class Server(ThreadingHTTPServer):
    def process_request_thread(self, request, client_address):
        try:
            self.finish_request(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            self.shutdown_request(request)
        _arm_crash()

httpd = Server(("127.0.0.1", port), Handler)
print("listening", port, flush=True)
if dump_env:
    open(dump_env, "w", encoding="utf-8").write(json.dumps(dict(os.environ)))
httpd.serve_forever()
"""

SLEEPER = r"""
import sys, time
print("booting", flush=True)
time.sleep(float(sys.argv[1]) if len(sys.argv) > 1 else 30)
"""

EARLY_EXIT = r"""
import sys
print("boom-log", flush=True)
sys.exit(2)
"""

NOISY_SERVER = r"""
import os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

port = int(os.environ["PORT"])
for i in range(int(os.environ.get("NOISE_LINES", "50"))):
    sys.stdout.write(("n" * 80) + f" line-{i}\n")
sys.stdout.flush()

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, fmt, *args):
        sys.stdout.write(("z" * 80) + "\n")
        sys.stdout.flush()

ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
"""


def _python_argv(code: str, *extra: str) -> list[str]:
    return [sys.executable, "-c", code, *extra]


def _spec(**overrides):
    spec = {
        "id": "web",
        "argv": _python_argv(HTTP_SERVER),
        "ready_path": "/",
        "start_timeout_seconds": 8.0,
        "stop_grace_seconds": 1.0,
        "default": True,
    }
    spec.update(overrides)
    return spec


async def _wait_state(supervisor: PreviewSupervisor, ws: Path, server_id: str, state: str, timeout: float = 8.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = supervisor.status(ws, server_id)
        if last.state == state:
            return last
        await asyncio.sleep(0.05)
    raise AssertionError(f"wanted state {state}, last={last}")


def _pid_gone(pid: int) -> bool:
    return not preview.pid_alive(pid)


@pytest.fixture
async def supervisor():
    sup = PreviewSupervisor(
        idle_timeout_minutes=15,
        workspace_switch_grace_seconds=30,
        idle_check_interval_seconds=0.05,
        log_max_bytes=2 * 1024 * 1024,
    )
    try:
        yield sup
    finally:
        await sup.aclose()


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


async def test_lifecycle_start_stop_and_restart(supervisor: PreviewSupervisor, workspace: Path):
    started = await supervisor.start(workspace, _spec())
    assert started.state == preview.STATE_RUNNING
    assert started.port and started.port > 0
    assert started.pid
    assert started.url == f"http://127.0.0.1:{started.port}/"
    first_pid = started.pid

    registry = preview.servers_registry_path()
    assert registry.is_file()
    rows = json.loads(registry.read_text(encoding="utf-8"))["servers"]
    assert len(rows) == 1
    assert rows[0]["id"] == "web"
    assert rows[0]["pid"] == first_pid
    assert rows[0]["start_time"]
    assert rows[0]["port"] == started.port

    stopped = await supervisor.stop(workspace, "web")
    assert stopped.state == preview.STATE_STOPPED
    assert _pid_gone(first_pid)
    leftover = load_registry()
    assert leftover == []

    restarted_from_stop = await supervisor.start(workspace, _spec())
    assert restarted_from_stop.state == preview.STATE_RUNNING
    restarted = await supervisor.restart(workspace, "web")
    assert restarted.state == preview.STATE_RUNNING
    assert restarted.id == "web"
    assert restarted.pid != restarted_from_stop.pid
    await supervisor.stop(workspace, "web")
    assert supervisor.status(workspace, "web").state == preview.STATE_STOPPED


async def test_scrubbed_env_hides_daemon_secrets(
    supervisor: PreviewSupervisor, workspace: Path, monkeypatch, tmp_path: Path,
):
    monkeypatch.setenv("SWITCHBAY_TEST_SECRET", "topsecret")
    monkeypatch.setenv("XAI_API_KEY", "xai-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-secret")
    env_file = workspace / ".env.preview"
    env_file.write_text("FROM_FILE=file-value\nOVERRIDE_ME=from-file\n", encoding="utf-8")
    dump = tmp_path / "child-env.json"
    spec = _spec(
        env_files=[".env.preview"],
        env={"FROM_SPEC": "spec-value", "OVERRIDE_ME": "from-spec", "DUMP_ENV_PATH": str(dump)},
    )
    status = await supervisor.start(workspace, spec)
    assert status.state == preview.STATE_RUNNING
    # The dump path is outside the workspace on purpose: the child writes it,
    # the supervisor only needs the env key to be passed through.
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and not dump.is_file():
        await asyncio.sleep(0.05)
    assert dump.is_file()
    child_env = json.loads(dump.read_text(encoding="utf-8"))
    assert "SWITCHBAY_TEST_SECRET" not in child_env
    assert "XAI_API_KEY" not in child_env
    assert "ANTHROPIC_API_KEY" not in child_env
    assert child_env["FROM_FILE"] == "file-value"
    assert child_env["FROM_SPEC"] == "spec-value"
    assert child_env["OVERRIDE_ME"] == "from-spec"
    assert child_env["PORT"] == str(status.port)
    assert child_env["SWITCHBAY_PREVIEW_BASE_PATH"] == "/"
    built = preview.build_scrubbed_env(
        port=status.port or 0,
        base_path="/",
        workspace=workspace,
        env_files=[".env.preview"],
        extra_env={"FROM_SPEC": "spec-value"},
    )
    assert "SWITCHBAY_TEST_SECRET" not in built
    assert "PATH" in built or os.name == "nt"
    await supervisor.stop(workspace, "web")


async def test_env_file_outside_workspace_is_rejected(supervisor: PreviewSupervisor, workspace: Path, tmp_path: Path):
    outsider = tmp_path / "outside.env"
    outsider.write_text("LEAK=1\n", encoding="utf-8")
    with pytest.raises(PreviewSupervisorError, match="inside the workspace"):
        await supervisor.start(workspace, _spec(env_files=[str(outsider)]))


async def test_companion_base_path_and_argv_substitution(supervisor: PreviewSupervisor, workspace: Path):
    spec = _spec(
        id="game",
        default=False,
        argv=_python_argv(HTTP_SERVER) + ["--port", "{port}", "--base", "{base_path}"],
    )
    status = await supervisor.start(workspace, spec)
    assert status.state == preview.STATE_RUNNING
    assert status.base_path == "/_sb/game/"
    reader_port = status.port
    assert reader_port
    reader, writer = await asyncio.open_connection("127.0.0.1", reader_port)
    writer.write(b"GET /base HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
    await writer.drain()
    body = await reader.read()
    writer.close()
    await writer.wait_closed()
    assert b"/_sb/game/" in body
    await supervisor.stop(workspace, "game")


async def test_readiness_timeout_fails_with_log_tail(supervisor: PreviewSupervisor, workspace: Path):
    spec = _spec(
        argv=_python_argv(SLEEPER, "30"),
        start_timeout_seconds=0.4,
        stop_grace_seconds=0.5,
    )
    status = await supervisor.start(workspace, spec)
    assert status.state == preview.STATE_FAILED
    assert status.error and "timed out" in status.error
    assert status.log_tail and "booting" in status.log_tail
    if status.pid:
        assert _pid_gone(status.pid)


async def test_early_exit_fails_with_log_tail(supervisor: PreviewSupervisor, workspace: Path):
    spec = _spec(
        argv=_python_argv(EARLY_EXIT),
        start_timeout_seconds=3.0,
        stop_grace_seconds=0.5,
    )
    status = await supervisor.start(workspace, spec)
    assert status.state == preview.STATE_FAILED
    assert status.error and "exited early" in status.error
    assert status.log_tail and "boom-log" in status.log_tail


async def test_unexpected_crash_transitions_to_failed(supervisor: PreviewSupervisor, workspace: Path):
    spec = _spec(env={"CRASH_AFTER": "0.1"})
    status = await supervisor.start(workspace, spec)
    assert status.state == preview.STATE_RUNNING
    failed = await _wait_state(supervisor, workspace, "web", preview.STATE_FAILED, timeout=5)
    assert failed.error and "crashed" in failed.error
    restarted = await supervisor.restart(workspace, "web")
    assert restarted.state == preview.STATE_RUNNING
    await supervisor.stop(workspace, "web")


async def test_slow_registry_write_still_observes_crash_after_ready(
    supervisor: PreviewSupervisor, workspace: Path, monkeypatch,
):
    """A slow registry fsync must not turn a post-ready crash into an early exit."""
    def slow_upsert(record):
        time.sleep(1.0)
        upsert_record(record)

    monkeypatch.setattr(preview, "upsert_record", slow_upsert)
    spec = _spec(env={"CRASH_AFTER": "0.1"})
    status = await supervisor.start(workspace, spec)
    assert status.state == preview.STATE_RUNNING, status.error
    failed = await _wait_state(supervisor, workspace, "web", preview.STATE_FAILED, timeout=5)
    assert failed.error and "crashed" in failed.error
    assert "exited early" not in failed.error
    restarted = await supervisor.restart(workspace, "web")
    assert restarted.state == preview.STATE_RUNNING, restarted.error
    await supervisor.stop(workspace, "web")


async def test_process_group_shutdown_kills_grandchild(
    supervisor: PreviewSupervisor, workspace: Path, tmp_path: Path,
):
    marker = tmp_path / "grand.pid"
    spec = _spec(env={"CHILD_PID_PATH": str(marker)}, stop_grace_seconds=0.8)
    status = await supervisor.start(workspace, spec)
    assert status.state == preview.STATE_RUNNING
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline and not marker.is_file():
        await asyncio.sleep(0.05)
    assert marker.is_file()
    grand = int(marker.read_text(encoding="utf-8"))
    assert preview.pid_alive(grand)
    await supervisor.stop(workspace, "web")
    gone = False
    for _ in range(40):
        if _pid_gone(grand):
            gone = True
            break
        await asyncio.sleep(0.05)
    assert gone, "preview stop must reap grandchild processes"


async def test_reap_kills_matching_orphan_and_spares_reused_pid(workspace: Path):
    orphan = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        start_new_session=(os.name != "nt"),
        **(
            {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
            if os.name == "nt"
            else {}
        ),
    )
    reused = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        start_new_session=(os.name != "nt"),
        **(
            {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
            if os.name == "nt"
            else {}
        ),
    )
    try:
        start_time = None
        for _ in range(50):
            start_time = preview.get_process_start_time(orphan.pid)
            if start_time:
                break
            time.sleep(0.02)
        assert start_time
        reused_start = preview.get_process_start_time(reused.pid)
        assert reused_start
        path = preview.servers_registry_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({
                "servers": [
                    {
                        "workspace_key": str(workspace),
                        "id": "orphan",
                        "pid": orphan.pid,
                        "pgid": orphan.pid,
                        "start_time": start_time,
                        "port": 9,
                    },
                    {
                        "workspace_key": str(workspace),
                        "id": "reused",
                        "pid": reused.pid,
                        "pgid": reused.pid,
                        "start_time": "not-the-real-start-time",
                        "port": 10,
                    },
                ]
            }),
            encoding="utf-8",
        )
        sup = PreviewSupervisor()
        try:
            reaped = await sup.reap_orphaned_servers()
        finally:
            await sup.aclose()
        assert reaped == 1
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline and orphan.poll() is None:
            await asyncio.sleep(0.05)
        assert orphan.poll() is not None
        assert reused.poll() is None
        assert load_registry() == []
    finally:
        for proc in (orphan, reused):
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


async def test_workspace_switch_grace_stops_previous_and_cancels_on_return(
    workspace: Path, tmp_path: Path,
):
    other = tmp_path / "other"
    other.mkdir()
    grace = 1.2
    sup = PreviewSupervisor(workspace_switch_grace_seconds=grace)
    try:
        first = await sup.start(workspace, _spec())
        assert first.state == preview.STATE_RUNNING
        pid = first.pid
        sup.set_active_workspace(workspace)
        sup.set_active_workspace(other)
        await asyncio.sleep(0.3)
        assert sup.status(workspace, "web").state == preview.STATE_RUNNING
        sup.set_active_workspace(workspace)
        await asyncio.sleep(grace + 0.6)
        assert sup.status(workspace, "web").state == preview.STATE_RUNNING
        assert pid and preview.pid_alive(pid)

        sup.set_active_workspace(other)
        deadline = time.monotonic() + grace + 4
        while time.monotonic() < deadline:
            if sup.status(workspace, "web").state == preview.STATE_STOPPED:
                break
            await asyncio.sleep(0.05)
        assert sup.status(workspace, "web").state == preview.STATE_STOPPED
        assert pid and _pid_gone(pid)
    finally:
        await sup.aclose()


async def test_idle_timeout_stops_server_unless_touched_or_viewed(workspace: Path):
    idle_minutes = 0.04  # 2.4s
    sup = PreviewSupervisor(
        idle_timeout_minutes=idle_minutes,
        idle_check_interval_seconds=0.1,
    )
    try:
        status = await sup.start(workspace, _spec(id="idle"))
        assert status.state == preview.STATE_RUNNING
        pid = status.pid
        sup.add_viewer(workspace, "idle")
        await asyncio.sleep(idle_minutes * 60 + 0.8)
        assert sup.status(workspace, "idle").state == preview.STATE_RUNNING
        sup.remove_viewer(workspace, "idle")
        deadline = time.monotonic() + idle_minutes * 60 + 0.8
        while time.monotonic() < deadline:
            sup.touch_activity(workspace, "idle")
            await asyncio.sleep(0.2)
        assert sup.status(workspace, "idle").state == preview.STATE_RUNNING
        deadline = time.monotonic() + idle_minutes * 60 + 4
        while time.monotonic() < deadline:
            if sup.status(workspace, "idle").state == preview.STATE_STOPPED:
                break
            await asyncio.sleep(0.05)
        assert sup.status(workspace, "idle").state == preview.STATE_STOPPED
        assert pid and _pid_gone(pid)
    finally:
        await sup.aclose()


async def test_log_capture_rotation_and_tail(workspace: Path):
    sup = PreviewSupervisor(log_max_bytes=800, log_backup_count=1)
    try:
        spec = _spec(
            argv=_python_argv(NOISY_SERVER),
            env={"NOISE_LINES": "40"},
        )
        status = await sup.start(workspace, spec)
        assert status.state == preview.STATE_RUNNING
        log_path = preview.preview_log_path(workspace, "web")
        backup = log_path.with_name(log_path.name + ".1")
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline and not backup.is_file():
            await asyncio.sleep(0.05)
        assert log_path.is_file()
        assert backup.is_file()
        assert log_path.stat().st_size <= 800 + 200
        tail = preview.read_log_tail(workspace, "web", lines=5)
        assert tail
        assert len(tail.splitlines()) <= 5
        full_tail = preview.read_log_tail(workspace, "web", lines=200)
        assert "line-" in full_tail or "zzzz" in full_tail
        await sup.stop(workspace, "web")
    finally:
        await sup.aclose()


async def test_stop_all_stops_every_server(supervisor: PreviewSupervisor, workspace: Path, tmp_path: Path):
    other = tmp_path / "ws-b"
    other.mkdir()
    a = await supervisor.start(workspace, _spec(id="a"))
    b = await supervisor.start(other, _spec(id="b"))
    assert a.state == preview.STATE_RUNNING
    assert b.state == preview.STATE_RUNNING
    await supervisor.stop_all()
    assert supervisor.status(workspace, "a").state == preview.STATE_STOPPED
    assert supervisor.status(other, "b").state == preview.STATE_STOPPED
    assert a.pid and _pid_gone(a.pid)
    assert b.pid and _pid_gone(b.pid)


async def test_failed_restart_does_not_stick_in_starting(
    supervisor: PreviewSupervisor, workspace: Path,
):
    env_file = workspace / ".env.preview"
    env_file.write_text("FROM_FILE=1\n", encoding="utf-8")
    started = await supervisor.start(workspace, _spec(env_files=[".env.preview"]))
    assert started.state == ServerState.RUNNING
    env_file.unlink()
    with pytest.raises(PreviewSupervisorError, match="env file not found"):
        await supervisor.restart(workspace, "web")
    failed = supervisor.status(workspace, "web")
    assert failed.state == ServerState.FAILED
    assert failed.state != ServerState.STARTING
    env_file.write_text("FROM_FILE=1\n", encoding="utf-8")
    recovered = await supervisor.start(workspace, _spec(env_files=[".env.preview"]))
    assert recovered.state == ServerState.RUNNING
    await supervisor.stop(workspace, "web")


async def test_cancelled_start_reaps_child_and_leaves_starting(
    supervisor: PreviewSupervisor, workspace: Path,
):
    spec = _spec(
        env={"READY_DELAY": "8"},
        start_timeout_seconds=12.0,
        stop_grace_seconds=0.6,
    )
    task = asyncio.create_task(supervisor.start(workspace, spec))
    pid = None
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        rows = load_registry()
        if rows:
            pid = int(rows[0]["pid"])
            break
        await asyncio.sleep(0.05)
    assert pid
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    status = supervisor.status(workspace, "web")
    assert status.state != ServerState.STARTING
    assert status.state in {ServerState.STOPPED, ServerState.FAILED}
    gone = False
    for _ in range(40):
        if _pid_gone(pid):
            gone = True
            break
        await asyncio.sleep(0.05)
    assert gone
    assert load_registry() == []
    restarted = await supervisor.start(workspace, _spec())
    assert restarted.state == ServerState.RUNNING
    await supervisor.stop(workspace, "web")


async def test_reap_kills_surviving_group_after_leader_dies(workspace: Path, tmp_path: Path):
    if os.name == "nt":
        pytest.skip("POSIX process-group reaping")
    marker = tmp_path / "grand.pid"
    leader = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import os,signal,subprocess,sys,time\n"
            "child = subprocess.Popen([sys.executable, '-c',\n"
            " 'import os,signal,sys,time\\n'\n"
            " 'signal.signal(signal.SIGTERM, signal.SIG_IGN)\\n'\n"
            " 'open(sys.argv[1],\"w\").write(str(os.getpid()))\\n'\n"
            " 'time.sleep(60)\\n', sys.argv[1]])\n"
            "time.sleep(60)\n",
            str(marker),
        ],
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline and not marker.is_file():
            await asyncio.sleep(0.05)
        assert marker.is_file()
        grand = int(marker.read_text(encoding="utf-8"))
        start_time = preview.get_process_start_time(leader.pid)
        assert start_time
        path = preview.servers_registry_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({
                "servers": [{
                    "workspace_key": str(workspace),
                    "id": "orphan",
                    "pid": leader.pid,
                    "pgid": leader.pid,
                    "start_time": start_time,
                    "port": 9,
                }]
            }),
            encoding="utf-8",
        )
        os.kill(leader.pid, signal.SIGKILL)
        leader.wait(timeout=5)
        assert preview.pid_alive(grand)
        sup = PreviewSupervisor()
        try:
            reaped = await sup.reap_orphaned_servers()
        finally:
            await sup.aclose()
        assert reaped == 1
        gone = False
        for _ in range(60):
            if _pid_gone(grand):
                gone = True
                break
            await asyncio.sleep(0.05)
        assert gone, "dead leader with a live process group must still be reaped"
        assert load_registry() == []
    finally:
        if leader.poll() is None:
            leader.kill()
            leader.wait(timeout=5)
        if marker.is_file():
            grand = int(marker.read_text(encoding="utf-8"))
            if preview.pid_alive(grand):
                try:
                    os.kill(grand, signal.SIGKILL)
                except OSError:
                    pass


async def test_stop_all_aborts_in_flight_start(workspace: Path):
    sup = PreviewSupervisor()
    spec = _spec(
        argv=_python_argv(SLEEPER, "30"),
        start_timeout_seconds=8.0,
        stop_grace_seconds=0.5,
    )
    task = asyncio.create_task(sup.start(workspace, spec))
    pid = None
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        rows = load_registry()
        if rows:
            pid = int(rows[0]["pid"])
            break
        await asyncio.sleep(0.05)
    assert pid
    started = time.monotonic()
    await sup.stop_all()
    elapsed = time.monotonic() - started
    assert elapsed < 3.0, f"stop_all waited {elapsed:.2f}s on an in-flight start"
    result = await task
    assert result.state in {ServerState.STOPPED, ServerState.FAILED}
    assert _pid_gone(pid)
    await sup.aclose()


async def test_cancelled_waiting_start_does_not_stop_owner(
    supervisor: PreviewSupervisor, workspace: Path,
):
    spec = _spec(
        env={"READY_DELAY": "1.2"},
        start_timeout_seconds=8.0,
        stop_grace_seconds=0.6,
    )
    owner = asyncio.create_task(supervisor.start(workspace, spec))
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline and supervisor.status(workspace, "web").state != ServerState.STARTING:
        await asyncio.sleep(0.05)
    assert supervisor.status(workspace, "web").state == ServerState.STARTING
    waiter = asyncio.create_task(supervisor.start(workspace, spec))
    await asyncio.sleep(0.1)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    started = await owner
    assert started.state == ServerState.RUNNING
    pid = started.pid
    await asyncio.sleep(0.4)
    status = supervisor.status(workspace, "web")
    assert status.state == ServerState.RUNNING
    assert pid and preview.pid_alive(pid)
    await supervisor.stop(workspace, "web")


async def test_concurrent_start_does_not_clear_stop_abort(workspace: Path):
    sup = PreviewSupervisor()
    spec = _spec(
        argv=_python_argv(SLEEPER, "30"),
        start_timeout_seconds=8.0,
        stop_grace_seconds=0.5,
    )
    starter = asyncio.create_task(sup.start(workspace, spec))
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline and not load_registry():
        await asyncio.sleep(0.05)
    assert load_registry()
    stopper = asyncio.create_task(sup.stop(workspace, "web"))
    await asyncio.sleep(0.05)
    waiter = asyncio.create_task(sup.start(workspace, spec))
    started = time.monotonic()
    stopped = await stopper
    elapsed = time.monotonic() - started
    assert elapsed < 3.0, f"stop waited {elapsed:.2f}s after a concurrent start"
    assert stopped.state == ServerState.STOPPED
    starter_result = await starter
    assert starter_result.state in {ServerState.STOPPED, ServerState.FAILED, ServerState.RUNNING}
    if not waiter.done():
        waiter.cancel()
        try:
            await waiter
        except (asyncio.CancelledError, PreviewSupervisorError):
            pass
    else:
        try:
            await waiter
        except (PreviewSupervisorError, asyncio.CancelledError):
            pass
    await sup.aclose()


async def test_env_files_cannot_override_supervisor_port(
    supervisor: PreviewSupervisor, workspace: Path, tmp_path: Path,
):
    (workspace / ".env.preview").write_text(
        "PORT=1\nSWITCHBAY_PREVIEW_BASE_PATH=/hijack/\n",
        encoding="utf-8",
    )
    dump = tmp_path / "child-env.json"
    status = await supervisor.start(
        workspace,
        _spec(env_files=[".env.preview"], env={"DUMP_ENV_PATH": str(dump), "PORT": "2"}),
    )
    assert status.state == ServerState.RUNNING
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and not dump.is_file():
        await asyncio.sleep(0.05)
    child_env = json.loads(dump.read_text(encoding="utf-8"))
    assert child_env["PORT"] == str(status.port)
    assert child_env["PORT"] != "1"
    assert child_env["SWITCHBAY_PREVIEW_BASE_PATH"] == "/"
    await supervisor.stop(workspace, "web")


async def test_stop_kills_sigterm_ignoring_grandchild_after_stop(
    supervisor: PreviewSupervisor, workspace: Path, tmp_path: Path,
):
    marker = tmp_path / "reap-grand.pid"
    spec = _spec(env={"CHILD_PID_PATH": str(marker)}, stop_grace_seconds=0.8)
    status = await supervisor.start(workspace, spec)
    assert status.state == ServerState.RUNNING
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline and not marker.is_file():
        await asyncio.sleep(0.05)
    grand = int(marker.read_text(encoding="utf-8"))
    await supervisor.stop(workspace, "web")
    gone = False
    for _ in range(40):
        if _pid_gone(grand):
            gone = True
            break
        await asyncio.sleep(0.05)
    assert gone
