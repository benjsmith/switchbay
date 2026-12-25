"""Loopback replica of the encrypted thread log.

The replica listens on local 8443 and stays unpublished until this
machine is the active relay for a thread.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from aiohttp import web

from switchbay import statedir
from switchbay.syncserver.app import build_app
from switchbay.syncserver.auth import ServerConfig
from switchbay.tailscale_serve import configured_local_sync_port

log = logging.getLogger("switchbay.sync.local_replica")

_RUNNER: web.AppRunner | None = None
_PORT = 0


def replica_data_dir() -> Path:
    return statedir.state_root() / "sync-replica"


async def local_sync_healthy(port: int) -> bool:
    import aiohttp
    url = f"http://127.0.0.1:{int(port)}/health"
    try:
        timeout = aiohttp.ClientTimeout(total=1)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url) as resp:
                if resp.status >= 400:
                    return False
                data = await resp.json(content_type=None)
                return bool(isinstance(data, dict) and data.get("ok"))
    except Exception:  # noqa: BLE001
        return False


async def ensure_local_replica_server(*, port: int | None = None) -> str:
    """Start a loopback sync server if nothing is already listening."""
    global _RUNNER, _PORT
    listen = configured_local_sync_port() if port is None else int(port)
    if await local_sync_healthy(listen):
        return f"http://127.0.0.1:{listen}"
    if _RUNNER is not None and _PORT == listen:
        return f"http://127.0.0.1:{listen}"
    data = replica_data_dir()
    data.mkdir(parents=True, exist_ok=True)
    config = ServerConfig(
        database_url=f"sqlite:///{data / 'sync.db'}",
        blob_dir=str(data / "blobs"),
    )
    runner = web.AppRunner(build_app(config))
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", listen)
    await site.start()
    _RUNNER = runner
    _PORT = listen
    log.info("local unpublished sync replica on 127.0.0.1:%s", listen)
    return f"http://127.0.0.1:{listen}"


async def stop_local_replica_server() -> None:
    global _RUNNER, _PORT
    if _RUNNER is not None:
        await _RUNNER.cleanup()
    _RUNNER = None
    _PORT = 0


def replica_server_running() -> bool:
    return _RUNNER is not None
