"""Tailnet-only Tailscale Serve for the sync server and Live Preview.

Three local ports stay distinct:

- Switch Bay UI / daemon: ``127.0.0.1:8765`` — never published
- Sync server: ``127.0.0.1:8443`` — published on tailnet port ``8443``
  when sharing is configured
- Live Preview listener: ``127.0.0.1:8769`` — published on tailnet
  port ``8769`` when remote preview is on

A local listener and a tailnet Serve port with the same number are
separate, so local ``8443`` and tailnet ``8443`` do not clash. The
same is true of ``8769``. Different Serve ports are different browser
origins, so a preview page cannot call the daemon as if it were
same-origin. The preview port forwards only to the loopback preview
listener, never to the daemon.

Tailscale Funnel is refused. Nothing in this module builds a ``funnel``
command, and a configuration or ``serve status`` that turns Funnel on
for any port is rejected.

Environment (all optional; remote preview stays off until enabled):

- ``SWITCHBAY_TAILSCALE_SERVE`` — ``1`` / ``on`` / ``true`` / ``yes``
- ``SWITCHBAY_TAILSCALE_HOST`` — ``<machine>.<tailnet>.ts.net``
- ``SWITCHBAY_TAILSCALE_HOSTNAME`` and ``SWITCHBAY_TAILSCALE_TAILNET``
  when the full MagicDNS name is not set
- ``SWITCHBAY_TAILSCALE_SYNC_PORT`` — tailnet sync port, default ``8443``
- ``SWITCHBAY_TAILSCALE_PREVIEW_PORT`` — default ``8769`` (the tailnet
  HTTPS port; the loopback preview listener uses the same number by
  default)
- ``SWITCHBAY_SYNC_PORT`` — local sync server port, default ``8443``
- ``SWITCHBAY_TAILSCALE_USERS`` — optional comma-separated logins.
  Empty means any non-empty tailnet login is accepted.
- ``SWITCHBAY_TAILSCALE_FUNNEL`` — any enabling value is refused
- ``SWITCHBAY_TAILSCALE_UI_PORT`` — ignored for publishing. A leftover
  UI mapping on that port is still cleared or refused.
"""

from __future__ import annotations

import logging
import os
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlsplit

from .preview_labels import (
    COMPANION_ID_RE,
    DEFAULT_DAEMON_PORT,
    DEFAULT_PREVIEW_PORT,
    DEFAULT_SERVER_ID,
    DEFAULT_SYNC_PORT,
    DNS_LABEL_RE,
)

log = logging.getLogger("switchbay.tailscale_serve")

DEFAULT_SYNC_SERVE_PORT = 8443
DEFAULT_PREVIEW_SERVE_PORT = 8769
LEGACY_PREVIEW_SERVE_PORT = 8444
ENV_LOCAL_SYNC_PORT = "SWITCHBAY_SYNC_PORT"

ENV_ENABLE = "SWITCHBAY_TAILSCALE_SERVE"
ENV_HOST = "SWITCHBAY_TAILSCALE_HOST"
ENV_HOSTNAME = "SWITCHBAY_TAILSCALE_HOSTNAME"
ENV_TAILNET = "SWITCHBAY_TAILSCALE_TAILNET"
ENV_SYNC_PORT = "SWITCHBAY_TAILSCALE_SYNC_PORT"
ENV_PREVIEW_PORT = "SWITCHBAY_TAILSCALE_PREVIEW_PORT"
ENV_USERS = "SWITCHBAY_TAILSCALE_USERS"
ENV_FUNNEL = "SWITCHBAY_TAILSCALE_FUNNEL"
# Kept so an old environment cannot republish the UI. Publishing ignores
# the value; leftover UI mappings on that port are still handled.
ENV_UI_PORT = "SWITCHBAY_TAILSCALE_UI_PORT"

