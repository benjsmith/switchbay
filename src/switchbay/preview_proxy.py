"""Isolated Live Preview reverse proxy on loopback port 8769.

The Switchbay daemon stays on :8765. Preview apps run on a separate
``aiohttp.web.Application`` bound to ``127.0.0.1:8769`` so each
workspace gets its own origin (``http://<label>.localhost:8769/``).
Companion servers mount under the reserved ``/_sb/<id>/`` prefix.

This module is the reusable foundation: label/origin helpers, the
preview listener, cookie and header hygiene, the daemon-side
preview-origin refusal middleware, and a loopback static file
server. Daemon route wiring lives in a follow-up change.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import mimetypes
import re
from collections.abc import Awaitable, Callable, Collection, Mapping, MutableMapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import unquote, urlsplit, urlunsplit

from aiohttp import (
    ClientSession,
    ClientTimeout,
    ClientWSTimeout,
    WSMsgType,
    hdrs,
    web,
)
from multidict import CIMultiDict

log = logging.getLogger("switchbay.preview_proxy")

DEFAULT_PREVIEW_PORT = 8769
DEFAULT_DAEMON_PORT = 8765
DEFAULT_SERVER_ID = "default"
COMPANION_PREFIX = "/_sb"

DEFAULT_PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=()"

# Hop-by-hop headers (RFC 2616 §13.5.1) plus Host/Content-Length which
# the proxy rewrites. ``upgrade`` is stripped on ordinary HTTP responses
# and re-negotiated only for WebSocket forwarding.
_HOP_BY_HOP = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
})

# Request headers the proxy always sets itself.
_REQUEST_DROP = _HOP_BY_HOP | frozenset({
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-forwarded-for",
})

# Daemon session cookies must never ride a preview request upstream.
# Switchbay currently authenticates by loopback Origin, not cookies;
# these names are refused anyway so a later cookie cannot leak.
_DAEMON_COOKIE_NAMES = frozenset({
    "switchbay_session",
    "sb_session",
    "switchbay",
    "session",
})

_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_COMPANION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
_HOST_PORT_RE = re.compile(r"^(?P<host>\[[^\]]+\]|[^:]+?)(?::(?P<port>\d{1,5}))?$")

SERVER_STATES = frozenset({
    "running",
    "stopped",
    "starting",
    "failed",
    "not_approved",
})

HtmlTransform = Callable[[str], str]


class PreviewProxyError(ValueError):
    """Raised when preview proxy configuration is invalid."""


class UpstreamNotLoopback(PreviewProxyError):
    """Raised when a preview upstream is not a loopback address."""


@dataclass(frozen=True)
class PreviewTarget:
    """Resolved upstream for one workspace server.

    ``upstream_url`` is ``http://127.0.0.1:<port>`` while the server is
    reachable. ``permissions_policy`` overrides the default locked-down
    policy when the user has approved extra capabilities.
    ``html_transform`` is the optional hook for the future opt-in error
    bridge; it runs only on ``text/html`` bodies.
    """

    upstream_url: str | None
    state: str
    permissions_policy: str | None = None
    html_transform: HtmlTransform | None = None

    def __post_init__(self) -> None:
        if self.state not in SERVER_STATES:
            raise PreviewProxyError(f"unknown preview server state: {self.state!r}")


class PreviewResolver(Protocol):
    """Lookup ``(workspace_label, server_id)`` for the preview listener."""

    def workspace_known(self, workspace_label: str) -> bool:
        """True iff *workspace_label* is a registered preview workspace."""

    def resolve(self, workspace_label: str, server_id: str) -> PreviewTarget | None:
        """Return the target for *server_id* (``\"default\"`` or a companion)."""


@dataclass
class DictPreviewResolver:
    """In-memory resolver used by tests and the future daemon registry."""

    workspaces: set[str] = field(default_factory=set)
    servers: dict[tuple[str, str], PreviewTarget] = field(default_factory=dict)

    def add_workspace(self, workspace_label: str) -> None:
        self.workspaces.add(workspace_label)

    def set_server(
        self,
        workspace_label: str,
        server_id: str,
        target: PreviewTarget,
    ) -> None:
        self.workspaces.add(workspace_label)
        self.servers[(workspace_label, server_id)] = target

    def workspace_known(self, workspace_label: str) -> bool:
        return workspace_label in self.workspaces

    def resolve(self, workspace_label: str, server_id: str) -> PreviewTarget | None:
        return self.servers.get((workspace_label, server_id))


# ── Workspace labels and preview URLs ────────────────────────────────


def _resolve_workspace(workspace: Path) -> Path:
    try:
        return Path(workspace).expanduser().resolve()
    except OSError:
        return Path(workspace).expanduser()


def _workspace_slug(name: str) -> str:
    """Human-readable slug matching ``statedir`` keying, DNS-normalized.

    ``statedir._slug`` keeps underscores; RFC 1123 labels do not, so
    underscores become hyphens here.
    """
    keep = [c if (c.isalnum() or c in "-_") else "-" for c in name]
    slug = "".join(keep).strip("-_").lower()[:40]
    slug = slug.replace("_", "-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug.strip("-")


def _normalize_dns_label(label: str) -> str:
    cleaned = label.strip("-").lower()
    if not cleaned:
        cleaned = "workspace"
    if len(cleaned) > 63:
        cleaned = cleaned[:63].strip("-")
    if not _DNS_LABEL_RE.fullmatch(cleaned):
        raise PreviewProxyError(f"preview label is not a DNS label: {label!r}")
    return cleaned


def preview_label_for_workspace(workspace: Path) -> str:
    """Stable DNS label for *workspace*: slug + first 8 hex of sha256(path).

    Matches ``statedir.workspace_state_dir`` identity (resolved path,
    slug prefix, hash suffix) with an 8-character digest and RFC 1123
    normalization so the label is a valid ``<label>.localhost`` host.
    """
    resolved = _resolve_workspace(workspace)
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:8]
    slug = _workspace_slug(resolved.name) or "workspace"
    # slug + hyphen + 8 hex must fit in 63.
    max_slug = 63 - 1 - len(digest)
    slug = slug[:max_slug].strip("-") or "workspace"
    return _normalize_dns_label(f"{slug}-{digest}")


def preview_base_path(server_id: str | None = None) -> str:
    """``\"/\"`` for the default server, ``\"/_sb/<id>/\"`` for a companion."""
    if server_id is None or server_id == DEFAULT_SERVER_ID:
        return "/"
    _assert_companion_id(server_id)
    return f"{COMPANION_PREFIX}/{server_id}/"


def default_preview_url(
    workspace: Path,
    *,
    port: int = DEFAULT_PREVIEW_PORT,
) -> str:
    """``http://<ws>.localhost:<port>/`` for the workspace default server."""
    label = preview_label_for_workspace(workspace)
    return f"http://{label}.localhost:{_check_port(port)}/"


def companion_preview_url(
    workspace: Path,
    server_id: str,
    *,
    port: int = DEFAULT_PREVIEW_PORT,
) -> str:
    """``http://<ws>.localhost:<port>/_sb/<id>/`` for companion *server_id*."""
    label = preview_label_for_workspace(workspace)
    base = preview_base_path(server_id)
    return f"http://{label}.localhost:{_check_port(port)}{base}"


def _check_port(port: int) -> int:
    if not isinstance(port, int) or port < 0 or port > 65535:
        raise PreviewProxyError(f"invalid preview port: {port!r}")
    return port


def _assert_companion_id(server_id: str) -> None:
    if not _COMPANION_ID_RE.fullmatch(server_id or ""):
        raise PreviewProxyError(f"invalid companion server id: {server_id!r}")


# ── Host / origin parsing ────────────────────────────────────────────


@dataclass(frozen=True)
class ParsedHost:
    hostname: str
    port: int | None
    raw: str


def parse_host_header(value: str | None) -> ParsedHost | None:
    """Parse a Host header. ``None`` means the value is malformed."""
    if value is None:
        return None
    raw = value.strip()
    if not raw or any(c in raw for c in " \t\r\n/\\"):
        return None
    match = _HOST_PORT_RE.fullmatch(raw)
    if not match:
        return None
    host = match.group("host")
    port_s = match.group("port")
    port: int | None = None
    if port_s is not None:
        port = int(port_s)
        if port < 1 or port > 65535:
            return None
    hostname = host.lower()
    if hostname.startswith("[") and hostname.endswith("]"):
        inner = hostname[1:-1]
        try:
            ipaddress.IPv6Address(inner)
        except ValueError:
            return None
        return ParsedHost(hostname=hostname, port=port, raw=raw)
    if ":" in hostname:
        return None
    if hostname.startswith(".") or hostname.endswith(".") or ".." in hostname:
        return None
    return ParsedHost(hostname=hostname, port=port, raw=raw)


def _normalize_origin(origin: str) -> str:
    return (origin or "").strip().rstrip("/")


def is_preview_origin(
    origin: str,
    *,
    remote_preview_origins: Collection[str] = (),
    preview_port: int = DEFAULT_PREVIEW_PORT,
) -> bool:
    """True if *origin* is a Live Preview origin that must not call :8765.

    Matches ``http://<label>.localhost:<preview_port>``, any
    ``*.localhost:8769``, and explicitly configured remote preview
    origins. Bare ``localhost`` / ``127.0.0.1`` origins are not preview
    origins.
    """
    raw = _normalize_origin(origin)
    if not raw or raw.lower() == "null":
        return False
    remote = {_normalize_origin(item).lower() for item in remote_preview_origins}
    if raw.lower() in remote:
        return True
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    rebuilt = urlunsplit((parts.scheme, parts.netloc, "", "", "")).rstrip("/")
    if rebuilt.lower() in remote:
        return True
    host = parts.hostname.lower()
    if host == "localhost" or not host.endswith(".localhost"):
        return False
    label = host[: -len(".localhost")]
    if not label or "." in label or not _DNS_LABEL_RE.fullmatch(label):
        return False
    port = parts.port
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    return port in {preview_port, DEFAULT_PREVIEW_PORT}


def reject_preview_origins_middleware(
    *,
    preview_port: int = DEFAULT_PREVIEW_PORT,
    remote_preview_origins: Collection[str] = (),
) -> Any:
    """aiohttp middleware: 403 when :8765 sees a preview ``Origin``.

    Preview script runs on ``<label>.localhost:8769``. Even if loopback
    Host checks later widen, a request carrying that Origin must never
    reach the daemon API.
    """
    remote = tuple(remote_preview_origins)

    @web.middleware
    async def _reject_preview_origins(
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        origin = request.headers.get("Origin")
        if origin and is_preview_origin(
            origin,
            remote_preview_origins=remote,
            preview_port=preview_port,
        ):
            log.warning(
                "rejected preview origin on daemon: origin=%r path=%r",
                origin,
                request.path,
            )
            return web.Response(status=403, text="Forbidden")
        return await handler(request)

    return _reject_preview_origins


# ── Loopback upstream checks ─────────────────────────────────────────


def is_loopback_host(host: str) -> bool:
    h = (host or "").strip().lower()
    if h in ("localhost", "127.0.0.1", "::1", "[::1]"):
        return True
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def assert_loopback_upstream(url: str) -> str:
    """Return a normalized ``http://host:port`` loopback upstream base."""
    raw = (url or "").strip()
    if "://" not in raw:
        raw = "http://" + raw
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https"):
        raise UpstreamNotLoopback(f"preview upstream scheme must be http(s): {url!r}")
    host = parts.hostname or ""
    if not is_loopback_host(host):
        raise UpstreamNotLoopback(
            f"preview upstream must be loopback-only (got host {host!r})"
        )
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise UpstreamNotLoopback(
            f"preview upstream must be an origin without a path: {url!r}"
        )
    netloc = parts.netloc
    return urlunsplit((parts.scheme, netloc, "", "", "")).rstrip("/")


def _upstream_host_header(upstream_base: str) -> str:
    parts = urlsplit(upstream_base)
    host = parts.hostname or "127.0.0.1"
    port = parts.port
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{host}:{port}"


# ── Cookie hygiene ───────────────────────────────────────────────────


def _cookie_domain(set_cookie: str) -> str | None:
    for part in set_cookie.split(";")[1:]:
        item = part.strip()
        if not item:
            continue
        if "=" not in item:
            continue
        name, value = item.split("=", 1)
        if name.strip().lower() == "domain":
            return value.strip().strip('"')
    return None


def filter_set_cookie_headers(
    values: Collection[str],
    *,
    preview_host: str,
) -> list[str]:
    """Keep host-only cookies and cookies whose Domain is the preview host.

    Any ``Domain`` other than the preview host (including ``.localhost``
    and foreign hosts) is dropped so a preview app cannot plant a cookie
    on a sibling origin.
    """
    allowed_host = preview_host.lower().rstrip(".")
    kept: list[str] = []
    for raw in values:
        domain = _cookie_domain(raw)
        if domain is None:
            kept.append(raw)
            continue
        normalized = domain.lower().lstrip(".").rstrip(".")
        if normalized == allowed_host:
            kept.append(raw)
            continue
        log.info("stripped Set-Cookie with foreign Domain=%r", domain)
    return kept


def strip_daemon_cookies(cookie_header: str | None) -> str | None:
    """Drop daemon session cookies from an inbound ``Cookie`` header."""
    if not cookie_header:
        return None
    kept: list[str] = []
    for part in cookie_header.split(";"):
        item = part.strip()
        if not item:
            continue
        name = item.split("=", 1)[0].strip().lower()
        if name in _DAEMON_COOKIE_NAMES:
            continue
        kept.append(item)
    if not kept:
        return None
    return "; ".join(kept)


# ── Security headers ─────────────────────────────────────────────────


def frame_ancestors_value(
    *,
    daemon_port: int = DEFAULT_DAEMON_PORT,
    remote_switchbay_origins: Collection[str] = (),
) -> str:
    origins = [
        "'self'",
        f"http://127.0.0.1:{daemon_port}",
        f"http://localhost:{daemon_port}",
    ]
    for origin in remote_switchbay_origins:
        cleaned = _normalize_origin(origin)
        if cleaned and cleaned not in origins:
            origins.append(cleaned)
    return "frame-ancestors " + " ".join(origins)


def _parse_csp(csp: str) -> list[tuple[str, str]]:
    directives: list[tuple[str, str]] = []
    for raw in csp.split(";"):
        item = raw.strip()
        if not item:
            continue
        bits = item.split(None, 1)
        name = bits[0].lower()
        value = bits[1] if len(bits) > 1 else ""
        directives.append((name, value))
    return directives


def merge_content_security_policy(
    upstream_csp: str | None,
    *,
    daemon_port: int = DEFAULT_DAEMON_PORT,
    remote_switchbay_origins: Collection[str] = (),
) -> str:
    """Keep an upstream CSP, but never weaken ``frame-ancestors``.

    Only Switchbay (and the preview itself) may frame the preview. If
    upstream already set ``frame-ancestors 'none'``, that stricter
    value stays. Extra ancestor origins from upstream are dropped.
    """
    required = frame_ancestors_value(
        daemon_port=daemon_port,
        remote_switchbay_origins=remote_switchbay_origins,
    )
    allowed_tokens = set(required.split()[1:])
    if not upstream_csp or not upstream_csp.strip():
        return required

    merged: list[str] = []
    saw_frame = False
    for name, value in _parse_csp(upstream_csp):
        if name != "frame-ancestors":
            merged.append(f"{name} {value}".strip() if value else name)
            continue
        saw_frame = True
        tokens = value.split()
        if tokens == ["'none'"]:
            merged.append("frame-ancestors 'none'")
            continue
        if not tokens or tokens == ["*"]:
            merged.append(required)
            continue
        kept = [tok for tok in tokens if tok in allowed_tokens]
        if not kept:
            merged.append("frame-ancestors 'none'")
        else:
            merged.append("frame-ancestors " + " ".join(kept))
    if not saw_frame:
        merged.append(required)
    return "; ".join(merged)


def apply_preview_security_headers(
    headers: MutableMapping[str, str],
    *,
    daemon_port: int = DEFAULT_DAEMON_PORT,
    remote_switchbay_origins: Collection[str] = (),
    permissions_policy: str | None = None,
) -> None:
    """Stamp the mandatory preview headers onto *headers* in place."""
    existing_csp = headers.get("Content-Security-Policy")
    headers["Content-Security-Policy"] = merge_content_security_policy(
        existing_csp,
        daemon_port=daemon_port,
        remote_switchbay_origins=remote_switchbay_origins,
    )
    headers["X-Content-Type-Options"] = "nosniff"
    headers["Referrer-Policy"] = "no-referrer"
    headers["Permissions-Policy"] = (
        permissions_policy if permissions_policy else DEFAULT_PERMISSIONS_POLICY
    )


# ── Path routing ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class PreviewRoute:
    server_id: str
    upstream_path: str
    redirect_to: str | None = None


def match_preview_path(path: str) -> PreviewRoute | None:
    """Map a preview request path to a server id and upstream path.

    ``/_sb/<id>`` redirects to the trailing-slash form. ``/_sb/`` is
    reserved and unmatched companion ids are left for the caller to
    404. Every other path, including ``/@vite/client``, goes to the
    default server unchanged.
    """
    raw = path or "/"
    if not raw.startswith("/"):
        raw = "/" + raw
    if raw == COMPANION_PREFIX or raw == COMPANION_PREFIX + "/":
        return None
    prefix = COMPANION_PREFIX + "/"
    if raw.startswith(prefix):
        rest = raw[len(prefix) :]
        if not rest:
            return None
        if "/" in rest:
            server_id, tail = rest.split("/", 1)
            upstream = "/" + tail
        else:
            server_id, tail = rest, None
            upstream = "/"
        if not _COMPANION_ID_RE.fullmatch(server_id):
            return None
        if tail is None:
            return PreviewRoute(
                server_id=server_id,
                upstream_path="/",
                redirect_to=f"{COMPANION_PREFIX}/{server_id}/",
            )
        return PreviewRoute(server_id=server_id, upstream_path=upstream or "/")
    return PreviewRoute(server_id=DEFAULT_SERVER_ID, upstream_path=raw)


def _is_websocket_upgrade(request: web.Request) -> bool:
    upgrade = (request.headers.get(hdrs.UPGRADE) or "").lower()
    connection = (request.headers.get(hdrs.CONNECTION) or "").lower()
    return upgrade == "websocket" and "upgrade" in connection


# ── Preview listener ─────────────────────────────────────────────────


@dataclass
class PreviewProxyConfig:
    port: int = DEFAULT_PREVIEW_PORT
    daemon_port: int = DEFAULT_DAEMON_PORT
    bind_host: str = "127.0.0.1"
    remote_preview_hosts: tuple[str, ...] = ()
    remote_preview_suffixes: tuple[str, ...] = ()
    remote_switchbay_origins: tuple[str, ...] = ()
    remote_preview_origins: tuple[str, ...] = ()


class PreviewProxy:
    """Separate preview ``Application`` and TCP listener.

    Completely independent of the daemon app on :8765: no ``/api/*``,
    ``/ws``, or Switchbay static UI routes.
    """

    def __init__(
        self,
        resolver: PreviewResolver,
        config: PreviewProxyConfig | None = None,
    ) -> None:
        self.resolver = resolver
        self.config = config or PreviewProxyConfig()
        _check_port(self.config.port)
        if self.config.bind_host not in ("127.0.0.1", "::1", "localhost"):
            raise PreviewProxyError(
                f"preview listener must bind loopback, got {self.config.bind_host!r}"
            )
        self.app = build_preview_app(resolver, self.config)
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self.bound_port: int | None = None

    async def start(self) -> int:
        if self._runner is not None:
            raise PreviewProxyError("preview listener already started")
        runner = web.AppRunner(self.app)
        await runner.setup()
        site = web.TCPSite(runner, self.config.bind_host, self.config.port)
        await site.start()
        self._runner = runner
        self._site = site
        addresses = runner.addresses
        if not addresses:
            await self.stop()
            raise PreviewProxyError("preview listener started without a socket")
        self.bound_port = int(addresses[0][1])
        runtime = self.app["preview_runtime"]
        runtime["bound_port"] = self.bound_port
        log.info(
            "preview listener on %s:%s",
            self.config.bind_host,
            self.bound_port,
        )
        return self.bound_port

    async def stop(self) -> None:
        runner = self._runner
        self._runner = None
        self._site = None
        self.bound_port = None
        if runner is not None:
            await runner.cleanup()


def build_preview_app(
    resolver: PreviewResolver,
    config: PreviewProxyConfig | None = None,
) -> web.Application:
    """Build the isolated preview application (no daemon routes)."""
    cfg = config or PreviewProxyConfig()
    app = web.Application()
    app["preview_resolver"] = resolver
    app["preview_config"] = cfg
    app["preview_runtime"] = {"bound_port": cfg.port}
    app.on_response_prepare.append(_stamp_security_headers)

    async def _open_session(application: web.Application) -> None:
        application["preview_http"] = ClientSession(
            timeout=ClientTimeout(total=None, connect=5, sock_connect=5),
            auto_decompress=False,
        )

    async def _close_session(application: web.Application) -> None:
        sess = application.get("preview_http")
        if sess is not None and not sess.closed:
            await sess.close()

    app.on_startup.append(_open_session)
    app.on_cleanup.append(_close_session)
    app.router.add_route("*", "/", _handle_preview)
    app.router.add_route("*", "/{path:.*}", _handle_preview)
    return app


def _config_of(request: web.Request) -> PreviewProxyConfig:
    cfg = request.app.get("preview_config")
    if isinstance(cfg, PreviewProxyConfig):
        return cfg
    return PreviewProxyConfig()


def _bound_port(request: web.Request) -> int:
    runtime = request.app.get("preview_runtime")
    if isinstance(runtime, dict):
        port = runtime.get("bound_port")
        if isinstance(port, int) and port > 0:
            return port
    cfg_port = _config_of(request).port
    if cfg_port > 0:
        return cfg_port
    return DEFAULT_PREVIEW_PORT


async def _stamp_security_headers(
    request: web.Request,
    response: web.StreamResponse,
) -> None:
    cfg = _config_of(request)
    policy = response.headers.get("Permissions-Policy")
    apply_preview_security_headers(
        response.headers,
        daemon_port=cfg.daemon_port,
        remote_switchbay_origins=cfg.remote_switchbay_origins,
        permissions_policy=policy,
    )


def _plain_response(status: int, body: str) -> web.Response:
    return web.Response(
        status=status,
        text=body,
        content_type="text/plain",
        charset="utf-8",
    )


def _placeholder_html(state: str, server_id: str) -> str:
    labels = {
        "stopped": "stopped",
        "starting": "starting",
        "failed": "failed",
        "not_approved": "not approved",
        "running": "unavailable",
    }
    word = labels.get(state, state)
    which = "default preview server" if server_id == DEFAULT_SERVER_ID else (
        f"companion preview server {server_id}"
    )
    return (
        "<!DOCTYPE html>\n"
        "<html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>Preview {word}</title></head><body>\n"
        f"<p>The {which} is {word}.</p>\n"
        "</body></html>\n"
    )


def _placeholder_response(state: str, server_id: str) -> web.Response:
    return web.Response(
        status=503,
        text=_placeholder_html(state, server_id),
        content_type="text/html",
        charset="utf-8",
        headers={"Cache-Control": "no-store"},
    )


def _classify_preview_host(
    parsed: ParsedHost,
    config: PreviewProxyConfig,
    bound_port: int,
) -> tuple[str, str] | web.Response:
    """Return ``(workspace_label, preview_host)`` or an error response.

    ``preview_host`` is the hostname used for cookie Domain checks
    (no port).
    """
    hostname = parsed.hostname
    if parsed.port is not None and bound_port and parsed.port != bound_port:
        # A Host port that is not this listener is the wrong origin.
        return _plain_response(403, "Forbidden")

    remote_hosts = {h.lower() for h in config.remote_preview_hosts}
    if hostname in remote_hosts:
        # Exact remote host: workspace label is the leftmost DNS label
        # when the host has more than one label; otherwise refuse —
        # a bare remote host has no workspace identity.
        if "." not in hostname:
            return _plain_response(403, "Forbidden")
        label = hostname.split(".", 1)[0]
        if not _DNS_LABEL_RE.fullmatch(label):
            return _plain_response(403, "Forbidden")
        return label, hostname

    for suffix in config.remote_preview_suffixes:
        suf = suffix.lower().lstrip(".")
        ending = "." + suf
        if hostname.endswith(ending):
            label = hostname[: -len(ending)]
            if label and "." not in label and _DNS_LABEL_RE.fullmatch(label):
                return label, hostname
            return _plain_response(403, "Forbidden")

    if hostname in {
        "localhost",
        "127.0.0.1",
        "::1",
        "[::1]",
    }:
        return _plain_response(403, "Forbidden")

    if hostname.endswith(".localhost"):
        label = hostname[: -len(".localhost")]
        if not label or "." in label or not _DNS_LABEL_RE.fullmatch(label):
            return _plain_response(403, "Forbidden")
        return label, hostname

    return _plain_response(403, "Forbidden")


async def _handle_preview(request: web.Request) -> web.StreamResponse:
    parsed = parse_host_header(request.headers.get("Host"))
    if parsed is None:
        return _plain_response(400, "Bad Request")

    classified = _classify_preview_host(parsed, _config_of(request), _bound_port(request))
    if isinstance(classified, web.Response):
        return classified
    workspace_label, preview_host = classified

    resolver: PreviewResolver = request.app["preview_resolver"]
    if not resolver.workspace_known(workspace_label):
        return _plain_response(404, "Not Found")

    route = match_preview_path(request.path)
    if route is None:
        return _plain_response(404, "Not Found")

    target = resolver.resolve(workspace_label, route.server_id)
    if target is None:
        return _plain_response(404, "Not Found")

    if route.redirect_to and not _is_websocket_upgrade(request):
        location = route.redirect_to
        if request.query_string:
            location = f"{location}?{request.query_string}"
        return web.Response(
            status=308,
            headers={"Location": location},
        )

    if target.state != "running" or not target.upstream_url:
        state = target.state if target.state != "running" else "failed"
        resp = _placeholder_response(state, route.server_id)
        if target.permissions_policy:
            resp.headers["Permissions-Policy"] = target.permissions_policy
        return resp

    try:
        upstream_base = assert_loopback_upstream(target.upstream_url)
    except UpstreamNotLoopback as exc:
        log.error("preview upstream rejected: %s", exc)
        return _plain_response(502, "Bad Gateway")

    preview_authority = preview_host
    host_port = parsed.port or _bound_port(request)
    if host_port:
        preview_authority = f"{preview_host}:{host_port}"

    if _is_websocket_upgrade(request):
        return await _proxy_websocket(
            request,
            upstream_base=upstream_base,
            upstream_path=route.upstream_path,
            preview_host=preview_host,
            preview_authority=preview_authority,
            target=target,
        )
    return await _proxy_http(
        request,
        upstream_base=upstream_base,
        upstream_path=route.upstream_path,
        preview_host=preview_host,
        preview_authority=preview_authority,
        target=target,
    )


def _filter_request_headers(
    request: web.Request,
    *,
    upstream_base: str,
    preview_authority: str,
    websocket: bool,
) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in request.headers.items():
        lower = key.lower()
        if websocket and lower in {"connection", "upgrade"}:
            out[key] = value
            continue
        if lower in _REQUEST_DROP:
            continue
        if lower == "cookie":
            stripped = strip_daemon_cookies(value)
            if stripped:
                out[key] = stripped
            continue
        # Do not forward the browser Origin of the preview host as a
        # daemon-looking credential; the upstream sees the preview app.
        out[key] = value
    out["Host"] = _upstream_host_header(upstream_base)
    out["X-Forwarded-Host"] = preview_authority
    out["X-Forwarded-Proto"] = "http"
    peer = request.remote or "127.0.0.1"
    out["X-Forwarded-For"] = peer
    return out


def _copy_response_headers(
    upstream_headers: Mapping[str, str],
    *,
    preview_host: str,
    permissions_policy: str | None,
) -> CIMultiDict[str]:
    out: CIMultiDict[str] = CIMultiDict()
    set_cookies: list[str] = []
    getall = getattr(upstream_headers, "getall", None)
    if callable(getall):
        try:
            set_cookies = list(getall("Set-Cookie"))
        except KeyError:
            set_cookies = []
    for key, value in upstream_headers.items():
        lower = key.lower()
        if lower in _HOP_BY_HOP:
            continue
        if lower == "set-cookie":
            if not set_cookies:
                set_cookies.append(value)
            continue
        if lower in {
            "content-security-policy",
            "x-content-type-options",
            "referrer-policy",
            "permissions-policy",
        }:
            # Security headers are re-stamped; keep CSP so merge can
            # preserve non-frame directives.
            if lower == "content-security-policy":
                out[key] = value
            continue
        out[key] = value
    for cookie in filter_set_cookie_headers(set_cookies, preview_host=preview_host):
        out.add("Set-Cookie", cookie)
    if permissions_policy:
        out["Permissions-Policy"] = permissions_policy
    return out


def _upstream_url(upstream_base: str, path: str, query: str) -> str:
    rel = path if path.startswith("/") else "/" + path
    url = f"{upstream_base}{rel}"
    if query:
        url = f"{url}?{query}"
    return url


async def _proxy_http(
    request: web.Request,
    *,
    upstream_base: str,
    upstream_path: str,
    preview_host: str,
    preview_authority: str,
    target: PreviewTarget,
) -> web.StreamResponse:
    session: ClientSession | None = request.app.get("preview_http")
    owns_session = False
    if session is None or session.closed:
        session = ClientSession(
            timeout=ClientTimeout(total=None, connect=5, sock_connect=5),
            auto_decompress=False,
        )
        owns_session = True

    url = _upstream_url(upstream_base, upstream_path, request.query_string)
    headers = _filter_request_headers(
        request,
        upstream_base=upstream_base,
        preview_authority=preview_authority,
        websocket=False,
    )
    try:
        async with session.request(
            request.method,
            url,
            headers=headers,
            data=request.content if request.can_read_body else None,
            allow_redirects=False,
        ) as upstream:
            resp_headers = _copy_response_headers(
                upstream.headers,
                preview_host=preview_host,
                permissions_policy=target.permissions_policy,
            )
            content_type = (upstream.headers.get("Content-Type") or "").split(";")[0]
            transform = target.html_transform
            if (
                transform is not None
                and request.method.upper() != "HEAD"
                and content_type.strip().lower() == "text/html"
            ):
                payload = await upstream.read()
                text = payload.decode(upstream.charset or "utf-8", errors="replace")
                transformed = transform(text)
                body = transformed.encode("utf-8")
                resp_headers["Content-Type"] = "text/html; charset=utf-8"
                return web.Response(
                    status=upstream.status,
                    body=body,
                    headers=resp_headers,
                )

            stream = web.StreamResponse(status=upstream.status, headers=resp_headers)
            await stream.prepare(request)
            if request.method.upper() != "HEAD":
                async for chunk in upstream.content.iter_chunked(64 * 1024):
                    await stream.write(chunk)
            await stream.write_eof()
            return stream
    except (OSError, asyncio.TimeoutError) as exc:
        log.warning("preview upstream unreachable %s: %s", url, exc)
        return _placeholder_response("failed", DEFAULT_SERVER_ID)
    finally:
        if owns_session:
            await session.close()


def _ws_upstream_url(upstream_base: str, path: str, query: str) -> str:
    http_url = _upstream_url(upstream_base, path, query)
    parts = urlsplit(http_url)
    scheme = "wss" if parts.scheme == "https" else "ws"
    return urlunsplit((scheme, parts.netloc, parts.path, parts.query, ""))


async def _forward_ws_messages(
    source: Any,
    dest: Any,
) -> None:
    async for msg in source:
        if msg.type == WSMsgType.TEXT:
            await dest.send_str(msg.data)
        elif msg.type == WSMsgType.BINARY:
            await dest.send_bytes(msg.data)
        elif msg.type == WSMsgType.PING:
            await dest.ping(msg.data)
        elif msg.type == WSMsgType.PONG:
            await dest.pong(msg.data)
        elif msg.type == WSMsgType.CLOSE:
            extra = msg.extra or ""
            message = extra.encode("utf-8") if isinstance(extra, str) else extra
            code = msg.data if isinstance(msg.data, int) and msg.data else 1000
            await dest.close(code=code, message=message)
            return
        elif msg.type in (WSMsgType.CLOSED, WSMsgType.CLOSING, WSMsgType.ERROR):
            return


async def _proxy_websocket(
    request: web.Request,
    *,
    upstream_base: str,
    upstream_path: str,
    preview_host: str,
    preview_authority: str,
    target: PreviewTarget,
) -> web.StreamResponse:
    session: ClientSession | None = request.app.get("preview_http")
    owns_session = False
    if session is None or session.closed:
        session = ClientSession(
            timeout=ClientTimeout(total=None, connect=5, sock_connect=5),
            auto_decompress=False,
        )
        owns_session = True

    ws_client = web.WebSocketResponse(autoping=False, autoclose=False, compress=False)
    await ws_client.prepare(request)

    url = _ws_upstream_url(upstream_base, upstream_path, request.query_string)
    headers = _filter_request_headers(
        request,
        upstream_base=upstream_base,
        preview_authority=preview_authority,
        websocket=True,
    )
    # ClientSession.ws_connect sets Host / Upgrade itself.
    headers.pop("Host", None)
    protocols = []
    proto = request.headers.get(hdrs.SEC_WEBSOCKET_PROTOCOL)
    if proto:
        protocols = [p.strip() for p in proto.split(",") if p.strip()]

    try:
        async with session.ws_connect(
            url,
            headers=headers,
            protocols=protocols,
            autoping=False,
            autoclose=False,
            compress=0,
            timeout=ClientWSTimeout(ws_close=5),
        ) as ws_upstream:
            client_to_up = asyncio.create_task(
                _forward_ws_messages(ws_client, ws_upstream)
            )
            up_to_client = asyncio.create_task(
                _forward_ws_messages(ws_upstream, ws_client)
            )
            done, pending = await asyncio.wait(
                {client_to_up, up_to_client},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            for task in done | pending:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except (ConnectionResetError, RuntimeError) as exc:
                    log.info("preview websocket relay ended: %s", exc)
            if not ws_client.closed:
                await ws_client.close()
            if not ws_upstream.closed:
                await ws_upstream.close()
    except (OSError, asyncio.TimeoutError, web.WebSocketError) as exc:
        log.warning("preview websocket upstream failed %s: %s", url, exc)
        if not ws_client.closed:
            await ws_client.close(code=1011, message=b"upstream unavailable")
    finally:
        if owns_session:
            await session.close()
    # Stamp happens in on_response_prepare; WS handshake already prepared.
    _ = preview_host
    _ = target
    return ws_client


# ── Loopback static file server ──────────────────────────────────────


def _contained_file(root: Path, rel: str) -> Path | None:
    """Resolve *rel* inside *root*. ``None`` if it escapes or is missing."""
    cleaned = unquote(rel or "").replace("\\", "/")
    if cleaned.startswith("/"):
        cleaned = cleaned.lstrip("/")
    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return None
    try:
        root_resolved = root.resolve()
        candidate = root_resolved.joinpath(*parts).resolve() if parts else root_resolved
        candidate.relative_to(root_resolved)
    except (OSError, ValueError):
        return None
    return candidate


class StaticPreviewServer:
    """Loopback-only static file server for ``dist/``, ``build/``, or ``index.html``.

    Binds ``127.0.0.1:0`` by default. Paths are contained inside the
    target directory; ``/`` serves ``index.html``. No directory listing.
    """

    def __init__(
        self,
        root: Path,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise PreviewProxyError(
                f"static preview server must bind loopback, got {host!r}"
            )
        self.root = Path(root)
        self.host = host
        self.port = port
        self.app = web.Application()
        self.app["static_root"] = self.root
        self.app.router.add_route("GET", "/", _handle_static)
        self.app.router.add_route("GET", "/{path:.*}", _handle_static)
        self.app.router.add_route("HEAD", "/", _handle_static)
        self.app.router.add_route("HEAD", "/{path:.*}", _handle_static)
        self._runner: web.AppRunner | None = None
        self.bound_port: int | None = None

    @property
    def origin(self) -> str:
        if self.bound_port is None:
            raise PreviewProxyError("static preview server is not running")
        return f"http://127.0.0.1:{self.bound_port}"

    async def start(self) -> int:
        if self._runner is not None:
            raise PreviewProxyError("static preview server already started")
        if not self.root.is_dir():
            raise PreviewProxyError(f"static preview root is not a directory: {self.root}")
        runner = web.AppRunner(self.app)
        await runner.setup()
        site = web.TCPSite(runner, self.host, self.port)
        await site.start()
        self._runner = runner
        addresses = runner.addresses
        if not addresses:
            await self.stop()
            raise PreviewProxyError("static preview server started without a socket")
        self.bound_port = int(addresses[0][1])
        return self.bound_port

    async def stop(self) -> None:
        runner = self._runner
        self._runner = None
        self.bound_port = None
        if runner is not None:
            await runner.cleanup()


async def _handle_static(request: web.Request) -> web.StreamResponse:
    root: Path = request.app["static_root"]
    rel = request.match_info.get("path", "")
    if request.path == "/":
        rel = ""
    target = _contained_file(root, rel)
    if target is None:
        return web.Response(status=404, text="Not Found")
    if target.is_dir():
        index = _contained_file(root, str(Path(rel) / "index.html") if rel else "index.html")
        if index is None or not index.is_file():
            return web.Response(status=404, text="Not Found")
        target = index
    elif not target.is_file():
        if rel == "":
            index = _contained_file(root, "index.html")
            if index is None or not index.is_file():
                return web.Response(status=404, text="Not Found")
            target = index
        else:
            return web.Response(status=404, text="Not Found")
    data = await asyncio.to_thread(target.read_bytes)
    ctype, _ = mimetypes.guess_type(str(target))
    headers = {"X-Content-Type-Options": "nosniff"}
    if request.method == "HEAD":
        return web.Response(
            status=200,
            headers={**headers, "Content-Type": ctype or "application/octet-stream",
                     "Content-Length": str(len(data))},
        )
    return web.Response(
        body=data,
        content_type=ctype or "application/octet-stream",
        headers=headers,
    )
