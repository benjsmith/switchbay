"""Supervise workspace preview servers for the Switchbay daemon.

Each declared preview server is a child process bound to loopback. This
module owns spawn, readiness, crash detection, stop/restart, workspace
switch grace, idle timeout, crash-safe orphan reaping, and capped logs.

Invariants
----------
* A spawned server never inherits the daemon environment. The child env
  is built from a fixed allow-list plus declared ``env_files`` / ``env``.
* POSIX children run in their own session (``pgid == pid``). Stop signals
  the whole group: SIGTERM, grace, then SIGKILL.
* Windows children run in a new process group, optionally in a Job Object
  with ``KILL_ON_JOB_CLOSE``, with ``taskkill /T /F`` as the tree fallback.
* ``servers.json`` records ``pid`` + OS ``start_time``. Reaping kills a
  recorded process only when both still match; a reused PID is dropped.
* Every background task and log handle is cancelled/closed on stop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import atomicio, statedir

log = logging.getLogger("switchbay.preview_supervisor")

STATE_STOPPED = "stopped"
STATE_STARTING = "starting"
STATE_RUNNING = "running"
STATE_STOPPING = "stopping"
STATE_FAILED = "failed"

DEFAULT_START_TIMEOUT_S = 60.0
DEFAULT_STOP_GRACE_S = 5.0
DEFAULT_WORKSPACE_GRACE_S = 30.0
DEFAULT_IDLE_TIMEOUT_MINUTES = 15.0
DEFAULT_LOG_MAX_BYTES = 2 * 1024 * 1024
DEFAULT_LOG_BACKUP_COUNT = 1
DEFAULT_READY_PATH = "/"
DEFAULT_LOG_TAIL_LINES = 200
READY_POLL_INTERVAL_S = 0.05
IDLE_CHECK_INTERVAL_S = 5.0
PORT_ALLOC_ATTEMPTS = 16

_IS_WINDOWS = os.name == "nt"
_SERVER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Keys copied from the daemon environment. Everything else is dropped so
# API keys and subscription tokens cannot leak into a preview server.
_POSIX_ENV_ALLOWLIST = ("PATH", "HOME", "LANG", "TERM")
_WINDOWS_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "LANG",
    "TERM",
    "SYSTEMROOT",
    "COMSPEC",
    "PATHEXT",
    "USERPROFILE",
    "TEMP",
    "TMP",
)

ReadyPredicate = Callable[[int, bytes], bool]


class PreviewSupervisorError(Exception):
    """Raised when a preview server cannot be started or controlled."""


@dataclass
class PreviewServerSpec:
    """Declared preview server: argv plus optional env, cwd, and timeouts."""

    id: str
    argv: list[str]
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    env_files: list[str] = field(default_factory=list)
    ready_path: str = DEFAULT_READY_PATH
    start_timeout_seconds: float = DEFAULT_START_TIMEOUT_S
    stop_grace_seconds: float = DEFAULT_STOP_GRACE_S
    default: bool = True
    ready_predicate: ReadyPredicate | None = None

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> PreviewServerSpec:
        sid = str(raw.get("id") or "").strip()
        argv_raw = raw.get("argv") or raw.get("command") or []
        if isinstance(argv_raw, str):
            argv = argv_raw.split()
        elif isinstance(argv_raw, Sequence):
            argv = [str(part) for part in argv_raw]
        else:
            raise PreviewSupervisorError("preview server argv must be a list")
        env_raw = raw.get("env") or {}
        if not isinstance(env_raw, Mapping):
            raise PreviewSupervisorError("preview server env must be an object")
        files_raw = raw.get("env_files") or []
        if isinstance(files_raw, str):
            env_files = [files_raw]
        elif isinstance(files_raw, Sequence):
            env_files = [str(item) for item in files_raw]
        else:
            raise PreviewSupervisorError("preview server env_files must be a list")
        return cls(
            id=sid,
            argv=argv,
            cwd=(str(raw["cwd"]) if raw.get("cwd") else None),
            env={str(k): str(v) for k, v in env_raw.items()},
            env_files=env_files,
            ready_path=str(raw.get("ready_path") or DEFAULT_READY_PATH),
            start_timeout_seconds=float(
                raw.get("start_timeout_seconds") or DEFAULT_START_TIMEOUT_S
            ),
            stop_grace_seconds=float(
                raw.get("stop_grace_seconds") or DEFAULT_STOP_GRACE_S
            ),
            default=bool(raw.get("default", True)),
        )


@dataclass
class ServerStatus:
    """Snapshot of one supervised preview server."""

    id: str
    workspace_key: str
    state: str
    port: int | None = None
    base_path: str = "/"
    pid: int | None = None
    pgid: int | None = None
    url: str | None = None
    error: str | None = None
    log_tail: str | None = None
    viewers: int = 0
    default: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "workspace_key": self.workspace_key,
            "state": self.state,
            "port": self.port,
            "base_path": self.base_path,
            "pid": self.pid,
            "pgid": self.pgid,
            "url": self.url,
            "error": self.error,
            "log_tail": self.log_tail,
            "viewers": self.viewers,
            "default": self.default,
        }


@dataclass
class _LiveServer:
    spec: PreviewServerSpec
    workspace: Path
    workspace_key: str
    state: str = STATE_STOPPED
    port: int | None = None
    base_path: str = "/"
    pid: int | None = None
    pgid: int | None = None
    start_time: str | None = None
    proc: asyncio.subprocess.Process | None = None
    log_path: Path | None = None
    log_writer: _RotatingLog | None = None
    pump_task: asyncio.Task[None] | None = None
    watch_task: asyncio.Task[None] | None = None
    job_handle: int | None = None
    viewers: int = 0
    last_activity: float = 0.0
    error: str | None = None
    log_tail: str | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class _RotatingLog:
    """Append-only log capped at ``max_bytes``, keeping one ``.log.1`` backup."""

    def __init__(
        self,
        path: Path,
        *,
        max_bytes: int = DEFAULT_LOG_MAX_BYTES,
        backup_count: int = DEFAULT_LOG_BACKUP_COUNT,
    ) -> None:
        self.path = Path(path)
        self.max_bytes = max(1, int(max_bytes))
        self.backup_count = max(0, int(backup_count))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fp = self.path.open("ab")
        try:
            self._size = self.path.stat().st_size
        except OSError:
            self._size = 0

    def write(self, data: bytes) -> None:
        if not data:
            return
        if self._size > 0 and self._size + len(data) > self.max_bytes:
            self._rotate()
        self._fp.write(data)
        self._fp.flush()
        self._size += len(data)

    def close(self) -> None:
        try:
            self._fp.flush()
        except OSError:
            pass
        try:
            self._fp.close()
        except OSError:
            pass

    def _rotate(self) -> None:
        try:
            self._fp.flush()
            self._fp.close()
        except OSError:
            pass
        backup = self.path.with_name(self.path.name + ".1")
        if self.backup_count >= 1:
            try:
                if backup.exists():
                    backup.unlink()
            except OSError:
                pass
            try:
                if self.path.exists():
                    self.path.replace(backup)
            except OSError:
                pass
        else:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass
        self._fp = self.path.open("ab")
        self._size = 0


def workspace_key_for(workspace: Path | str) -> str:
    """Stable workspace identity: resolved absolute path."""
    try:
        return str(Path(workspace).expanduser().resolve())
    except OSError:
        return str(workspace)


def preview_base_path(server_id: str, *, default: bool) -> str:
    """``/`` for the default server, ``/_sb/<id>/`` for a companion."""
    if default:
        return "/"
    return f"/_sb/{server_id}/"


def servers_registry_path() -> Path:
    """Crash-safe record of live preview servers."""
    return statedir.state_root() / "preview" / "servers.json"


def preview_log_path(workspace: Path | str, server_id: str) -> Path:
    """Per-server log under the workspace machine-local state dir."""
    return (
        statedir.workspace_state_dir(Path(workspace))
        / "preview"
        / f"{server_id}.log"
    )


def allocate_loopback_port() -> int:
    """Pick a free ``127.0.0.1`` port by binding ephemeral ``:0``, then re-check."""
    last_error: OSError | None = None
    for _ in range(PORT_ALLOC_ATTEMPTS):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        finally:
            sock.close()
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.bind(("127.0.0.1", port))
            return port
        except OSError as exc:
            last_error = exc
        finally:
            probe.close()
    raise PreviewSupervisorError(
        f"could not allocate a free loopback port: {last_error}"
    )


def substitute_argv(argv: Sequence[str], *, port: int, base_path: str) -> list[str]:
    """Replace ``{port}`` and ``{base_path}`` in each argv element."""
    port_s = str(port)
    out: list[str] = []
    for part in argv:
        out.append(part.replace("{port}", port_s).replace("{base_path}", base_path))
    return out


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a simple ``.env`` file: ``KEY=VALUE``, optional quotes, ``#`` comments."""
    parsed: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PreviewSupervisorError(f"could not read env file {path}: {exc}") from exc
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not _ENV_KEY_RE.match(key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        parsed[key] = value
    return parsed


def _contained_path(workspace: Path, raw: str) -> Path:
    """Resolve ``raw`` strictly inside ``workspace``."""
    if not raw or "\x00" in raw:
        raise PreviewSupervisorError("path is empty or contains NUL")
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = workspace / candidate
    try:
        resolved = candidate.expanduser().resolve()
        root = workspace.expanduser().resolve()
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise PreviewSupervisorError(
            f"path {raw!r} must stay inside the workspace"
        ) from exc
    return resolved


def build_scrubbed_env(
    *,
    port: int,
    base_path: str,
    workspace: Path,
    env_files: Sequence[str] = (),
    extra_env: Mapping[str, str] | None = None,
    source: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a child environment that never inherits daemon secrets.

    Starts from an allow-list of OS keys, then ``PORT`` /
    ``SWITCHBAY_PREVIEW_BASE_PATH``, then ``env_files`` (workspace-only),
    then explicit ``extra_env`` which overrides files.
    """
    src = source if source is not None else os.environ
    allow = _WINDOWS_ENV_ALLOWLIST if _IS_WINDOWS else _POSIX_ENV_ALLOWLIST
    env: dict[str, str] = {}
    for key in allow:
        value = src.get(key)
        if value:
            env[key] = value
    if _IS_WINDOWS and "HOME" not in env:
        profile = src.get("USERPROFILE")
        if profile:
            env["HOME"] = profile
    env["PORT"] = str(port)
    env["SWITCHBAY_PREVIEW_BASE_PATH"] = base_path
    for rel in env_files:
        path = _contained_path(workspace, rel)
        if not path.is_file():
            raise PreviewSupervisorError(f"env file not found: {rel}")
        env.update(parse_env_file(path))
    if extra_env:
        for key, value in extra_env.items():
            env[str(key)] = str(value)
    return env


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
        return _macos_start_time(pid)
    if _IS_WINDOWS:
        return _windows_start_time(pid)
    return _ps_lstart(pid)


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


def _macos_start_time(pid: int) -> str | None:
    started = _ps_lstart(pid)
    if started:
        return f"macos:{started}"
    return None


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

    process_query_limited_information = 0x1000
    handle = ctypes.windll.kernel32.OpenProcess(
        process_query_limited_information, False, pid,
    )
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


def read_log_tail(
    workspace: Path | str,
    server_id: str,
    lines: int = DEFAULT_LOG_TAIL_LINES,
) -> str:
    """Return the last ``lines`` of a server log, including the rotated backup."""
    path = preview_log_path(workspace, server_id)
    backup = path.with_name(path.name + ".1")
    chunks: list[str] = []
    for candidate in (backup, path):
        if not candidate.is_file():
            continue
        try:
            chunks.append(candidate.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    if not chunks:
        return ""
    text = "".join(chunks)
    if lines <= 0:
        return text
    split = text.splitlines()
    tail = split[-lines:]
    joined = "\n".join(tail)
    if text.endswith("\n") and joined:
        joined += "\n"
    return joined


def _validate_server_id(server_id: str) -> str:
    sid = (server_id or "").strip()
    if not _SERVER_ID_RE.match(sid):
        raise PreviewSupervisorError(f"invalid preview server id: {server_id!r}")
    return sid


def _normalize_ready_path(path: str) -> str:
    raw = (path or DEFAULT_READY_PATH).strip() or DEFAULT_READY_PATH
    if not raw.startswith("/"):
        raw = "/" + raw
    return raw


def _load_registry() -> list[dict[str, Any]]:
    path = servers_registry_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(raw, dict):
        rows = raw.get("servers")
    else:
        rows = raw
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for item in rows:
        if isinstance(item, dict):
            out.append(item)
    return out


def _write_registry(rows: list[dict[str, Any]]) -> None:
    path = servers_registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_json_atomic(path, {"servers": rows})


def _record_key(workspace_key: str, server_id: str) -> tuple[str, str]:
    return (workspace_key, server_id)


def _upsert_record(record: dict[str, Any]) -> None:
    rows = _load_registry()
    key = _record_key(str(record.get("workspace_key") or ""), str(record.get("id") or ""))
    kept = [
        row
        for row in rows
        if _record_key(str(row.get("workspace_key") or ""), str(row.get("id") or ""))
        != key
    ]
    kept.append(record)
    _write_registry(kept)


def _remove_record(workspace_key: str, server_id: str) -> None:
    rows = _load_registry()
    key = _record_key(workspace_key, server_id)
    kept = [
        row
        for row in rows
        if _record_key(str(row.get("workspace_key") or ""), str(row.get("id") or ""))
        != key
    ]
    if len(kept) != len(rows):
        if kept:
            _write_registry(kept)
        else:
            path = servers_registry_path()
            try:
                path.unlink(missing_ok=True)
            except OSError:
                _write_registry([])


def _popen_kwargs() -> dict[str, Any]:
    if _IS_WINDOWS:
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        return {"creationflags": flags} if flags else {}
    return {"start_new_session": True}


def _windows_process_parents() -> dict[int, int]:
    import ctypes
    from ctypes import wintypes

    TH32CS_SNAPPROCESS = 0x00000002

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
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == ctypes.c_void_p(-1).value or snap == 0xFFFFFFFF:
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

    process_terminate = 0x0001
    handle = ctypes.windll.kernel32.OpenProcess(process_terminate, False, pid)
    if not handle:
        return
    try:
        ctypes.windll.kernel32.TerminateProcess(handle, 1)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _windows_tree_kill(pid: int) -> None:
    """Kill ``pid`` and descendants. Do not decode taskkill OEM output."""
    try:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            capture_output=True,
            timeout=5,
        )
    except Exception:  # noqa: BLE001
        log.exception("taskkill pid=%s failed", pid)


def _assign_windows_job(pid: int) -> int | None:
    """Put ``pid`` in a Job Object that dies when the handle closes."""
    if not _IS_WINDOWS or pid <= 0:
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    job_object_extended_limit_information = 9
    job_object_limit_kill_on_job_close = 0x2000
    process_set_quota = 0x0100
    process_terminate = 0x0001
    process_assign = process_set_quota | process_terminate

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
    info.BasicLimitInformation.LimitFlags = job_object_limit_kill_on_job_close
    ok = kernel32.SetInformationJobObject(
        job,
        job_object_extended_limit_information,
        ctypes.byref(info),
        ctypes.sizeof(info),
    )
    if not ok:
        kernel32.CloseHandle(job)
        return None
    proc = kernel32.OpenProcess(process_assign, False, pid)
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


def _close_windows_job(handle: int | None) -> None:
    if not handle or not _IS_WINDOWS:
        return
    import ctypes

    try:
        ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        log.exception("closing preview job object failed")


def _signal_posix_group(pgid: int, sig: int) -> None:
    if pgid <= 0:
        return
    try:
        os.killpg(pgid, sig)
        return
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        os.kill(pgid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _posix_group_alive(pgid: int) -> bool:
    if pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return pid_alive(pgid)


async def terminate_process_tree(
    *,
    pid: int,
    pgid: int | None,
    grace_seconds: float,
    proc: asyncio.subprocess.Process | None = None,
    job_handle: int | None = None,
) -> None:
    """Stop a preview process tree and wait until the leader is gone."""
    grace = max(0.0, float(grace_seconds))
    group = int(pgid or pid)
    if _IS_WINDOWS:
        descendants = _windows_descendants(pid) if pid > 0 else []
        if pid > 0:
            _windows_tree_kill(pid)
            for child in descendants:
                if pid_alive(child):
                    _windows_terminate_pid(child)
                    if pid_alive(child):
                        _windows_tree_kill(child)
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        _close_windows_job(job_handle)
        deadline = time.monotonic() + max(grace, 1.0)
        while time.monotonic() < deadline and pid_alive(pid):
            await asyncio.sleep(0.05)
        if pid_alive(pid):
            _windows_tree_kill(pid)
            _windows_terminate_pid(pid)
        if proc is not None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=1.0)
            except (asyncio.TimeoutError, ProcessLookupError):
                pass
        return

    _signal_posix_group(group, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        leader_alive = pid_alive(pid)
        group_alive = _posix_group_alive(group)
        if not leader_alive and not group_alive:
            break
        if proc is not None and proc.returncode is not None and not group_alive:
            break
        await asyncio.sleep(0.05)
    kill_sig = getattr(signal, "SIGKILL", signal.SIGTERM)
    # Always escalate: the leader may have exited while a grandchild
    # ignored SIGTERM and stayed in the same process group.
    _signal_posix_group(group, kill_sig)
    if proc is not None:
        try:
            await asyncio.wait_for(proc.wait(), timeout=1.0)
        except (asyncio.TimeoutError, ProcessLookupError):
            pass
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and (
        pid_alive(pid) or _posix_group_alive(group)
    ):
        await asyncio.sleep(0.05)


async def _http_ready(
    port: int,
    ready_path: str,
    predicate: ReadyPredicate | None,
) -> bool:
    """True when the loopback server returns a ready HTTP response."""
    path = _normalize_ready_path(ready_path)
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", port),
            timeout=0.5,
        )
    except (OSError, asyncio.TimeoutError):
        return False
    try:
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            "Connection: close\r\n"
            "\r\n"
        )
        writer.write(request.encode("ascii"))
        await writer.drain()
        header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=1.0)
        body = await asyncio.wait_for(reader.read(65536), timeout=1.0)
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        return False
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except (OSError, RuntimeError):
            pass
    first = header.split(b"\r\n", 1)[0].decode("latin1", "replace")
    parts = first.split()
    if len(parts) < 2:
        return False
    try:
        status = int(parts[1])
    except ValueError:
        return False
    if predicate is not None:
        try:
            return bool(predicate(status, body))
        except Exception:  # noqa: BLE001
            return False
    return status < 500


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
        self.idle_timeout_minutes = float(idle_timeout_minutes)
        self.workspace_switch_grace_seconds = float(workspace_switch_grace_seconds)
        self.idle_check_interval_seconds = float(idle_check_interval_seconds)
        self.log_max_bytes = int(log_max_bytes)
        self.log_backup_count = int(log_backup_count)
        self._clock = clock or time.monotonic
        self._servers: dict[tuple[str, str], _LiveServer] = {}
        self._active_workspace: str | None = None
        self._grace_tasks: dict[str, asyncio.Task[None]] = {}
        self._idle_task: asyncio.Task[None] | None = None
        self._registry_lock = asyncio.Lock()
        self._closed = False

    def status(self, workspace: Path | str, server_id: str) -> ServerStatus:
        key = workspace_key_for(workspace)
        sid = _validate_server_id(server_id)
        live = self._servers.get((key, sid))
        if live is None:
            return ServerStatus(id=sid, workspace_key=key, state=STATE_STOPPED)
        return self._snapshot(live)

    def list_status(self, workspace: Path | str | None = None) -> list[ServerStatus]:
        wanted = workspace_key_for(workspace) if workspace is not None else None
        out: list[ServerStatus] = []
        for (key, _sid), live in self._servers.items():
            if wanted is not None and key != wanted:
                continue
            out.append(self._snapshot(live))
        return out

    async def start(
        self,
        workspace: Path | str,
        spec: PreviewServerSpec | Mapping[str, Any],
    ) -> ServerStatus:
        """Start ``spec`` for ``workspace``. Idempotent when already running."""
        self._ensure_open()
        parsed = spec if isinstance(spec, PreviewServerSpec) else PreviewServerSpec.from_mapping(spec)
        sid = _validate_server_id(parsed.id)
        parsed.id = sid
        if not parsed.argv:
            raise PreviewSupervisorError("preview server argv is empty")
        ws = Path(workspace).expanduser()
        try:
            ws = ws.resolve()
        except OSError:
            pass
        key = workspace_key_for(ws)
        live = self._servers.get((key, sid))
        if live is None:
            live = _LiveServer(spec=parsed, workspace=ws, workspace_key=key)
            self._servers[(key, sid)] = live
        async with live.lock:
            live.spec = parsed
            if live.state == STATE_RUNNING and live.proc is not None and live.proc.returncode is None:
                return self._snapshot(live)
            if live.state in {STATE_STARTING, STATE_STOPPING}:
                raise PreviewSupervisorError(
                    f"preview server {sid} is {live.state}"
                )
            try:
                await self._start_locked(live)
            except Exception as exc:
                if live.state == STATE_STARTING:
                    await self._stop_locked(
                        live,
                        failed=True,
                        error=str(exc),
                        log_tail=read_log_tail(live.workspace, live.spec.id),
                    )
                raise
            return self._snapshot(live)

    async def stop(self, workspace: Path | str, server_id: str) -> ServerStatus:
        """Stop one server and drop its crash-safe registry record."""
        key = workspace_key_for(workspace)
        sid = _validate_server_id(server_id)
        live = self._servers.get((key, sid))
        if live is None:
            return ServerStatus(id=sid, workspace_key=key, state=STATE_STOPPED)
        async with live.lock:
            await self._stop_locked(live, failed=False, error=None)
            return self._snapshot(live)

    async def restart(self, workspace: Path | str, server_id: str) -> ServerStatus:
        """Stop then start, keeping the same server id."""
        key = workspace_key_for(workspace)
        sid = _validate_server_id(server_id)
        live = self._servers.get((key, sid))
        if live is None:
            raise PreviewSupervisorError(f"preview server {sid} is not registered")
        async with live.lock:
            spec = live.spec
            await self._stop_locked(live, failed=False, error=None)
            live.spec = spec
            await self._start_locked(live)
            return self._snapshot(live)

    async def stop_all(self) -> None:
        """Stop every supervised server. Used on daemon shutdown."""
        await self._cancel_grace_tasks()
        lives = list(self._servers.values())
        for live in lives:
            async with live.lock:
                await self._stop_locked(live, failed=False, error=None)
        await self._stop_idle_reaper()

    async def reap_orphaned_servers(self) -> int:
        """Kill leftover preview trees from a previous daemon, then clear records.

        A record is killed only when the PID still exists *and* the OS
        start time matches. A missing PID or a start-time mismatch (PID
        reused) drops the stale record and leaves the live process alone.
        """
        async with self._registry_lock:
            rows = _load_registry()
            reaped = 0
            owned = {
                (live.pid, live.start_time)
                for live in self._servers.values()
                if live.pid and live.start_time
            }
            for row in rows:
                try:
                    pid = int(row.get("pid") or 0)
                except (TypeError, ValueError):
                    continue
                recorded = str(row.get("start_time") or "")
                try:
                    pgid = int(row.get("pgid") or pid)
                except (TypeError, ValueError):
                    pgid = pid
                if (pid, recorded) in owned:
                    continue
                current = get_process_start_time(pid) if pid_alive(pid) else None
                if current is None or not recorded or current != recorded:
                    continue
                grace = DEFAULT_STOP_GRACE_S
                await terminate_process_tree(
                    pid=pid, pgid=pgid, grace_seconds=grace,
                )
                reaped += 1
            remaining: list[dict[str, Any]] = []
            for row in rows:
                try:
                    key = (int(row.get("pid") or 0), str(row.get("start_time") or ""))
                except (TypeError, ValueError):
                    continue
                if key in owned:
                    remaining.append(row)
            if remaining:
                _write_registry(remaining)
            else:
                _write_registry([])
            path = servers_registry_path()
            if not rows:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            elif reaped or rows:
                try:
                    if path.is_file() and not _load_registry():
                        path.unlink(missing_ok=True)
                except OSError:
                    pass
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
        """Record a proxied request so the idle reaper leaves the server up."""
        live = self._servers.get((workspace_key_for(workspace), _validate_server_id(server_id)))
        if live is None:
            return
        live.last_activity = self._clock()

    def add_viewer(self, workspace: Path | str, server_id: str) -> int:
        live = self._require_live(workspace, server_id)
        live.viewers += 1
        live.last_activity = self._clock()
        return live.viewers

    def remove_viewer(self, workspace: Path | str, server_id: str) -> int:
        live = self._servers.get((workspace_key_for(workspace), _validate_server_id(server_id)))
        if live is None:
            return 0
        live.viewers = max(0, live.viewers - 1)
        if live.viewers == 0:
            live.last_activity = self._clock()
        return live.viewers

    def viewer_count(self, workspace: Path | str, server_id: str) -> int:
        live = self._servers.get((workspace_key_for(workspace), _validate_server_id(server_id)))
        return 0 if live is None else live.viewers

    async def aclose(self) -> None:
        """Stop servers and background tasks. Safe to call more than once."""
        if self._closed:
            return
        await self.stop_all()
        self._closed = True

    def _ensure_open(self) -> None:
        if self._closed:
            raise PreviewSupervisorError("preview supervisor is closed")

    def _require_live(self, workspace: Path | str, server_id: str) -> _LiveServer:
        live = self._servers.get((workspace_key_for(workspace), _validate_server_id(server_id)))
        if live is None:
            raise PreviewSupervisorError(f"preview server {server_id} is not registered")
        return live

    def _snapshot(self, live: _LiveServer) -> ServerStatus:
        url = None
        if live.port is not None:
            url = f"http://127.0.0.1:{live.port}{live.base_path}"
        return ServerStatus(
            id=live.spec.id,
            workspace_key=live.workspace_key,
            state=live.state,
            port=live.port,
            base_path=live.base_path,
            pid=live.pid,
            pgid=live.pgid,
            url=url,
            error=live.error,
            log_tail=live.log_tail,
            viewers=live.viewers,
            default=live.spec.default,
        )

    async def _start_locked(self, live: _LiveServer) -> None:
        live.state = STATE_STARTING
        live.error = None
        live.log_tail = None
        spec = live.spec
        base_path = preview_base_path(spec.id, default=spec.default)
        live.base_path = base_path
        port = allocate_loopback_port()
        live.port = port
        argv = substitute_argv(spec.argv, port=port, base_path=base_path)
        cwd = live.workspace
        if spec.cwd:
            cwd = _contained_path(live.workspace, spec.cwd)
            if not cwd.is_dir():
                live.state = STATE_FAILED
                live.error = f"cwd is not a directory: {spec.cwd}"
                raise PreviewSupervisorError(live.error)
        env = build_scrubbed_env(
            port=port,
            base_path=base_path,
            workspace=live.workspace,
            env_files=spec.env_files,
            extra_env=spec.env,
        )
        log_path = preview_log_path(live.workspace, spec.id)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        writer = _RotatingLog(
            log_path,
            max_bytes=self.log_max_bytes,
            backup_count=self.log_backup_count,
        )
        live.log_path = log_path
        live.log_writer = writer
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(cwd),
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                **_popen_kwargs(),
            )
        except OSError as exc:
            writer.close()
            live.log_writer = None
            live.state = STATE_FAILED
            live.error = f"failed to spawn preview server: {exc}"
            raise PreviewSupervisorError(live.error) from exc

        live.proc = proc
        live.pid = proc.pid
        live.pgid = proc.pid
        if not _IS_WINDOWS and proc.pid:
            try:
                live.pgid = os.getpgid(proc.pid)
            except OSError:
                live.pgid = proc.pid
        live.job_handle = _assign_windows_job(proc.pid or 0)
        live.start_time = None
        for _ in range(20):
            live.start_time = get_process_start_time(proc.pid or 0)
            if live.start_time:
                break
            await asyncio.sleep(0.01)
        live.pump_task = asyncio.create_task(
            self._pump_logs(live), name=f"preview-log-{spec.id}",
        )
        async with self._registry_lock:
            _upsert_record({
                "workspace_key": live.workspace_key,
                "id": spec.id,
                "pid": live.pid,
                "pgid": live.pgid,
                "start_time": live.start_time,
                "port": live.port,
            })

        ready = await self._wait_until_ready(live)
        if not ready:
            tail = read_log_tail(live.workspace, spec.id)
            reason = live.error or "preview server failed to become ready"
            await self._stop_locked(live, failed=True, error=reason, log_tail=tail)
            return

        live.state = STATE_RUNNING
        live.last_activity = self._clock()
        live.watch_task = asyncio.create_task(
            self._watch_exit(live), name=f"preview-watch-{spec.id}",
        )
        self._ensure_idle_reaper()

    async def _wait_until_ready(self, live: _LiveServer) -> bool:
        spec = live.spec
        timeout = max(0.05, float(spec.start_timeout_seconds))
        deadline = time.monotonic() + timeout
        proc = live.proc
        while time.monotonic() < deadline:
            if proc is not None and proc.returncode is not None:
                live.error = (
                    f"preview server exited early with code {proc.returncode}"
                )
                return False
            if live.port is not None and await _http_ready(
                live.port, spec.ready_path, spec.ready_predicate,
            ):
                return True
            await asyncio.sleep(READY_POLL_INTERVAL_S)
        live.error = (
            f"preview server readiness timed out after {timeout:.1f}s"
        )
        return False

    async def _stop_locked(
        self,
        live: _LiveServer,
        *,
        failed: bool,
        error: str | None,
        log_tail: str | None = None,
    ) -> None:
        if live.state == STATE_STOPPED and live.proc is None:
            if failed:
                live.state = STATE_FAILED
                live.error = error
                live.log_tail = log_tail
            return
        live.state = STATE_STOPPING
        watch = live.watch_task
        live.watch_task = None
        if watch is not None and watch is not asyncio.current_task():
            watch.cancel()
            try:
                await watch
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        proc = live.proc
        pid = live.pid or (proc.pid if proc is not None else 0) or 0
        if pid:
            await terminate_process_tree(
                pid=pid,
                pgid=live.pgid,
                grace_seconds=live.spec.stop_grace_seconds,
                proc=proc,
                job_handle=live.job_handle,
            )
        live.job_handle = None
        pump = live.pump_task
        live.pump_task = None
        if pump is not None:
            try:
                await asyncio.wait_for(pump, timeout=1.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pump.cancel()
                try:
                    await pump
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
        if live.log_writer is not None:
            live.log_writer.close()
            live.log_writer = None
        live.proc = None
        live.pid = None
        live.pgid = None
        live.start_time = None
        live.viewers = 0
        async with self._registry_lock:
            _remove_record(live.workspace_key, live.spec.id)
        if failed:
            live.state = STATE_FAILED
            live.error = error
            live.log_tail = log_tail if log_tail is not None else read_log_tail(
                live.workspace, live.spec.id,
            )
        else:
            live.state = STATE_STOPPED
            live.error = None
            live.log_tail = None
            live.port = None

    async def _pump_logs(self, live: _LiveServer) -> None:
        proc = live.proc
        writer = live.log_writer
        if proc is None or proc.stdout is None or writer is None:
            return
        try:
            while True:
                chunk = await proc.stdout.read(4096)
                if not chunk:
                    break
                writer.write(chunk)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("preview log pump failed for %s", live.spec.id)

    async def _watch_exit(self, live: _LiveServer) -> None:
        proc = live.proc
        if proc is None:
            return
        try:
            code = await proc.wait()
        except asyncio.CancelledError:
            raise
        async with live.lock:
            if live.state != STATE_RUNNING:
                return
            tail = read_log_tail(live.workspace, live.spec.id)
            live.error = f"preview server crashed with code {code}"
            live.log_tail = tail
            live.state = STATE_FAILED
            live.proc = None
            pid = live.pid
            pgid = live.pgid
            live.pid = None
            if pid:
                # Leader is gone; still reap any leftover group members.
                await terminate_process_tree(
                    pid=pid,
                    pgid=pgid,
                    grace_seconds=0.2,
                    job_handle=live.job_handle,
                )
            live.job_handle = None
            pump = live.pump_task
            live.pump_task = None
            if pump is not None:
                try:
                    await asyncio.wait_for(pump, timeout=1.0)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    pump.cancel()
            if live.log_writer is not None:
                live.log_writer.close()
                live.log_writer = None
            async with self._registry_lock:
                _remove_record(live.workspace_key, live.spec.id)

    def _schedule_workspace_stop(self, workspace_key: str) -> None:
        existing = self._grace_tasks.pop(workspace_key, None)
        if existing is not None:
            existing.cancel()
        task = asyncio.create_task(
            self._stop_workspace_after_grace(workspace_key),
            name=f"preview-grace-{workspace_key}",
        )
        self._grace_tasks[workspace_key] = task

    async def _stop_workspace_after_grace(self, workspace_key: str) -> None:
        try:
            await asyncio.sleep(max(0.0, self.workspace_switch_grace_seconds))
        except asyncio.CancelledError:
            return
        if self._active_workspace == workspace_key:
            return
        lives = [
            live
            for (key, _sid), live in self._servers.items()
            if key == workspace_key
        ]
        for live in lives:
            async with live.lock:
                if live.state in {STATE_RUNNING, STATE_STARTING, STATE_FAILED}:
                    await self._stop_locked(live, failed=False, error=None)
        self._grace_tasks.pop(workspace_key, None)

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
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass

    async def _idle_reaper_loop(self) -> None:
        timeout_s = max(0.0, self.idle_timeout_minutes) * 60.0
        interval = max(0.05, self.idle_check_interval_seconds)
        try:
            while True:
                await asyncio.sleep(interval)
                if timeout_s <= 0:
                    continue
                now = self._clock()
                idle: list[_LiveServer] = []
                for live in list(self._servers.values()):
                    if live.state != STATE_RUNNING:
                        continue
                    if live.viewers > 0:
                        continue
                    if now - live.last_activity >= timeout_s:
                        idle.append(live)
                for live in idle:
                    async with live.lock:
                        if live.state != STATE_RUNNING:
                            continue
                        if live.viewers > 0:
                            continue
                        if self._clock() - live.last_activity < timeout_s:
                            continue
                        log.info(
                            "stopping idle preview server %s (%s)",
                            live.spec.id,
                            live.workspace_key,
                        )
                        await self._stop_locked(live, failed=False, error=None)
        except asyncio.CancelledError:
            raise

    async def _cancel_grace_tasks(self) -> None:
        tasks = list(self._grace_tasks.values())
        self._grace_tasks.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass


_default_supervisor: PreviewSupervisor | None = None


def get_supervisor() -> PreviewSupervisor:
    """Process-wide supervisor used by module-level helpers."""
    global _default_supervisor
    if _default_supervisor is None:
        _default_supervisor = PreviewSupervisor()
    return _default_supervisor


def reset_supervisor_for_tests() -> None:
    """Drop the process-wide supervisor. Tests only."""
    global _default_supervisor
    _default_supervisor = None


async def reap_orphaned_servers() -> int:
    return await get_supervisor().reap_orphaned_servers()


async def stop_all() -> None:
    await get_supervisor().stop_all()


def set_active_workspace(workspace_key: str | Path) -> None:
    get_supervisor().set_active_workspace(workspace_key)


def touch_activity(workspace_key: str | Path, server_id: str) -> None:
    get_supervisor().touch_activity(workspace_key, server_id)


async def restart(workspace_key: str | Path, server_id: str) -> ServerStatus:
    return await get_supervisor().restart(workspace_key, server_id)
