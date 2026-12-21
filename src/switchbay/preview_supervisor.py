"""Supervise workspace preview servers for the Switchbay daemon.

Each declared preview server is a child process bound to loopback. This
module owns spawn, readiness, crash detection, stop/restart, workspace
switch grace, idle timeout, and crash-safe orphan reaping.

Invariants
----------
* A spawned server never inherits the daemon environment.
* POSIX children run in their own session (``pgid == pid``). Stop signals
  the whole group: SIGTERM, grace, then SIGKILL only if the group remains.
* Windows children use ``CREATE_NEW_PROCESS_GROUP``, a kill-on-close Job
  Object when available, and ``taskkill /T /F`` as the tree fallback.
* ``servers.json`` records ``pid`` + OS ``start_time``. Reaping kills a
  matching live leader, or a POSIX group that survived a dead leader.
* Every background task and log handle is cancelled/closed on stop.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .preview_env import (
    allocate_loopback_port, build_scrubbed_env, contained_path,
    parse_env_file, substitute_argv,
)
from .preview_live import LiveServer, ProcessRuntime, http_ready
from .preview_logs import RotatingLog, preview_log_path, read_log_tail
from .preview_proc import (
    assign_windows_job, get_process_start_time, pid_alive, popen_kwargs,
    record_matches_live_tree, terminate_process_tree,
)
from .preview_registry import (
    load_registry, parse_record, remove_record, servers_registry_path,
    upsert_record, write_registry,
)
from .preview_types import (
    DEFAULT_IDLE_TIMEOUT_MINUTES, DEFAULT_LOG_BACKUP_COUNT, DEFAULT_LOG_MAX_BYTES,
    DEFAULT_STOP_GRACE_S, DEFAULT_WORKSPACE_GRACE_S, STATE_FAILED, STATE_RUNNING,
    STATE_STARTING, STATE_STOPPED, STATE_STOPPING, PreviewServerSpec,
    PreviewSupervisorError, ServerState, ServerStatus, preview_base_path,
    require_positive_number, validate_ready_path, validate_server_id,
    workspace_key_for,
)

log = logging.getLogger("switchbay.preview_supervisor")

READY_POLL_INTERVAL_S = 0.05
IDLE_CHECK_INTERVAL_S = 5.0
_IS_WINDOWS = os.name == "nt"

class PreviewSupervisor:
    """Async supervisor for workspace preview servers."""

    def __init__(
        self,
        *,
        idle_timeout_minutes: float = DEFAULT_IDLE_TIMEOUT_MINUTES,
        workspace_switch_grace_seconds: float = DEFAULT_WORKSPACE_GRACE_S,
        idle_check_interval_seconds: float = IDLE_CHECK_INTERVAL_S,
        log_max_bytes: int = DEFAULT_LOG_MAX_BYTES,
        log_backup_count: int = DEFAULT_LOG_BACKUP_COUNT,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.idle_timeout_minutes = require_positive_number(
            "idle_timeout_minutes", idle_timeout_minutes,
        )
        self.workspace_switch_grace_seconds = require_positive_number(
            "workspace_switch_grace_seconds",
            workspace_switch_grace_seconds,
            allow_zero=True,
        )
        self.idle_check_interval_seconds = require_positive_number(
            "idle_check_interval_seconds", idle_check_interval_seconds,
        )
        self.log_max_bytes = int(require_positive_number("log_max_bytes", log_max_bytes))
        self.log_backup_count = int(log_backup_count)
        if self.log_backup_count < 0:
            raise PreviewSupervisorError("log_backup_count must be >= 0")
        self._clock = clock or time.monotonic
        self._servers: dict[tuple[str, str], LiveServer] = {}
        self._active_workspace: str | None = None
        self._grace_tasks: dict[str, asyncio.Task[None]] = {}
        self._idle_task: asyncio.Task[None] | None = None
        self._registry_lock = asyncio.Lock()
        self._closed = False
        self._suppress_stop_audit: set[tuple[str, str]] = set()

    def suppress_stop_audit(self, workspace: Path | str, server_id: str) -> None:
        """Skip the next supervisor ``stopped`` row for this server."""
        self._suppress_stop_audit.add(
            (workspace_key_for(workspace), validate_server_id(server_id)),
        )

    def clear_stop_audit_suppression(self, workspace: Path | str, server_id: str) -> None:
        self._suppress_stop_audit.discard(
            (workspace_key_for(workspace), validate_server_id(server_id)),
        )

    def status(self, workspace: Path | str, server_id: str) -> ServerStatus:
        key = workspace_key_for(workspace)
        sid = validate_server_id(server_id)
        live = self._servers.get((key, sid))
        if live is None:
            return ServerStatus(id=sid, workspace_key=key, state=ServerState.STOPPED)
        return self._snapshot(live)

    def list_status(self, workspace: Path | str | None = None) -> list[ServerStatus]:
        wanted = workspace_key_for(workspace) if workspace is not None else None
        return [
            self._snapshot(live)
            for (key, _sid), live in self._servers.items()
            if wanted is None or key == wanted
        ]

    async def start(
        self,
        workspace: Path | str,
        spec: PreviewServerSpec | Mapping[str, Any],
    ) -> ServerStatus:
        """Start ``spec`` for ``workspace``. Idempotent when already running."""
        self._ensure_open()
        parsed = self._parse_spec(spec)
        ws = Path(workspace).expanduser()
        try:
            ws = ws.resolve()
        except OSError:
            pass
        key = workspace_key_for(ws)
        live = self._servers.get((key, parsed.id))
        if live is None:
            live = LiveServer(spec=parsed, workspace=ws, workspace_key=key)
            self._servers[(key, parsed.id)] = live
        owned = False
        try:
            async with live.lock:
                owned = True
                live.start_abort.clear()
                live.spec = parsed
                runtime = live.runtime
                if (
                    live.state == ServerState.RUNNING
                    and runtime is not None
                    and runtime.proc.returncode is None
                ):
                    return self._snapshot(live)
                if live.state in {ServerState.STARTING, ServerState.STOPPING}:
                    raise PreviewSupervisorError(
                        f"preview server {parsed.id} is {live.state.value}"
                    )
                await self._start_locked(live)
                return self._snapshot(live)
        except asyncio.CancelledError:
            if owned:
                await asyncio.shield(
                    self._cleanup_after_interrupt(
                        live, failed=False, error="start cancelled",
                    )
                )
            raise
        except Exception as exc:
            if owned and live.state == ServerState.STARTING:
                await self._cleanup_after_interrupt(live, failed=True, error=str(exc))
            raise

    async def stop(self, workspace: Path | str, server_id: str) -> ServerStatus:
        """Stop one server and drop its crash-safe registry record."""
        key = workspace_key_for(workspace)
        sid = validate_server_id(server_id)
        live = self._servers.get((key, sid))
        if live is None:
            return ServerStatus(id=sid, workspace_key=key, state=ServerState.STOPPED)
        live.start_abort.set()
        async with live.lock:
            await self._stop_locked(live, failed=False, error=None)
            return self._snapshot(live)

    async def restart(self, workspace: Path | str, server_id: str) -> ServerStatus:
        """Stop then start, keeping the same server id."""
        key = workspace_key_for(workspace)
        sid = validate_server_id(server_id)
        live = self._servers.get((key, sid))
        if live is None:
            raise PreviewSupervisorError(f"preview server {sid} is not registered")
        owned = False
        try:
            async with live.lock:
                owned = True
                live.start_abort.clear()
                spec = live.spec
                await self._stop_locked(live, failed=False, error=None)
                live.spec = spec
                await self._start_locked(live)
                return self._snapshot(live)
        except asyncio.CancelledError:
            if owned:
                await asyncio.shield(
                    self._cleanup_after_interrupt(
                        live, failed=False, error="restart cancelled",
                    )
                )
            raise
        except Exception as exc:
            if owned and live.state == ServerState.STARTING:
                await self._cleanup_after_interrupt(live, failed=True, error=str(exc))
            raise

    async def stop_all(self) -> None:
        """Stop every supervised server. Used on daemon shutdown."""
        await self._cancel_grace_tasks()
        lives = list(self._servers.values())
        for live in lives:
            live.start_abort.set()
        for live in lives:
            async with live.lock:
                await self._stop_locked(live, failed=False, error=None)
        await self._stop_idle_reaper()

    async def reap_orphaned_servers(self) -> int:
        """Kill leftover preview trees from a previous daemon, then clear records."""
        async with self._registry_lock:
            rows = load_registry()
            reaped = 0
            owned = {
                (live.pid, live.start_time)
                for live in self._servers.values()
                if live.pid and live.start_time
            }
            for row in rows:
                parsed = parse_record(row)
                if parsed is None:
                    continue
                pid, pgid, start_time = parsed
                if (pid, start_time) in owned:
                    continue
                if not record_matches_live_tree(pid=pid, pgid=pgid, start_time=start_time):
                    continue
                await terminate_process_tree(
                    pid=pid, pgid=pgid, grace_seconds=DEFAULT_STOP_GRACE_S,
                )
                reaped += 1
            remaining = []
            for row in rows:
                parsed = parse_record(row)
                if parsed is not None and (parsed[0], parsed[2]) in owned:
                    remaining.append(row)
            write_registry(remaining)
            if reaped:
                log.info("reaped %d orphaned preview server(s)", reaped)
            return reaped

    def set_active_workspace(self, workspace_key: str | Path) -> None:
        """Mark the focused workspace; stop the previous one after a grace period."""
        self._ensure_open()
        key = workspace_key_for(workspace_key)
        previous = self._active_workspace
        self._active_workspace = key
        pending = self._grace_tasks.pop(key, None)
        if pending is not None:
            pending.cancel()
        if previous and previous != key:
            self._schedule_workspace_stop(previous)

    def touch_activity(self, workspace: Path | str, server_id: str) -> None:
        live = self._servers.get(
            (workspace_key_for(workspace), validate_server_id(server_id))
        )
        if live is not None:
            live.last_activity = self._clock()

    def add_viewer(self, workspace: Path | str, server_id: str) -> int:
        live = self._require_live(workspace, server_id)
        live.viewers += 1
        live.last_activity = self._clock()
        return live.viewers

    def remove_viewer(self, workspace: Path | str, server_id: str) -> int:
        live = self._servers.get(
            (workspace_key_for(workspace), validate_server_id(server_id))
        )
        if live is None:
            return 0
        live.viewers = max(0, live.viewers - 1)
        if live.viewers == 0:
            live.last_activity = self._clock()
        return live.viewers

    def viewer_count(self, workspace: Path | str, server_id: str) -> int:
        live = self._servers.get(
            (workspace_key_for(workspace), validate_server_id(server_id))
        )
        return 0 if live is None else live.viewers

    async def aclose(self) -> None:
        if self._closed:
            return
        await self.stop_all()
        self._closed = True

    def _parse_spec(
        self, spec: PreviewServerSpec | Mapping[str, Any],
    ) -> PreviewServerSpec:
        parsed = (
            spec if isinstance(spec, PreviewServerSpec)
            else PreviewServerSpec.from_mapping(spec)
        )
        validate_server_id(parsed.id)
        validate_ready_path(parsed.ready_path)
        require_positive_number("start_timeout_seconds", parsed.start_timeout_seconds)
        require_positive_number(
            "stop_grace_seconds", parsed.stop_grace_seconds, allow_zero=True,
        )
        if not parsed.argv:
            raise PreviewSupervisorError("preview server argv is empty")
        return parsed

    def _ensure_open(self) -> None:
        if self._closed:
            raise PreviewSupervisorError("preview supervisor is closed")

    def _require_live(self, workspace: Path | str, server_id: str) -> LiveServer:
        live = self._servers.get(
            (workspace_key_for(workspace), validate_server_id(server_id))
        )
        if live is None:
            raise PreviewSupervisorError(
                f"preview server {server_id} is not registered"
            )
        return live

    def _snapshot(self, live: LiveServer) -> ServerStatus:
        url = None
        if live.port is not None:
            url = f"http://127.0.0.1:{live.port}{live.base_path}"
        runtime = live.runtime
        return ServerStatus(
            id=live.spec.id,
            workspace_key=live.workspace_key,
            state=live.state,
            port=live.port,
            base_path=live.base_path,
            pid=None if runtime is None else runtime.pid,
            pgid=None if runtime is None else runtime.pgid,
            url=url,
            error=live.error,
            log_tail=live.log_tail,
            viewers=live.viewers,
            default=live.spec.default,
        )

    async def _cleanup_after_interrupt(
        self, live: LiveServer, *, failed: bool, error: str,
    ) -> None:
        async with live.lock:
            if live.state in {ServerState.STARTING, ServerState.STOPPING} or live.runtime:
                await self._stop_locked(
                    live,
                    failed=failed,
                    error=error,
                    log_tail=read_log_tail(live.workspace, live.spec.id),
                )

    def _prepare_spawn(
        self, live: LiveServer,
    ) -> tuple[list[str], Path, dict[str, str], RotatingLog]:
        spec = live.spec
        live.base_path = preview_base_path(spec.id, default=spec.default)
        live.port = allocate_loopback_port()
        argv = substitute_argv(spec.argv, port=live.port, base_path=live.base_path)
        cwd = live.workspace
        if spec.cwd:
            cwd = contained_path(live.workspace, spec.cwd)
            if not cwd.is_dir():
                raise PreviewSupervisorError(f"cwd is not a directory: {spec.cwd}")
        env = build_scrubbed_env(
            port=live.port,
            base_path=live.base_path,
            workspace=live.workspace,
            env_files=spec.env_files,
            extra_env=spec.env_map(),
        )
        writer = RotatingLog(
            preview_log_path(live.workspace, spec.id),
            max_bytes=self.log_max_bytes,
            backup_count=self.log_backup_count,
        )
        return argv, cwd, env, writer

    async def _spawn_and_register(
        self,
        live: LiveServer,
        argv: list[str],
        cwd: Path,
        env: dict[str, str],
        writer: RotatingLog,
    ) -> ProcessRuntime:
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(cwd),
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                **popen_kwargs(),
            )
        except OSError as exc:
            writer.close()
            raise PreviewSupervisorError(f"failed to spawn preview server: {exc}") from exc
        pid = proc.pid or 0
        pgid = pid
        if not _IS_WINDOWS and pid:
            try:
                pgid = os.getpgid(pid)
            except OSError:
                pgid = pid
        runtime = ProcessRuntime(
            proc=proc,
            pid=pid,
            pgid=pgid,
            start_time=None,
            job_handle=assign_windows_job(pid),
            log_writer=writer,
        )
        live.runtime = runtime
        for _ in range(20):
            runtime.start_time = get_process_start_time(pid)
            if runtime.start_time:
                break
            await asyncio.sleep(0.01)
        runtime.pump_task = asyncio.create_task(
            self._pump_logs(live), name=f"preview-log-{live.spec.id}",
        )
        # The registry write fsyncs. On Windows that can outlast a server
        # that crashes shortly after listen. Probe readiness while it runs;
        # _finish_persist joins the write before any record is removed.
        runtime.persist_task = asyncio.create_task(
            self._persist_record(live),
            name=f"preview-registry-{live.spec.id}",
        )
        return runtime

    async def _persist_record(self, live: LiveServer) -> None:
        # Read when the task runs, not when it was scheduled. stop may
        # already have cleared runtime, and start_time is filled only
        # just before this task is created.
        runtime = live.runtime
        if runtime is None:
            return
        record = {
            "workspace_key": live.workspace_key,
            "id": live.spec.id,
            "pid": runtime.pid,
            "pgid": runtime.pgid,
            "start_time": runtime.start_time,
            "port": live.port,
        }
        async with self._registry_lock:
            await asyncio.to_thread(upsert_record, record)

    async def _finish_persist(self, live: LiveServer) -> None:
        """Join the registry write. A cancel waits for it, then re-raises."""
        runtime = live.runtime
        if runtime is None or runtime.persist_task is None:
            return
        task = runtime.persist_task
        runtime.persist_task = None
        me = asyncio.current_task()
        cancelled = 0
        while not task.done():
            if me is not None:
                while me.cancelling():
                    me.uncancel()
                    cancelled += 1
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled += 1
        error = None if task.cancelled() else task.exception()
        if error is not None and not cancelled:
            raise error
        if error is not None:
            log.error("preview registry write failed during cancellation: %s", error)
        if cancelled:
            raise asyncio.CancelledError

    async def _start_locked(self, live: LiveServer) -> None:
        live.state = ServerState.STARTING
        live.error = None
        live.log_tail = None
        argv, cwd, env, writer = self._prepare_spawn(live)
        runtime = await self._spawn_and_register(live, argv, cwd, env, writer)
        try:
            ready = await self._wait_until_ready(live)
        finally:
            await self._finish_persist(live)
        if live.start_abort.is_set():
            await self._stop_locked(live, failed=False, error=None)
            return
        if not ready:
            tail = read_log_tail(live.workspace, live.spec.id)
            reason = live.error or "preview server failed to become ready"
            await self._stop_locked(live, failed=True, error=reason, log_tail=tail)
            return
        live.state = ServerState.RUNNING
        live.last_activity = self._clock()
        runtime.watch_task = asyncio.create_task(
            self._watch_exit(live), name=f"preview-watch-{live.spec.id}",
        )
        self._ensure_idle_reaper()

    async def _wait_until_ready(self, live: LiveServer) -> bool:
        spec = live.spec
        timeout = spec.start_timeout_seconds
        deadline = time.monotonic() + timeout
        runtime = live.runtime
        while time.monotonic() < deadline:
            if live.start_abort.is_set():
                live.error = "start aborted"
                return False
            if runtime is not None and runtime.proc.returncode is not None:
                live.error = (
                    f"preview server exited early with code {runtime.proc.returncode}"
                )
                return False
            if live.port is not None and await http_ready(
                live.port, spec.ready_path, spec.ready_predicate,
            ):
                return True
            await asyncio.sleep(READY_POLL_INTERVAL_S)
        live.error = f"preview server readiness timed out after {timeout:.1f}s"
        return False

    async def _stop_locked(
        self,
        live: LiveServer,
        *,
        failed: bool,
        error: str | None,
        log_tail: str | None = None,
    ) -> None:
        await self._finish_persist(live)
        if live.state == ServerState.STOPPED and live.runtime is None:
            if failed:
                live.state = ServerState.FAILED
                live.error = error
                live.log_tail = log_tail
            return
        self._audit_stopped(live)
        live.state = ServerState.STOPPING
        await self._release_runtime(live)
        live.viewers = 0
        async with self._registry_lock:
            remove_record(live.workspace_key, live.spec.id)
        if failed:
            live.state = ServerState.FAILED
            live.error = error
            live.log_tail = (
                log_tail if log_tail is not None
                else read_log_tail(live.workspace, live.spec.id)
            )
            return
        live.state = ServerState.STOPPED
        live.error = None
        live.log_tail = None
        live.port = None

    async def _release_runtime(self, live: LiveServer) -> None:
        runtime = live.runtime
        live.runtime = None
        if runtime is None:
            return
        watch = runtime.watch_task
        runtime.watch_task = None
        if watch is not None and watch is not asyncio.current_task():
            watch.cancel()
            try:
                await watch
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        if runtime.pid:
            await terminate_process_tree(
                pid=runtime.pid,
                pgid=runtime.pgid,
                grace_seconds=live.spec.stop_grace_seconds,
                proc=runtime.proc,
                job_handle=runtime.job_handle,
            )
        pump = runtime.pump_task
        runtime.pump_task = None
        if pump is not None:
            try:
                await asyncio.wait_for(pump, timeout=1.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pump.cancel()
                try:
                    await pump
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
        runtime.log_writer.close()

    async def _pump_logs(self, live: LiveServer) -> None:
        runtime = live.runtime
        if runtime is None or runtime.proc.stdout is None:
            return
        try:
            while True:
                chunk = await runtime.proc.stdout.read(4096)
                if not chunk:
                    break
                runtime.log_writer.write(chunk)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("preview log pump failed for %s", live.spec.id)

    async def _watch_exit(self, live: LiveServer) -> None:
        runtime = live.runtime
        if runtime is None:
            return
        try:
            code = await runtime.proc.wait()
        except asyncio.CancelledError:
            raise
        async with live.lock:
            if live.state != ServerState.RUNNING:
                return
            live.error = f"preview server crashed with code {code}"
            live.log_tail = read_log_tail(live.workspace, live.spec.id)
            self._audit_stopped(live)
            if live.runtime is not None:
                live.runtime.watch_task = None
            await self._finish_persist(live)
            await self._release_runtime(live)
            live.viewers = 0
            async with self._registry_lock:
                remove_record(live.workspace_key, live.spec.id)
            live.state = ServerState.FAILED

    def _schedule_workspace_stop(self, workspace_key: str) -> None:
        existing = self._grace_tasks.pop(workspace_key, None)
        if existing is not None:
            existing.cancel()
        self._grace_tasks[workspace_key] = asyncio.create_task(
            self._stop_workspace_after_grace(workspace_key),
            name=f"preview-grace-{workspace_key}",
        )

    async def _stop_workspace_after_grace(self, workspace_key: str) -> None:
        try:
            await asyncio.sleep(max(0.0, self.workspace_switch_grace_seconds))
        except asyncio.CancelledError:
            return
        if self._active_workspace == workspace_key:
            return
        for (key, _sid), live in list(self._servers.items()):
            if key != workspace_key:
                continue
            live.start_abort.set()
            async with live.lock:
                if live.state in {
                    ServerState.RUNNING, ServerState.STARTING, ServerState.FAILED,
                }:
                    await self._stop_locked(live, failed=False, error=None)
        self._grace_tasks.pop(workspace_key, None)

    def _audit_stopped(self, live: LiveServer) -> None:
        key = (live.workspace_key, live.spec.id)
        if key in self._suppress_stop_audit:
            return
        entry = {
            "id": live.spec.id,
            "command": list(live.spec.argv),
            "cwd": live.spec.cwd or ".",
            "env": live.spec.env_map(),
            "env_files": list(live.spec.env_files),
        }
        try:
            from . import preview_manifest
            loaded = preview_manifest.load_preview_manifest(live.workspace)
            for row in loaded.servers:
                if row.get("id") == live.spec.id:
                    entry = row
                    break
        except Exception:  # noqa: BLE001 — fall back to the supervised spec
            log.info("preview stop audit could not reload manifest for %s", live.spec.id)
        try:
            from . import preview_audit
            preview_audit.record_server_event(
                live.workspace, entry, "stopped", actor="local",
            )
        except Exception:  # noqa: BLE001 — a stop must still proceed
            log.exception(
                "preview stop audit failed for %s (%s)",
                live.spec.id, live.workspace_key,
            )

    def _ensure_idle_reaper(self) -> None:
        if self._idle_task is not None and not self._idle_task.done():
            return
        self._idle_task = asyncio.create_task(
            self._idle_reaper_loop(), name="preview-idle-reaper",
        )

    async def _stop_idle_reaper(self) -> None:
        task = self._idle_task
        self._idle_task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            log.exception("preview idle reaper shutdown failed")

    async def _idle_reaper_loop(self) -> None:
        timeout_s = self.idle_timeout_minutes * 60.0
        interval = self.idle_check_interval_seconds
        while True:
            try:
                await asyncio.sleep(interval)
                now = self._clock()
                idle = [
                    live for live in list(self._servers.values())
                    if live.state == ServerState.RUNNING
                    and live.viewers == 0
                    and now - live.last_activity >= timeout_s
                ]
                for live in idle:
                    async with live.lock:
                        if (
                            live.state != ServerState.RUNNING
                            or live.viewers > 0
                            or self._clock() - live.last_activity < timeout_s
                        ):
                            continue
                        log.info(
                            "stopping idle preview server %s (%s)",
                            live.spec.id, live.workspace_key,
                        )
                        await self._stop_locked(live, failed=False, error=None)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("preview idle reaper iteration failed")

    async def _cancel_grace_tasks(self) -> None:
        tasks = list(self._grace_tasks.values())
        self._grace_tasks.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                log.exception("preview workspace-grace task failed")


# Contract alias used by daemon wiring docs and follow-up callers.
PreviewServerSupervisor = PreviewSupervisor