_ENABLE_VALUES = frozenset({"1", "true", "on", "yes"})
_FUNNEL_OFF = frozenset({"", "0", "false", "off", "no"})
_FUNNEL_WORDS = frozenset({"funnel"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def preview_port_migration_notice(old_port: int, new_port: int) -> str:
    """Owner notice after a leftover preview mapping moves to the new port."""
    return (
        f"Live Preview on the tailnet moved from port {old_port} to port {new_port}. "
        f"Use the tailnet preview URL on port {new_port}. The old {old_port} preview "
        "mapping was turned off."
    )


PREVIEW_PORT_MIGRATION_NOTICE = preview_port_migration_notice(
    LEGACY_PREVIEW_SERVE_PORT,
    DEFAULT_PREVIEW_SERVE_PORT,
)


class TailscaleServeError(ValueError):
    """Tailscale Serve configuration is invalid."""


class TailscaleFunnelRefused(TailscaleServeError):
    """Tailscale Funnel is never enabled for Switch Bay."""


@dataclass(frozen=True)
class TailscaleServeConfig:
    """One machine's tailnet Serve layout. ``active`` means preview was applied."""

    magic_dns_host: str
    preview_serve_port: int = DEFAULT_PREVIEW_SERVE_PORT
    sync_serve_port: int = DEFAULT_SYNC_SERVE_PORT
    daemon_port: int = DEFAULT_DAEMON_PORT
    local_preview_port: int = DEFAULT_PREVIEW_PORT
    local_sync_port: int = DEFAULT_SYNC_PORT
    active: bool = False
    sync_published: bool = False
    publish_preview: bool = True
    publish_sync: bool = False
    allowed_users: tuple[str, ...] = ()
    trusted_proxy: Callable[[Any], bool] | None = None
    notices: tuple[str, ...] = ()
    legacy_ui_port: int | None = None

    def __post_init__(self) -> None:
        host = normalize_magic_dns_host(self.magic_dns_host)
        object.__setattr__(self, "magic_dns_host", host)
        for name in (
            "preview_serve_port",
            "sync_serve_port",
            "daemon_port",
            "local_preview_port",
            "local_sync_port",
        ):
            _require_port(getattr(self, name), name)
        if self.legacy_ui_port is not None:
            _require_port(self.legacy_ui_port, "legacy_ui_port")
        if self.preview_serve_port == self.sync_serve_port:
            raise TailscaleServeError(
                "preview Serve port must differ from the sync Serve port "
                f"({self.sync_serve_port}) so they do not clash"
            )
        if self.local_preview_port == self.daemon_port:
            raise TailscaleServeError(
                "preview listener must not be the daemon port"
            )
        if self.local_sync_port == self.daemon_port:
            raise TailscaleServeError(
                "sync server must not use the daemon port"
            )
        if self.local_sync_port == self.local_preview_port:
            raise TailscaleServeError(
                "sync server must not use the preview listener port"
            )
        local_ports = {
            self.daemon_port,
            self.local_preview_port,
            self.local_sync_port,
        }
        if len(local_ports) != 3:
            raise TailscaleServeError(
                "UI, sync server, and Live Preview must use three distinct local ports"
            )

    @property
    def preview_origin(self) -> str:
        return f"https://{self.magic_dns_host}:{self.preview_serve_port}"

    @property
    def sync_origin(self) -> str:
        return f"https://{self.magic_dns_host}:{self.sync_serve_port}"

    @property
    def published(self) -> bool:
        return self.active or self.sync_published

    def preview_url(self, label: str, server_id: str | None = None) -> str:
        """Remote preview URL for one workspace server.

        ``/<label>/`` is the default server. ``/<label>/_sb/<id>/`` is a
        companion. The host is the tailnet preview origin, not
        ``<label>.localhost``.
        """
        cleaned = (label or "").strip().lower()
        if not DNS_LABEL_RE.fullmatch(cleaned):
            raise TailscaleServeError(f"preview label is not a DNS label: {label!r}")
        if server_id is None or server_id == DEFAULT_SERVER_ID:
            return f"{self.preview_origin}/{cleaned}/"
        if not COMPANION_ID_RE.fullmatch(server_id):
            raise TailscaleServeError(f"invalid companion server id: {server_id!r}")
        return f"{self.preview_origin}/{cleaned}/_sb/{server_id}/"


def normalize_magic_dns_host(value: str) -> str:
    """Return a lowercase ``<machine>.<tailnet>.ts.net`` host."""
    host = (value or "").strip().lower().rstrip(".")
    if not host or "://" in host or "/" in host or "\\" in host or "@" in host:
        raise TailscaleServeError(
            "Tailscale host must be a MagicDNS name without a scheme or path"
        )
    if ":" in host or any(c.isspace() for c in host):
        raise TailscaleServeError(
            "Tailscale host must not include a port"
        )
    if not host.endswith(".ts.net"):
        raise TailscaleServeError(
            "Tailscale host must be a tailnet MagicDNS name ending in .ts.net"
        )
    labels = host.split(".")
    # machine . tailnet . ts . net — at least four labels.
    if len(labels) < 4 or any(not _dns_label(label) for label in labels):
        raise TailscaleServeError(
            "Tailscale host must look like <machine>.<tailnet>.ts.net"
        )
    return host


def _dns_label(label: str) -> bool:
    return bool(DNS_LABEL_RE.fullmatch(label))


def _require_port(port: object, name: str) -> int:
    if name == "local_preview_port" and port == 0:
        raise TailscaleServeError(
            "Tailscale Serve needs a fixed preview listener port; "
            "ephemeral port 0 cannot be published on the tailnet"
        )
    if isinstance(port, bool) or not isinstance(port, int) or port < 1 or port > 65535:
        raise TailscaleServeError(f"invalid {name}: {port!r}")
    return port


def funnel_requested(value: object) -> bool:
    """True when *value* asks for Tailscale Funnel."""
    if value is True:
        return True
    if value is False or value is None:
        return False
    text = str(value).strip().lower()
    if text in _FUNNEL_OFF:
        return False
    return True


def reject_funnel(value: object, *, where: str) -> None:
    if funnel_requested(value):
        raise TailscaleFunnelRefused(
            f"Tailscale Funnel is refused ({where}); "
            "Switch Bay Serve stays on the tailnet"
        )


def configured_local_sync_port(env: Mapping[str, str] | None = None) -> int:
    """Local sync listener port from ``SWITCHBAY_SYNC_PORT`` or 8443."""
    source = os.environ if env is None else env
    raw = source.get(ENV_LOCAL_SYNC_PORT)
    if raw is None or not str(raw).strip():
        return DEFAULT_SYNC_PORT
    try:
        port = int(str(raw).strip())
    except ValueError as exc:
        raise TailscaleServeError(f"invalid {ENV_LOCAL_SYNC_PORT}: {raw!r}") from exc
    return _require_port(port, "local_sync_port")


def sharing_server_url() -> str:
    """Saved or policy sync server URL when sharing is configured."""
    try:
        from .sync.policy import effective
        view = effective()
    except Exception:  # noqa: BLE001 — Serve must not fail daemon start
        return ""
    if not view.get("enabled"):
        return ""
    return str(view.get("server_url") or "").strip()


def sharing_server_origin() -> str:
    """``settings`` when the owner saved the URL, ``invite`` when join copied it."""
    try:
        from .sync.policy import effective
        view = effective()
    except Exception:  # noqa: BLE001
        return ""
    return str(view.get("server_url_origin") or "").strip()


def _sharing_url_is_loopback(url: str) -> bool:
    parts = urlsplit((url or "").strip())
    host = (parts.hostname or "").lower().rstrip(".")
    return host in {"127.0.0.1", "localhost", "::1"}


def _optional_host_from_env(env: Mapping[str, str]) -> str | None:
    full = str(env.get(ENV_HOST) or "").strip()
    name = str(env.get(ENV_HOSTNAME) or "").strip()
    tailnet = str(env.get(ENV_TAILNET) or "").strip()
    if not full and not (name and tailnet):
        return None
    return _host_from_env(env)


def _host_from_sharing_url(url: str) -> str | None:
    raw = (url or "").strip()
    if not raw:
        return None
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower().rstrip(".")
    if not host.endswith(".ts.net"):
        return None
    try:
        return normalize_magic_dns_host(host)
    except TailscaleServeError:
        return None


def _read_self_magic_dns_host() -> str | None:
    """Return this node's MagicDNS name from ``tailscale status --json``."""
    try:
        completed = subprocess.run(
            ["tailscale", "status", "--json"],
            check=False,
            capture_output=True,
            timeout=20,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if completed.returncode != 0:
        return None
    import json
    try:
        payload = json.loads(completed.stdout.decode("utf-8") or "null")
    except (UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    self_info = payload.get("Self") or payload.get("self")
    dns = ""
    if isinstance(self_info, dict):
        dns = str(self_info.get("DNSName") or self_info.get("dnsName") or "")
    if not dns.strip():
        suffix = str(payload.get("MagicDNSSuffix") or payload.get("magicDNSSuffix") or "")
        hostname = ""
        if isinstance(self_info, dict):
            hostname = str(self_info.get("HostName") or self_info.get("hostName") or "")
        if hostname.strip() and suffix.strip():
            dns = f"{hostname.strip()}.{suffix.strip().rstrip('.')}"
    dns = dns.strip().rstrip(".")
    if not dns:
        return None
    try:
        return normalize_magic_dns_host(dns)
    except TailscaleServeError:
        return None


def this_machine_magic_dns_host(
    env: Mapping[str, str],
    *,
    self_host_reader: Callable[[], str | None] | None = None,
) -> str | None:
    """This machine's MagicDNS name from the environment, else Tailscale."""
    env_host = _optional_host_from_env(env)
    if env_host:
        return env_host
    reader = self_host_reader if self_host_reader is not None else _read_self_magic_dns_host
    learned = reader()
    if not learned:
        return None
    try:
        return normalize_magic_dns_host(learned)
    except TailscaleServeError:
        return None


def sharing_publish_host(
    sharing_url: str,
    env: Mapping[str, str],
    *,
    self_host_reader: Callable[[], str | None] | None = None,
    origin: str = "settings",
    active_relay: bool = False,
) -> str | None:
    """MagicDNS host to publish sync on, or ``None`` when this machine should not."""
    self_host = this_machine_magic_dns_host(env, self_host_reader=self_host_reader)
    if active_relay:
        return self_host
    url = (sharing_url or "").strip()
    if not url:
        return None
    url_tailnet = _host_from_sharing_url(url)
    if url_tailnet:
        # A tailnet URL is this machine only when it matches this node's
        # own MagicDNS name. Someone else's sync server must not publish
        # this machine's local listener.
        if not self_host or self_host != url_tailnet:
            return None
        return url_tailnet
    # A loopback URL saved in Settings means the sync server is on this
    # computer. The same URL copied from an invite does not identify the
    # host, so that case stays unpublished.
    if _sharing_url_is_loopback(url) and origin == "settings" and self_host:
        return self_host
    return None


def _legacy_ui_port_from_env(env: Mapping[str, str]) -> int | None:
    raw = str(env.get(ENV_UI_PORT) or "").strip()
    if not raw:
        return None
    try:
        return _require_port(int(raw), ENV_UI_PORT)
    except (TypeError, ValueError, TailscaleServeError):
        log.warning("ignoring invalid SWITCHBAY_TAILSCALE_UI_PORT %r", raw)
        return None


def config_from_environ(
    env: Mapping[str, str] | None = None,
    *,
    daemon_port: int = DEFAULT_DAEMON_PORT,
    local_preview_port: int | None = None,
    local_sync_port: int | None = None,
) -> TailscaleServeConfig | None:
    """Parse Serve settings. ``None`` when remote preview is off.

    An explicit Funnel request raises ``TailscaleFunnelRefused`` even
    when Serve itself is off. ``SWITCHBAY_TAILSCALE_UI_PORT`` is ignored
    for publishing: the UI is never published.
    """
    source = os.environ if env is None else env
    reject_funnel(source.get(ENV_FUNNEL), where=ENV_FUNNEL)
    enabled = str(source.get(ENV_ENABLE) or "").strip().lower() in _ENABLE_VALUES
    if not enabled:
        return None
    host = _host_from_env(source)
    preview_listener = (
        DEFAULT_PREVIEW_PORT if local_preview_port is None else int(local_preview_port)
    )
    sync_listener = (
        configured_local_sync_port(source)
        if local_sync_port is None
        else int(local_sync_port)
    )
    if str(source.get(ENV_UI_PORT) or "").strip():
        log.info(
            "SWITCHBAY_TAILSCALE_UI_PORT is ignored; the Switch Bay UI stays on loopback"
        )
    return TailscaleServeConfig(
        magic_dns_host=host,
        preview_serve_port=_port_from_env(
            source, ENV_PREVIEW_PORT, DEFAULT_PREVIEW_SERVE_PORT,
        ),
        sync_serve_port=_port_from_env(
            source, ENV_SYNC_PORT, DEFAULT_SYNC_SERVE_PORT,
        ),
        daemon_port=_require_port(int(daemon_port), "daemon_port"),
        local_preview_port=_require_port(preview_listener, "local_preview_port"),
        local_sync_port=_require_port(sync_listener, "local_sync_port"),
        allowed_users=_users_from_env(source),
        publish_preview=True,
        publish_sync=False,
        legacy_ui_port=_legacy_ui_port_from_env(source),
    )


def _users_from_env(env: Mapping[str, str]) -> tuple[str, ...]:
    from .tailscale_identity import valid_login

    raw = str(env.get(ENV_USERS) or "")
    users: list[str] = []
    for part in raw.split(","):
        item = part.strip().lower()
        if not item:
            continue
        if not valid_login(item):
            raise TailscaleServeError(f"invalid Tailscale user login: {part.strip()!r}")
        if item not in users:
            users.append(item)
    return tuple(users)


def config_from_spec(
    spec: Mapping[str, Any],
    *,
    daemon_port: int = DEFAULT_DAEMON_PORT,
    local_preview_port: int = DEFAULT_PREVIEW_PORT,
    local_sync_port: int = DEFAULT_SYNC_PORT,
) -> TailscaleServeConfig:
    """Build a config from a mapping. Funnel keys are refused."""
    for key in ("funnel", "allow_funnel", "AllowFunnel", "tailscale_funnel"):
        if key in spec:
            reject_funnel(spec.get(key), where=key)
    host = str(spec.get("host") or spec.get("magic_dns_host") or "")
    return TailscaleServeConfig(
        magic_dns_host=host,
        preview_serve_port=int(
            spec.get("preview_serve_port", spec.get("preview_port", DEFAULT_PREVIEW_SERVE_PORT))
        ),
        sync_serve_port=int(spec.get("sync_serve_port", DEFAULT_SYNC_SERVE_PORT)),
        daemon_port=int(spec.get("daemon_port", daemon_port)),
        local_preview_port=int(spec.get("local_preview_port", local_preview_port)),
        local_sync_port=int(spec.get("local_sync_port", local_sync_port)),
        publish_preview=bool(spec.get("publish_preview", True)),
        publish_sync=bool(spec.get("publish_sync", False)),
    )


def _host_from_env(env: Mapping[str, str]) -> str:
    full = str(env.get(ENV_HOST) or "").strip()
    if full:
        return full
    name = str(env.get(ENV_HOSTNAME) or "").strip()
    tailnet = str(env.get(ENV_TAILNET) or "").strip().rstrip(".")
    if not name or not tailnet:
        raise TailscaleServeError(
            "SWITCHBAY_TAILSCALE_HOST or SWITCHBAY_TAILSCALE_HOSTNAME "
            "and SWITCHBAY_TAILSCALE_TAILNET is required when Tailscale Serve is on"
        )
    if tailnet.endswith(".ts.net"):
        return f"{name}.{tailnet}"
    return f"{name}.{tailnet}.ts.net"


def _port_from_env(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        port = int(str(raw).strip())
    except ValueError as exc:
        raise TailscaleServeError(f"invalid {name}: {raw!r}") from exc
    return _require_port(port, name)


def validate_serve_target(target: str, *, kind: str, daemon_port: int) -> str:
    """Return a normalized loopback target, or raise.

    A preview target whose port is the daemon port is refused. Funnel
    never appears in a target. UI publishing is refused.
    """
    if kind == "funnel":
        raise TailscaleFunnelRefused(
            "Tailscale Funnel is refused; serve targets stay on the tailnet"
        )
    if kind == "ui":
        raise TailscaleServeError(
            "the Switch Bay UI is never published on the tailnet"
        )
    if kind not in {"preview", "sync"}:
        raise TailscaleServeError(f"unknown serve kind: {kind!r}")
    raw = (target or "").strip()
    if any(word in raw.lower() for word in _FUNNEL_WORDS):
        raise TailscaleFunnelRefused(
            "Tailscale Funnel is refused; serve targets stay on the tailnet"
        )
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if parts.scheme != "http" or host != "127.0.0.1" or parts.port is None:
        raise TailscaleServeError(
            f"{kind} serve target must be http://127.0.0.1:<port>, got {target!r}"
        )
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise TailscaleServeError(
            f"{kind} serve target must not include a path, got {target!r}"
        )
    if kind == "preview" and parts.port == daemon_port:
        raise TailscaleServeError(
            "preview Tailscale Serve must forward to the preview listener, "
            f"not the daemon :{daemon_port}"
        )
    if kind == "sync" and parts.port == daemon_port:
        raise TailscaleServeError(
            "sync Tailscale Serve must not forward to the daemon "
            f":{daemon_port}"
        )
    return f"http://127.0.0.1:{parts.port}"


def serve_argv(serve_port: int, target: str) -> list[str]:
    """One ``tailscale serve`` argv. The subcommand is always ``serve``."""
    _require_port(serve_port, "serve_port")
    if any(word in target.lower() for word in _FUNNEL_WORDS):
        raise TailscaleFunnelRefused(
            "Tailscale Funnel is refused; not building a funnel command"
        )
    argv = ["tailscale", "serve", "--bg", f"--https={serve_port}", target]
    assert_serve_argv(argv)
    return argv


def assert_serve_argv(argv: list[str]) -> None:
    """Refuse anything that is not a tailnet ``tailscale serve`` command."""
    if not argv or argv[0] != "tailscale":
        raise TailscaleServeError(f"refusing command: {argv!r}")
    lowered = [part.lower() for part in argv]
    if any(
        part == "funnel" or part.startswith("--funnel") or "funnel" in part
        for part in lowered
    ):
        raise TailscaleFunnelRefused(
            "Tailscale Funnel is refused; Switch Bay never runs tailscale funnel"
        )
    if "serve" not in lowered:
        raise TailscaleServeError(f"refusing non-serve command: {argv!r}")
    if lowered[1] != "serve":
        raise TailscaleServeError(f"refusing command: {argv!r}")


def serve_plan(config: TailscaleServeConfig) -> list[list[str]]:
    """Sync and preview forwards. Never the UI.

    The preview command's target port is ``config.local_preview_port``
    and is rejected when that port is the daemon. The sync command
    forwards to ``config.local_sync_port``.
    """
    if config.preview_serve_port == config.sync_serve_port:
        raise TailscaleServeError(
            "preview Serve port must differ from the sync Serve port"
        )
    commands: list[list[str]] = []
    if config.publish_sync:
        sync_target = validate_serve_target(
            f"http://127.0.0.1:{config.local_sync_port}",
            kind="sync",
            daemon_port=config.daemon_port,
        )
        commands.append(serve_argv(config.sync_serve_port, sync_target))
    if config.publish_preview:
        preview_target = validate_serve_target(
            f"http://127.0.0.1:{config.local_preview_port}",
            kind="preview",
            daemon_port=config.daemon_port,
        )
        if urlsplit(preview_target).port == config.daemon_port:
            raise TailscaleServeError(
                "preview Tailscale Serve must not forward to the daemon"
            )
        commands.append(serve_argv(config.preview_serve_port, preview_target))
    for command in commands:
        assert_serve_argv(command)
        if command[-1] == f"http://127.0.0.1:{config.daemon_port}":
            raise TailscaleServeError(
                "Switch Bay must not publish the UI daemon on the tailnet"
            )
    if config.publish_preview:
        preview_argv = commands[-1]
        preview_target = f"http://127.0.0.1:{config.local_preview_port}"
        if preview_argv[-1] != preview_target:
            raise TailscaleServeError("preview serve command target was rewritten")
        if urlsplit(preview_argv[-1]).port == config.daemon_port:
            raise TailscaleServeError(
                "preview Tailscale Serve must not forward to the daemon"
            )
    return commands


def _funnel_blocks(status: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    found: list[Mapping[str, Any]] = []
    for key in ("AllowFunnel", "allowFunnel"):
        block = status.get(key)
        if isinstance(block, dict):
            found.append(block)
    for nest in ("ServeConfig", "serveConfig", "serve"):
        inner = status.get(nest)
        if isinstance(inner, dict):
            found.extend(_funnel_blocks(inner))
    return found


def _port_of_key(key: str) -> int | None:
    text = str(key).strip()
    if text.isdigit():
        port = int(text)
        return port if 1 <= port <= 65535 else None
    if ":" in text:
        tail = text.rsplit(":", 1)[-1].strip()
        if tail.isdigit():
            port = int(tail)
            return port if 1 <= port <= 65535 else None
    return None


def assert_tailnet_only(
    status: Mapping[str, Any],
    *,
    preview_port: int,
    daemon_port: int = DEFAULT_DAEMON_PORT,
    sync_port: int = DEFAULT_SYNC_SERVE_PORT,
) -> None:
    """Raise when Funnel is on, or preview proxies to the daemon or sync server."""
    del sync_port
    for block in _funnel_blocks(status):
        for key, enabled in block.items():
            if not enabled:
                continue
            raise TailscaleFunnelRefused(
                f"Tailscale Funnel is enabled for {key}; "
                "Switch Bay refuses Funnel on any port"
            )
    _assert_preview_proxy_not_daemon(
        status, preview_port=preview_port, daemon_port=daemon_port,
    )


def _web_tables(status: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    tables: list[Mapping[str, Any]] = []
    web = status.get("Web")
    if isinstance(web, dict):
        tables.append(web)
    for nest in ("ServeConfig", "serveConfig", "serve"):
        inner = status.get(nest)
        if isinstance(inner, dict):
            nested = inner.get("Web")
            if isinstance(nested, dict):
                tables.append(nested)
    return tables


def serve_proxy_target(
    status: Mapping[str, Any],
    *,
    serve_port: int,
) -> str | None:
    """Return the current Serve proxy target for *serve_port*, if reported."""
    for web in _web_tables(status):
        for hostport, site in web.items():
            port = _port_of_key(str(hostport))
            if port != serve_port or not isinstance(site, dict):
                continue
            handlers = site.get("Handlers") or site.get("handlers") or {}
            if not isinstance(handlers, dict):
                continue
            for handler in handlers.values():
                if not isinstance(handler, dict):
                    continue
                proxy = str(handler.get("Proxy") or handler.get("proxy") or "")
                if proxy:
                    return proxy
    return None


def preview_proxy_target(
    status: Mapping[str, Any],
    *,
    preview_port: int,
) -> str | None:
    """Return the current preview-port proxy target, if Serve reports one."""
    return serve_proxy_target(status, serve_port=preview_port)


def _loopback_target_port(proxy: str | None) -> int | None:
    if not proxy:
        return None
    parts = urlsplit(proxy.rstrip("/"))
    host = (parts.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS and host != "127.0.0.1":
        return None
    return parts.port


def _targets_port(proxy: str | None, port: int) -> bool:
    return _loopback_target_port(proxy) == port


def _assert_preview_proxy_not_daemon(
    status: Mapping[str, Any],
    *,
    preview_port: int,
    daemon_port: int,
) -> None:
    proxy = preview_proxy_target(status, preview_port=preview_port)
    if not proxy:
        return
    if _targets_port(proxy, daemon_port) or urlsplit(proxy).port == daemon_port:
        raise TailscaleServeError(
            "preview Tailscale Serve must not forward to the daemon "
            f"(:{daemon_port})"
        )


def assert_preview_mapping_available(
    status: Mapping[str, Any],
    config: TailscaleServeConfig,
) -> None:
    """Refuse to replace a preview-port mapping that is not our listener."""
    wanted_port = config.local_preview_port
    current = preview_proxy_target(status, preview_port=config.preview_serve_port)
    if current is None:
        return
    if _targets_port(current, wanted_port):
        return
    if _targets_port(current, config.daemon_port):
        return
    raise TailscaleServeError(
        f"tailnet port {config.preview_serve_port} already proxies to {current}; "
        "refusing to replace that mapping"
    )


def assert_sync_mapping_available(
    status: Mapping[str, Any],
    config: TailscaleServeConfig,
) -> None:
    """Refuse to replace a sync-port mapping that is not ours or a leftover UI."""
    current = serve_proxy_target(status, serve_port=config.sync_serve_port)
    if current is None:
        return
    if _targets_port(current, config.local_sync_port):
        return
    if _targets_port(current, config.daemon_port):
        return
    raise TailscaleServeError(
        f"tailnet port {config.sync_serve_port} already proxies to {current}; "
        "refusing to replace that mapping"
    )


def config_from_app(app: object) -> TailscaleServeConfig | None:
    """Active Serve config stashed on the daemon app, if any."""
    getter = getattr(app, "get", None)
    if not callable(getter):
        return None
    cfg = getter("tailscale_serve")
    if isinstance(cfg, TailscaleServeConfig) and cfg.active:
        return cfg
    return None


def split_host_header(value: str | None) -> tuple[str, int | None] | None:
    """``(hostname, port)`` from a Host header. ``None`` when malformed."""
    raw = (value or "").strip()
    if not raw or any(c in raw for c in " \t\r\n/\\"):
        return None
    parts = urlsplit("//" + raw)
    host = (parts.hostname or "").lower()
    if not host:
        return None
    return host, parts.port


def host_is_tailnet(host_header: str | None, config: TailscaleServeConfig) -> bool:
    """True when *host_header* is this machine's tailnet MagicDNS name."""
    parsed = split_host_header(host_header)
    if parsed is None:
        return False
    host, _port = parsed
    return host == config.magic_dns_host


def host_is_ui(host_header: str | None, config: TailscaleServeConfig) -> bool:
    """The UI is never served on the tailnet, so this is always false."""
    del host_header, config
    return False


def origin_is_ui(origin: str | None, config: TailscaleServeConfig) -> bool:
    """The UI is never served on the tailnet, so this is always false."""
    del origin, config
    return False


def _run_argv(argv: list[str]) -> int:
    assert_serve_argv(argv)
    try:
        completed = subprocess.run(
            argv,
            check=False,
            capture_output=True,
            timeout=20,
        )
    except FileNotFoundError:
        return 127
    except subprocess.TimeoutExpired:
        return 124
    return int(completed.returncode)


def _read_serve_status() -> Mapping[str, Any] | None:
    try:
        completed = subprocess.run(
            ["tailscale", "serve", "status", "--json"],
            check=False,
            capture_output=True,
            timeout=20,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if completed.returncode != 0:
        return None
    import json
    try:
        payload = json.loads(completed.stdout.decode("utf-8") or "null")
    except (UnicodeError, json.JSONDecodeError):
        return None
    if isinstance(payload, dict):
        return payload
    return None


def serve_off_argv(serve_port: int) -> list[str]:
    """Turn off one Switch Bay Serve port. Never a Funnel command."""
    _require_port(serve_port, "serve_port")
    argv = ["tailscale", "serve", f"--https={serve_port}", "off"]
    assert_serve_argv(argv)
    return argv


def _mapping_is_ours(
    status: Mapping[str, Any] | None,
    *,
    serve_port: int,
    local_port: int,
) -> bool:
    if not isinstance(status, Mapping):
        return False
    current = serve_proxy_target(status, serve_port=serve_port)
    return _targets_port(current, local_port)


def deactivate_tailscale_serve(
    config: TailscaleServeConfig,
    *,
    run: Callable[[list[str]], int] | None = None,
    status_reader: Callable[[], Mapping[str, Any] | None] | None = None,
) -> None:
    """Remove Serve mappings this process published.

    A mapping that belongs to something else is left in place.
    """
    runner = run if run is not None else _run_argv
    reader = status_reader if status_reader is not None else _read_serve_status
    status = reader()
    if not isinstance(status, Mapping):
        log.warning(
            "tailscale serve status unavailable; leaving Serve mappings in place"
        )
        return
    ports: list[tuple[int, int]] = []
    if config.active:
        ports.append((config.preview_serve_port, config.local_preview_port))
    if config.sync_published:
        ports.append((config.sync_serve_port, config.local_sync_port))
    for serve_port, local_port in ports:
        if not _mapping_is_ours(
            status, serve_port=serve_port, local_port=local_port,
        ):
            current = serve_proxy_target(status, serve_port=serve_port)
            if current is not None:
                log.warning(
                    "leaving tailnet port %s in place; it proxies to %s",
                    serve_port,
                    current,
                )
                continue
        command = serve_off_argv(serve_port)
        code = runner(command)
        if code != 0:
            log.warning(
                "tailscale serve off exited %s for port %s",
                code,
                serve_port,
            )


def _status_allows_serve(
    status: Mapping[str, Any] | None,
    config: TailscaleServeConfig,
) -> bool:
    if not isinstance(status, Mapping):
        log.warning("tailscale serve status unavailable; remote serve stays off")
        return False
    try:
        assert_tailnet_only(
            status,
            preview_port=config.preview_serve_port,
            daemon_port=config.daemon_port,
            sync_port=config.sync_serve_port,
        )
        if config.publish_preview:
            current_preview = preview_proxy_target(
                status, preview_port=config.preview_serve_port,
            )
            if not _targets_port(current_preview, config.daemon_port):
                assert_preview_mapping_available(status, config)
        if config.publish_sync:
            assert_sync_mapping_available(status, config)
        _assert_legacy_ui_mapping_safe(status, config)
    except TailscaleFunnelRefused:
        log.error(
            "Tailscale Funnel is enabled; remote serve stays off and "
            "no Serve mapping is left published"
        )
        return False
    except TailscaleServeError as exc:
        log.error("tailscale serve status rejected: %s", exc)
        return False
    return True


def _assert_legacy_ui_mapping_safe(
    status: Mapping[str, Any],
    config: TailscaleServeConfig,
) -> None:
    ports = {config.sync_serve_port}
    if config.legacy_ui_port is not None:
        ports.add(config.legacy_ui_port)
    ports.add(LEGACY_PREVIEW_SERVE_PORT)
    for port in ports:
        current = serve_proxy_target(status, serve_port=port)
        if current is None:
            continue
        if _targets_port(current, config.daemon_port):
            continue
        if port == config.sync_serve_port and _targets_port(current, config.local_sync_port):
            continue
        if port == config.preview_serve_port and _targets_port(
            current, config.local_preview_port,
        ):
            continue
        if port == LEGACY_PREVIEW_SERVE_PORT and _targets_port(
            current, config.local_preview_port,
        ):
            continue
        if port == config.legacy_ui_port and (
            _targets_port(current, config.local_sync_port)
            or _targets_port(current, config.local_preview_port)
        ):
            continue
        if port in {config.sync_serve_port, config.legacy_ui_port}:
            raise TailscaleServeError(
                f"tailnet port {port} already proxies to {current}; "
                "refusing to replace that mapping"
            )
        # A foreign mapping on the old preview port 8444 is left alone.


def _status_serve_ports(status: Mapping[str, Any]) -> tuple[int, ...]:
    ports: list[int] = []
    for web in _web_tables(status):
        for hostport in web:
            port = _port_of_key(str(hostport))
            if port is not None and port not in ports:
                ports.append(port)
    return tuple(ports)


def _turn_off_leftover_ui_mappings(
    status: Mapping[str, Any],
    *,
    daemon_port: int,
    runner: Callable[[list[str]], int],
    extra_ports: tuple[int, ...] = (),
) -> None:
    """Turn off Serve mappings whose target is the local UI daemon."""
    ports: list[int] = []
    for port in (*extra_ports, *_status_serve_ports(status)):
        if port not in ports:
            ports.append(port)
    for port in ports:
        current = serve_proxy_target(status, serve_port=port)
        if not _targets_port(current, daemon_port):
            continue
        command = serve_off_argv(port)
        code = runner(command)
        if code != 0:
            log.error(
                "could not turn off leftover UI mapping on tailnet port %s",
                port,
            )
        else:
            log.info(
                "turned off leftover UI mapping on tailnet port %s; "
                "the UI is never published",
                port,
            )


def _ui_mapping_ports(config: TailscaleServeConfig) -> tuple[int, ...]:
    ports = [config.sync_serve_port, LEGACY_PREVIEW_SERVE_PORT, config.preview_serve_port]
    if config.legacy_ui_port is not None:
        ports.append(config.legacy_ui_port)
    seen: list[int] = []
    for port in ports:
        if port not in seen:
            seen.append(port)
    return tuple(seen)


def _clear_or_replace_ui_mapping(
    status: Mapping[str, Any],
    config: TailscaleServeConfig,
    *,
    serve_port: int,
    runner: Callable[[list[str]], int],
) -> None:
    current = serve_proxy_target(status, serve_port=serve_port)
    if not _targets_port(current, config.daemon_port):
        return
    # Turn the leftover UI mapping off first. Publishing, when allowed,
    # happens afterwards so a later refusal cannot leave an untracked
    # sync or preview mapping behind.
    command = serve_off_argv(serve_port)
    code = runner(command)
    if code != 0:
        raise TailscaleServeError(
            f"could not turn off leftover UI mapping on tailnet port {serve_port}"
        )
    log.info(
        "turned off leftover UI mapping on tailnet port %s; the UI is never published",
        serve_port,
    )


def _migrate_legacy_preview_mapping(
    status: Mapping[str, Any],
    config: TailscaleServeConfig,
    *,
    runner: Callable[[list[str]], int],
) -> tuple[str, ...]:
    if not config.publish_preview:
        return ()
    if config.preview_serve_port == LEGACY_PREVIEW_SERVE_PORT:
        return ()
    current = serve_proxy_target(status, serve_port=LEGACY_PREVIEW_SERVE_PORT)
    if current is None:
        return ()
    if not _targets_port(current, config.local_preview_port):
        log.warning(
            "leaving tailnet port %s in place; it proxies to %s",
            LEGACY_PREVIEW_SERVE_PORT,
            current,
        )
        return ()
    command = serve_off_argv(LEGACY_PREVIEW_SERVE_PORT)
    code = runner(command)
    if code != 0:
        raise TailscaleServeError(
            "could not turn off the old Live Preview mapping on tailnet port 8444"
        )
    notice = preview_port_migration_notice(
        LEGACY_PREVIEW_SERVE_PORT, config.preview_serve_port,
    )
    log.warning(notice)
    return (notice,)


def _build_runtime_config(
    *,
    daemon_port: int,
    local_preview_port: int | None,
    local_sync_port: int | None,
    env: Mapping[str, str],
    sharing_url: str,
    self_host_reader: Callable[[], str | None] | None = None,
    sharing_origin: str = "settings",
    active_relay: bool = False,
) -> TailscaleServeConfig | None:
    preview_config = config_from_environ(
        env,
        daemon_port=daemon_port,
        local_preview_port=local_preview_port,
        local_sync_port=local_sync_port,
    )
    publish_preview = preview_config is not None
    host = preview_config.magic_dns_host if preview_config is not None else None
    publish_host = sharing_publish_host(
        sharing_url,
        env,
        self_host_reader=self_host_reader,
        origin=sharing_origin,
        active_relay=active_relay,
    )
    publish_sync = publish_host is not None
    if publish_sync and host is None:
        host = publish_host
    if host is None:
        return preview_config
    if preview_config is not None and publish_host and preview_config.magic_dns_host != publish_host:
        publish_sync = False
    sync_listener = (
        configured_local_sync_port(env)
        if local_sync_port is None
        else int(local_sync_port)
    )
    preview_listener = (
        DEFAULT_PREVIEW_PORT if local_preview_port is None else int(local_preview_port)
    )
    # Sharing can publish while the preview listener is still ephemeral.
    # Port 0 cannot be published, and it is unused unless preview is on.
    if preview_listener == 0 and not publish_preview:
        preview_listener = DEFAULT_PREVIEW_PORT
    if preview_config is not None:
        return replace(
            preview_config,
            publish_preview=True,
            publish_sync=publish_sync,
            local_sync_port=_require_port(sync_listener, "local_sync_port"),
        )
    if not publish_sync:
        return None
    return TailscaleServeConfig(
        magic_dns_host=host,
        preview_serve_port=_port_from_env(
            env, ENV_PREVIEW_PORT, DEFAULT_PREVIEW_SERVE_PORT,
        ),
        sync_serve_port=_port_from_env(
            env, ENV_SYNC_PORT, DEFAULT_SYNC_SERVE_PORT,
        ),
        daemon_port=_require_port(int(daemon_port), "daemon_port"),
        local_preview_port=_require_port(preview_listener, "local_preview_port"),
        local_sync_port=_require_port(sync_listener, "local_sync_port"),
        allowed_users=_users_from_env(env),
        publish_preview=False,
        publish_sync=True,
        legacy_ui_port=_legacy_ui_port_from_env(env),
    )


def activate_tailscale_serve(
    *,
    daemon_port: int,
    local_preview_port: int | None = None,
    local_sync_port: int | None = None,
    env: Mapping[str, str] | None = None,
    run: Callable[[list[str]], int] | None = None,
    status_reader: Callable[[], Mapping[str, Any] | None] | None = None,
    sharing_url: str | None = None,
    self_host_reader: Callable[[], str | None] | None = None,
    sharing_origin: str | None = None,
    active_relay: bool = False,
) -> TailscaleServeConfig | None:
    """Publish tailnet sync and Live Preview when each is configured.

    Funnel configuration raises. Status is read before any mapping is
    applied. Funnel already on any port refuses without publishing.
    A leftover UI mapping is replaced or turned off so the UI is never
    left reachable. A foreign mapping is refused and reported. Funnel
    found after apply tears Switch Bay mappings down. A missing
    ``tailscale`` binary or a failed command leaves Serve inactive so
    the local UI still runs.
    """
    source = os.environ if env is None else env
    reject_funnel(source.get(ENV_FUNNEL), where=ENV_FUNNEL)
    url = sharing_server_url() if sharing_url is None else str(sharing_url or "").strip()
    origin = sharing_server_origin() if sharing_origin is None else str(sharing_origin or "")
    if sharing_url is not None and sharing_origin is None:
        origin = "settings"
    config = _build_runtime_config(
        daemon_port=daemon_port,
        local_preview_port=local_preview_port,
        local_sync_port=local_sync_port,
        env=source,
        sharing_url=url,
        self_host_reader=self_host_reader,
        sharing_origin=origin or "settings",
        active_relay=active_relay,
    )
    runner = run if run is not None else _run_argv
    reader = status_reader if status_reader is not None else _read_serve_status
    if config is None:
        _cleanup_leftover_ui_without_publish(
            daemon_port=daemon_port,
            env=source,
            runner=runner,
            reader=reader,
        )
        return None
    commands = serve_plan(config)
    status = reader()
    if isinstance(status, Mapping):
        try:
            assert_tailnet_only(
                status,
                preview_port=config.preview_serve_port,
                daemon_port=config.daemon_port,
                sync_port=config.sync_serve_port,
            )
        except TailscaleFunnelRefused:
            log.error(
                "Tailscale Funnel is enabled; remote serve stays off and "
                "no Serve mapping is left published"
            )
            _turn_off_leftover_ui_mappings(
                status,
                daemon_port=config.daemon_port,
                runner=runner,
                extra_ports=_ui_mapping_ports(config),
            )
            return replace(config, active=False, sync_published=False)
        except TailscaleServeError:
            # Leftover UI on the preview port is handled below.
            if not _targets_port(
                preview_proxy_target(status, preview_port=config.preview_serve_port),
                config.daemon_port,
            ):
                log.error("tailscale serve status rejected")
                return replace(config, active=False, sync_published=False)
        try:
            for port in _ui_mapping_ports(config):
                _clear_or_replace_ui_mapping(
                    status, config, serve_port=port, runner=runner,
                )
        except TailscaleServeError as exc:
            log.error("tailscale serve status rejected: %s", exc)
            return replace(config, active=False, sync_published=False)
        status = reader()
    if not _status_allows_serve(status, config):
        if isinstance(status, Mapping):
            try:
                for port in _ui_mapping_ports(config):
                    _clear_or_replace_ui_mapping(
                        status,
                        replace(config, publish_sync=False, publish_preview=False),
                        serve_port=port,
                        runner=runner,
                    )
            except TailscaleServeError as exc:
                log.error("leftover UI mapping was not cleared: %s", exc)
        return replace(config, active=False, sync_published=False)
    notices: list[str] = []
    applied_preview = False
    applied_sync = False
    for command in commands:
        code = runner(command)
        if code != 0:
            log.warning("tailscale serve exited %s for %s", code, command)
            if applied_preview or applied_sync:
                deactivate_tailscale_serve(
                    replace(
                        config,
                        active=applied_preview,
                        sync_published=applied_sync,
                    ),
                    run=runner,
                    status_reader=reader,
                )
            return replace(config, active=False, sync_published=False)
        if f"--https={config.sync_serve_port}" in command:
            applied_sync = True
        if f"--https={config.preview_serve_port}" in command:
            applied_preview = True
    after = reader()
    if isinstance(after, Mapping):
        sync_now = serve_proxy_target(after, serve_port=config.sync_serve_port)
        preview_now = preview_proxy_target(after, preview_port=config.preview_serve_port)
        if _targets_port(sync_now, config.daemon_port) or _targets_port(
            preview_now, config.daemon_port,
        ):
            log.error("the Switch Bay UI is still mapped on the tailnet")
            deactivate_tailscale_serve(
                replace(config, active=applied_preview, sync_published=applied_sync),
                run=runner,
                status_reader=reader,
            )
            return replace(config, active=False, sync_published=False)
    if not _status_allows_serve(after, config):
        deactivate_tailscale_serve(
            replace(config, active=applied_preview, sync_published=applied_sync),
            run=runner,
            status_reader=reader,
        )
        if isinstance(after, Mapping):
            _turn_off_leftover_ui_mappings(
                after,
                daemon_port=config.daemon_port,
                runner=runner,
                extra_ports=_ui_mapping_ports(config),
            )
        return replace(config, active=False, sync_published=False)
    if isinstance(after, Mapping):
        try:
            notices.extend(
                _migrate_legacy_preview_mapping(after, config, runner=runner)
            )
        except TailscaleServeError as exc:
            log.error("preview port migration failed: %s", exc)
    published = replace(
        config,
        active=applied_preview,
        sync_published=applied_sync,
        notices=tuple(notices),
    )
    log.info(
        "tailscale serve preview=%s sync=%s (UI stays on 127.0.0.1:%s)",
        published.preview_origin if published.active else "off",
        published.sync_origin if published.sync_published else "off",
        published.daemon_port,
    )
    for notice in published.notices:
        log.warning(notice)
    return published


def _cleanup_leftover_ui_without_publish(
    *,
    daemon_port: int,
    env: Mapping[str, str],
    runner: Callable[[list[str]], int],
    reader: Callable[[], Mapping[str, Any] | None],
) -> None:
    status = reader()
    if not isinstance(status, Mapping):
        return
    try:
        assert_tailnet_only(
            status,
            preview_port=DEFAULT_PREVIEW_SERVE_PORT,
            daemon_port=daemon_port,
        )
    except TailscaleFunnelRefused:
        log.error(
            "Tailscale Funnel is enabled; leftover UI mappings are still turned off"
        )
    except TailscaleServeError:
        pass
    host = _optional_host_from_env(env) or "switchbay.example.ts.net"
    try:
        host = normalize_magic_dns_host(host)
    except TailscaleServeError:
        host = "switchbay.example.ts.net"
    config = TailscaleServeConfig(
        magic_dns_host=host,
        daemon_port=daemon_port,
        publish_preview=False,
        publish_sync=False,
        legacy_ui_port=_legacy_ui_port_from_env(env),
        local_sync_port=configured_local_sync_port(env),
    )
    try:
        _turn_off_leftover_ui_mappings(
            status,
            daemon_port=daemon_port,
            runner=runner,
            extra_ports=_ui_mapping_ports(config),
        )
        for port in _ui_mapping_ports(config):
            current = serve_proxy_target(status, serve_port=port)
            if current is None or _targets_port(current, daemon_port):
                continue
            if port in {config.sync_serve_port, config.legacy_ui_port} and not (
                _targets_port(current, config.local_sync_port)
                or _targets_port(current, config.local_preview_port)
            ):
                log.error(
                    "tailnet port %s already proxies to %s; refusing to replace that mapping",
                    port,
                    current,
                )
    except TailscaleServeError as exc:
        log.error("leftover UI mapping was not cleared: %s", exc)


def refresh_tailscale_serve(
    app: object,
    *,
    env: Mapping[str, str] | None = None,
    run: Callable[[list[str]], int] | None = None,
    status_reader: Callable[[], Mapping[str, Any] | None] | None = None,
    sharing_url: str | None = None,
    self_host_reader: Callable[[], str | None] | None = None,
    sharing_origin: str | None = None,
    active_relay: bool | None = None,
) -> TailscaleServeConfig | None:
    """Re-apply Serve after sharing settings change."""
    getter = getattr(app, "get", None)
    setter = getattr(app, "__setitem__", None)
    if not callable(getter) or not callable(setter):
        return None
    daemon_port = getter("daemon_port") or DEFAULT_DAEMON_PORT
    preview_port = getter("preview_port")
    previous = getter("tailscale_runtime")
    if isinstance(previous, TailscaleServeConfig) and previous.published:
        deactivate_tailscale_serve(
            previous, run=run, status_reader=status_reader,
        )
    relay = bool(getter("sync_active_relay")) if active_relay is None else bool(active_relay)
    config = activate_tailscale_serve(
        daemon_port=int(daemon_port),
        local_preview_port=int(preview_port) if preview_port else None,
        env=env,
        run=run,
        status_reader=status_reader,
        sharing_url=sharing_url,
        self_host_reader=self_host_reader,
        sharing_origin=sharing_origin,
        active_relay=relay,
    )
    setter("tailscale_runtime", config)
    preview_cfg = config if isinstance(config, TailscaleServeConfig) and config.active else None
    setter("tailscale_serve", preview_cfg)
    notices = list(config.notices) if isinstance(config, TailscaleServeConfig) else []
    setter("tailscale_notices", notices)
    return config
