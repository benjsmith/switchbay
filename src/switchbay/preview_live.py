"""In-memory preview server runtime and loopback readiness probe."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .preview_logs import RotatingLog
from .preview_types import PreviewServerSpec, ServerState


@dataclass
class ProcessRuntime:
    """Live process resources. Present only while a child exists."""

    proc: asyncio.subprocess.Process
    pid: int
    pgid: int
    start_time: str | None
    job_handle: int | None
    log_writer: RotatingLog
    pump_task: asyncio.Task[None] | None = None
    watch_task: asyncio.Task[None] | None = None
    # Registry fsync. Runs beside the readiness probe so a slow Windows
    # write cannot hide a server that is already listening.
    persist_task: asyncio.Task[None] | None = None


@dataclass
class LiveServer:
    spec: PreviewServerSpec
    workspace: Path
    workspace_key: str
    state: ServerState = ServerState.STOPPED
    port: int | None = None
    base_path: str = "/"
    runtime: ProcessRuntime | None = None
    viewers: int = 0
    last_activity: float = 0.0
    error: str | None = None
    log_tail: str | None = None
    start_abort: asyncio.Event = field(default_factory=asyncio.Event)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def pid(self) -> int | None:
        return None if self.runtime is None else self.runtime.pid

    @property
    def pgid(self) -> int | None:
        return None if self.runtime is None else self.runtime.pgid

    @property
    def start_time(self) -> str | None:
        return None if self.runtime is None else self.runtime.start_time


async def http_ready(
    port: int,
    ready_path: str,
    predicate: Callable[[int, bytes], bool] | None,
) -> bool:
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", port),
            timeout=0.5,
        )
    except (OSError, asyncio.TimeoutError):
        return False
    try:
        request = (
            f"GET {ready_path} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            "Connection: close\r\n"
            "\r\n"
        )
        writer.write(request.encode("ascii"))
        await writer.drain()
        header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=1.0)
        body = await asyncio.wait_for(reader.read(65536), timeout=1.0)
    except (
        OSError,
        asyncio.TimeoutError,
        asyncio.IncompleteReadError,
        asyncio.LimitOverrunError,
    ):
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
