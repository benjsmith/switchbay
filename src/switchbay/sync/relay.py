"""One active relay, unpublished replicas, and failover.

The active relay assigns message order. Participants copy the encrypted
log while that relay is reachable. A replica stays unpublished until
this machine becomes the relay for that thread.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Callable, Iterable
from urllib.parse import urlsplit

from .errors import SyncError, SyncOffline
from .hosting import is_loopback_url, learned_self_host, url_port

log = logging.getLogger("switchbay.sync.relay")

Probe = Callable[[str], dict[str, Any] | None]


def tailnet_sync_url(self_host: str | None, port: int = 8443) -> str:
    if not self_host:
        return ""
    return f"https://{self_host}:{int(port)}"


def running_tailscale_for_switchbay(
    *,
    self_host_reader: Callable[[], str | None] | None = None,
) -> bool:
    """True when this install can learn its own tailnet name."""
    return bool(learned_self_host(self_host_reader=self_host_reader))


def consider_host_request(
    *,
    running_tailscale: bool,
) -> str:
    """Local check for a host request.

    A machine that is not running Tailscale for Switchbay ignores the
    request. The asker is not told that this machine skipped it.
    """
    if not running_tailscale:
        return "ignored"
    return "offer"


def choose_standby(
    standbys: Iterable[dict[str, Any]],
    *,
    min_seq: int,
    probe: Probe,
) -> dict[str, Any] | None:
    """Pick a standby that is already reachable and has the log."""
    for row in standbys:
        url = str(row.get("url") or "").strip().rstrip("/")
        if not url or is_loopback_url(url):
            continue
        info = probe(url)
        if not info:
            continue
        if int(info.get("last_seq") or 0) < int(min_seq):
            continue
        if not info.get("ok", True):
            continue
        return {
            "url": url,
            "member_id": row.get("member_id") or "",
            "last_seq": int(info.get("last_seq") or 0),
            "mode": info.get("mode") or "",
            "generation": int(info.get("generation") or 1),
        }
    return None


def failover_plan(
    *,
    active_url: str,
    active_reachable: bool,
    standbys: Iterable[dict[str, Any]],
    min_seq: int,
    probe: Probe,
) -> dict[str, Any]:
    """Decide the next relay step when the current relay may be down."""
    if active_reachable:
        return {"action": "stay", "url": active_url}
    ordered = sorted(
        list(standbys),
        key=lambda row: (str(row.get("member_id") or ""), str(row.get("url") or "")),
    )
    chosen = choose_standby(ordered, min_seq=min_seq, probe=probe)
    if chosen is not None:
        return {"action": "failover", "url": chosen["url"], "standby": chosen}
    return {"action": "ask_hosts", "url": active_url}


def visible_accepts(accepts: Iterable[dict[str, Any]]) -> list[dict[str, str]]:
    """Only people who accepted are revealed. Skipped machines stay hidden."""
    out = []
    for row in accepts:
        member_id = str(row.get("member_id") or "")
        url = str(row.get("url") or "")
        if member_id and url:
            out.append({"member_id": member_id, "url": url})
    return out


def replica_listen_url(port: int | None = None) -> str:
    if port is None:
        from ..tailscale_serve import configured_local_sync_port
        port = configured_local_sync_port()
    return f"http://127.0.0.1:{int(port)}"


def public_relay_url(server_url: str, self_host: str | None) -> str:
    """Invites and failover addresses use the reachable tailnet URL."""
    if is_loopback_url(server_url) and self_host:
        return tailnet_sync_url(self_host, url_port(server_url))
    return (server_url or "").strip().rstrip("/")


def new_request_id() -> str:
    return uuid.uuid4().hex


def host_succession(
    members: Iterable[dict[str, Any]],
    host_caps: Iterable[dict[str, Any]] | None = None,
) -> list[str]:
    """Active owners and editors who may host, lowest member id first.

    A member recorded as unable to host is skipped, so another eligible
    member can take over. Revoked members are never included.
    """
    unable = {
        str(row.get("member_id") or "")
        for row in (host_caps or [])
        if str(row.get("member_id") or "") and not row.get("capable")
    }
    eligible = []
    for member in members:
        if str(member.get("status") or "") != "active":
            continue
        if str(member.get("role") or "") not in ("owner", "editor"):
            continue
        member_id = str(member.get("member_id") or "")
        if member_id and member_id not in unable:
            eligible.append(member_id)
    return sorted(eligible)


def designated_host_member(
    members: Iterable[dict[str, Any]],
    host_caps: Iterable[dict[str, Any]] | None = None,
) -> str:
    order = host_succession(members, host_caps)
    return order[0] if order else ""


def host_takeover_seconds() -> float:
    import os
    raw = str(os.environ.get("SWITCHBAY_HOST_TAKEOVER_SECONDS") or "8").strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 8.0


def fallback_request_id(thread_id: str, generation: int) -> str:
    """Same request id on every member when the relay is down and no standby answers."""
    import hashlib
    raw = f"{thread_id}:{int(generation)}:host".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:32]


async def probe_relay(url: str, thread_id: str, transport_factory) -> dict[str, Any] | None:
    """Health plus log length for one candidate relay."""
    try:
        import asyncio
        transport = transport_factory(url)
        await asyncio.wait_for(transport.connect(), timeout=1)
        try:
            health = await transport.health()
            if not health.get("ok", True):
                return None
            view = await transport.relay_view(thread_id)
            return {
                "ok": True,
                "last_seq": int(view.get("last_seq") or 0),
                "mode": view.get("mode") or "",
                "generation": int(view.get("generation") or 1),
            }
        finally:
            await transport.close()
    except (SyncOffline, SyncError, OSError, TimeoutError):
        return None


def host_from_url(url: str) -> str:
    return (urlsplit(url or "").hostname or "").lower()
