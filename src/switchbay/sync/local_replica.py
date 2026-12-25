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


async def local_sync_health(port: int) -> dict | None:
    import aiohttp
    url = f"http://127.0.0.1:{int(port)}/health"
    try:
        timeout = aiohttp.ClientTimeout(total=1)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url) as resp:
                if resp.status >= 400:
                    return None
                data = await resp.json(content_type=None)
                return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


async def local_sync_healthy(port: int) -> bool:
    data = await local_sync_health(port)
    return bool(data and data.get("ok"))


async def ensure_local_replica_server(*, port: int | None = None) -> str:
    """Start Switch Bay's own loopback replica. Do not reuse a foreign listener."""
    global _RUNNER, _PORT
    listen = configured_local_sync_port() if port is None else int(port)
    if _RUNNER is not None and _PORT == listen:
        return f"http://127.0.0.1:{listen}"
    health = await local_sync_health(listen)
    if health and health.get("ok") and health.get("switchbay_replica"):
        return f"http://127.0.0.1:{listen}"
    if health and health.get("ok"):
        # The user's own sync server already owns this port. Callers may
        # copy a joined thread there as a replica, but must not replace
        # an active relay for that same thread.
        return f"http://127.0.0.1:{listen}"
    data = replica_data_dir()
    data.mkdir(parents=True, exist_ok=True)
    config = ServerConfig(
        database_url=f"sqlite:///{data / 'sync.db'}",
        blob_dir=str(data / "blobs"),
    )
    app = build_app(config)
    app["switchbay_replica"] = True
    runner = web.AppRunner(app)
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
