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

_RUNNERS: dict[int, web.AppRunner] = {}


def replica_data_dir(port: int | None = None) -> Path:
    root = statedir.state_root() / "sync-replica"
    if port is None:
        return root
    if int(port) == int(configured_local_sync_port()):
        return root
    return root / f"port-{int(port)}"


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
    listen = configured_local_sync_port() if port is None else int(port)
    if listen in _RUNNERS:
        return f"http://127.0.0.1:{listen}"
    health = await local_sync_health(listen)
    if health and health.get("ok") and health.get("switchbay_replica"):
        return f"http://127.0.0.1:{listen}"
    if health and health.get("ok"):
        raise RuntimeError(
            "local sync port is already used by another sync server"
        )
    data = replica_data_dir(listen)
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
    _RUNNERS[listen] = runner
    log.info("local unpublished sync replica on 127.0.0.1:%s", listen)
    return f"http://127.0.0.1:{listen}"


async def stop_local_replica_server() -> None:
    runners = list(_RUNNERS.values())
    _RUNNERS.clear()
    for runner in runners:
        try:
            await runner.cleanup()
        except RuntimeError:
            log.info("local replica cleanup skipped a closed listener")


def replica_server_running() -> bool:
    return bool(_RUNNERS)
