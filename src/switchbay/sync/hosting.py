"""Which machine hosts a shared thread's sync server.

A loopback URL saved in Settings means the sync server is on this
computer. The same loopback URL copied from an invite does not: that
address does not say which machine runs the server.
"""

from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import urlsplit

from switchbay.tailscale_serve import (
    TailscaleServeError,
    normalize_magic_dns_host,
    this_machine_magic_dns_host,
)

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_SYNC_PORT = 8443


def url_hostname(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    return (urlsplit(raw).hostname or "").lower().rstrip(".")


def url_port(url: str, default: int = DEFAULT_SYNC_PORT) -> int:
    raw = (url or "").strip()
    if not raw:
        return default
    port = urlsplit(raw).port
    return int(port) if port else default


def is_loopback_url(url: str) -> bool:
    return url_hostname(url) in LOOPBACK_HOSTS


def tailnet_host(url: str) -> str | None:
    host = url_hostname(url)
    if not host.endswith(".ts.net"):
        return None
    try:
        return normalize_magic_dns_host(host)
    except TailscaleServeError:
        return None


def learned_self_host(
    env: Mapping[str, str] | None = None,
    *,
    self_host_reader=None,
) -> str | None:
    import os
    source = os.environ if env is None else env
    return this_machine_magic_dns_host(source, self_host_reader=self_host_reader)


def this_machine_hosts_thread(
    thread_server_url: str,
    *,
    saved_url: str,
    origin: str,
    self_host: str | None,
) -> bool:
    """True when this install runs the sync server for ``thread_server_url``."""
    thread_host = url_hostname(thread_server_url)
    if not thread_host:
        return False
    if self_host and tailnet_host(thread_server_url) == self_host:
        return True
    if thread_host not in LOOPBACK_HOSTS:
        return False
    # Invite-copied loopback is never "I host the server".
    if origin == "invite":
        return False
    saved_host = url_hostname(saved_url)
    if saved_host in LOOPBACK_HOSTS and origin in {"", "settings"}:
        return True
    if self_host and tailnet_host(saved_url) == self_host:
        return True
    return False


def invite_server_url(
    thread_server_url: str,
    *,
    saved_url: str,
    origin: str,
    self_host: str | None,
    hosted: bool | None = None,
) -> str:
    """URL to put in an invite.

    A thread hosted on this machine advertises this machine's tailnet
    sync URL. A thread hosted elsewhere keeps that thread's server URL.
    """
    current = (thread_server_url or "").strip().rstrip("/")
    hosts = bool(hosted) if hosted is not None else this_machine_hosts_thread(
        current, saved_url=saved_url, origin=origin, self_host=self_host,
    )
    if hosted is True and is_loopback_url(current):
        hosts = origin != "invite"
    if not hosts:
        return current
    if not self_host:
        return current
    port = url_port(current)
    # Test servers and a custom local listener keep the URL they already
    # use. The published tailnet sync port is 8443 unless configured.
    from switchbay.tailscale_serve import configured_local_sync_port
    if port != configured_local_sync_port():
        return current
    return f"https://{self_host}:{port}"


def sharing_origin(view: Mapping[str, Any] | None = None) -> str:
    if view is not None:
        value = str(view.get("server_url_origin") or "").strip()
        if value:
            return value
    from switchbay import app_settings
    return app_settings.get_sync_server_url_origin()
