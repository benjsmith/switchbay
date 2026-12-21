"""Shared types and validation for preview server supervision."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

DEFAULT_START_TIMEOUT_S = 60.0
DEFAULT_STOP_GRACE_S = 5.0
DEFAULT_WORKSPACE_GRACE_S = 30.0
DEFAULT_IDLE_TIMEOUT_MINUTES = 15.0
DEFAULT_LOG_MAX_BYTES = 2 * 1024 * 1024
DEFAULT_LOG_BACKUP_COUNT = 1
DEFAULT_READY_PATH = "/"
DEFAULT_LOG_TAIL_LINES = 200

_SERVER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_READY_PATH_RE = re.compile(r"^/[\x21-\x7e]*$")

ReadyPredicate = Callable[[int, bytes], bool]


class PreviewSupervisorError(Exception):
    """Raised when a preview server cannot be started or controlled."""


class ServerState(str, Enum):
    """Lifecycle state of one preview server."""

    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    FAILED = "failed"


# String aliases kept for callers that compare against the contract names.
STATE_STOPPED = ServerState.STOPPED
STATE_STARTING = ServerState.STARTING
STATE_RUNNING = ServerState.RUNNING
STATE_STOPPING = ServerState.STOPPING
STATE_FAILED = ServerState.FAILED


def validate_server_id(server_id: str) -> str:
    sid = (server_id or "").strip()
    if not _SERVER_ID_RE.match(sid):
        raise PreviewSupervisorError(f"invalid preview server id: {server_id!r}")
    return sid


def validate_ready_path(path: str) -> str:
    """Return a request-safe ready path: leading slash, no spaces or controls."""
    raw = (path or DEFAULT_READY_PATH).strip() or DEFAULT_READY_PATH
    if not raw.startswith("/"):
        raise PreviewSupervisorError("ready_path must start with '/'")
    if not _READY_PATH_RE.match(raw):
        raise PreviewSupervisorError(
            "ready_path must be ASCII without spaces or control characters"
        )
    return raw


def require_positive_number(name: str, value: Any, *, allow_zero: bool = False) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise PreviewSupervisorError(f"{name} must be a number") from exc
    if not math.isfinite(number):
        raise PreviewSupervisorError(f"{name} must be a finite number")
    if allow_zero:
        if number < 0:
            raise PreviewSupervisorError(f"{name} must be >= 0")
    elif number <= 0:
        raise PreviewSupervisorError(f"{name} must be > 0")
    return number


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


@dataclass(frozen=True)
class PreviewServerSpec:
    """Declared preview server: argv plus optional env, cwd, and timeouts."""

    id: str
    argv: tuple[str, ...]
    cwd: str | None = None
    env: tuple[tuple[str, str], ...] = ()
    env_files: tuple[str, ...] = ()
    ready_path: str = DEFAULT_READY_PATH
    start_timeout_seconds: float = DEFAULT_START_TIMEOUT_S
    stop_grace_seconds: float = DEFAULT_STOP_GRACE_S
    default: bool = True
    ready_predicate: ReadyPredicate | None = None

    def env_map(self) -> dict[str, str]:
        return dict(self.env)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> PreviewServerSpec:
        sid = validate_server_id(str(raw.get("id") or ""))
        argv_raw = raw.get("argv")
        if argv_raw is None:
            argv_raw = raw.get("command")
        if isinstance(argv_raw, str) or not isinstance(argv_raw, Sequence):
            raise PreviewSupervisorError("preview server argv must be a list of strings")
        argv = tuple(str(part) for part in argv_raw)
        if not argv or any(not part for part in argv):
            raise PreviewSupervisorError("preview server argv is empty")
        env_raw = raw.get("env") or {}
        if not isinstance(env_raw, Mapping):
            raise PreviewSupervisorError("preview server env must be an object")
        files_raw = raw.get("env_files") or []
        if isinstance(files_raw, str) or not isinstance(files_raw, Sequence):
            raise PreviewSupervisorError("preview server env_files must be a list")
        start_timeout = require_positive_number(
            "start_timeout_seconds",
            raw.get("start_timeout_seconds", DEFAULT_START_TIMEOUT_S),
        )
        stop_grace = require_positive_number(
            "stop_grace_seconds",
            raw.get("stop_grace_seconds", DEFAULT_STOP_GRACE_S),
            allow_zero=True,
        )
        cwd = str(raw["cwd"]) if raw.get("cwd") else None
        return cls(
            id=sid,
            argv=argv,
            cwd=cwd,
            env=tuple((str(k), str(v)) for k, v in env_raw.items()),
            env_files=tuple(str(item) for item in files_raw),
            ready_path=validate_ready_path(str(raw.get("ready_path") or DEFAULT_READY_PATH)),
            start_timeout_seconds=start_timeout,
            stop_grace_seconds=stop_grace,
            default=bool(raw.get("default", True)),
            ready_predicate=(
                raw.get("ready_predicate")
                if callable(raw.get("ready_predicate"))
                else None
            ),
        )


@dataclass(frozen=True)
class ServerStatus:
    """Immutable snapshot of one supervised preview server."""

    id: str
    workspace_key: str
    state: ServerState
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
            "state": self.state.value,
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
