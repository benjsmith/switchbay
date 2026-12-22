"""Host checks, origin refusal, cookies, and security headers for preview.

The preview listener accepts only ``<label>.localhost`` (or a configured
remote preview host). The daemon middleware refuses any preview Origin
so preview script cannot call ``:8765``.
"""

from __future__ import annotations

import ipaddress
import logging
import re
from collections.abc import Awaitable, Callable, Collection, MutableMapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from aiohttp import web

from .preview_labels import (
    DEFAULT_DAEMON_PORT,
    DEFAULT_PREVIEW_PORT,
    DNS_LABEL_RE,
    PreviewProxyError,
)

log = logging.getLogger("switchbay.preview_proxy")

DEFAULT_PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=()"

# Daemon cookies are namespaced. Generic names such as ``session`` belong
# to previewed Flask/Django/Express apps and must be forwarded.
DAEMON_COOKIE_NAMES = frozenset({
    "switchbay_session",
    "sb_session",
})
# Host-only preview session. The proxy consumes it and does not forward
# it to the previewed app. The daemon never accepts it.
PREVIEW_SESSION_COOKIE = "sb_preview_session"

_HOST_PORT_RE = re.compile(r"^(?P<host>\[[^\]]+\]|[^:]+?)(?::(?P<port>\d{1,5}))?$")

# Hop-by-hop headers (RFC 2616 §13.5.1). Content-Length is hop-by-hop on
# responses only; request bodies keep Content-Length so upstreams that
# reject chunked encoding still see the exact size.
HOP_BY_HOP_RESPONSE = frozenset({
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

REQUEST_DROP = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-forwarded-for",
    "tailscale-user-login",
    "tailscale-user-name",
    "tailscale-user-profile-pic",
    "tailscale-headers-info",
})

WS_HANDSHAKE_HEADERS = frozenset({
    "sec-websocket-key",
    "sec-websocket-version",
    "sec-websocket-extensions",
    "sec-websocket-protocol",
    "sec-websocket-accept",
})


class UpstreamNotLoopback(PreviewProxyError):
    """Raised when a preview upstream is not a loopback address."""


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


def normalize_origin(origin: str) -> str:
    return (origin or "").strip().rstrip("/")


def is_preview_origin(
    origin: str,
    *,
    remote_preview_origins: Collection[str] = (),
    preview_port: int = DEFAULT_PREVIEW_PORT,
) -> bool:
    """True if *origin* is a Live Preview origin that must not call :8765.

    Matches any ``*.localhost`` host on the preview port (including nested
    labels such as ``a.b.localhost:8769``), plus configured remote preview
    origins. Bare ``localhost`` / ``127.0.0.1`` origins are not preview
    origins. The daemon refusal is intentionally broader than the
    listener accept rule.
    """
    raw = normalize_origin(origin)
    if not raw or raw.lower() == "null":
        return False
    remote = {normalize_origin(item).lower() for item in remote_preview_origins}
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
    port = parts.port
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    return port in {preview_port, DEFAULT_PREVIEW_PORT}


def reject_preview_origins_middleware(
    *,
    preview_port: int = DEFAULT_PREVIEW_PORT,
    remote_preview_origins: Collection[str] = (),
) -> Callable[..., Any]:
    """aiohttp middleware: 403 when :8765 sees a preview ``Origin``."""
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
    return urlunsplit((parts.scheme, parts.netloc, "", "", "")).rstrip("/")


def upstream_host_header(upstream_base: str) -> str:
    parts = urlsplit(upstream_base)
    host = parts.hostname or "127.0.0.1"
    port = parts.port
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{host}:{port}"


def cookie_domain(set_cookie: str) -> str | None:
    for part in set_cookie.split(";")[1:]:
        item = part.strip()
        if not item or "=" not in item:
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
    """Keep host-only cookies and cookies whose Domain is the preview host."""
    allowed_host = preview_host.lower().rstrip(".")
    kept: list[str] = []
    for raw in values:
        domain = cookie_domain(raw)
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
    """Drop daemon and preview-session cookies from an inbound ``Cookie`` header."""
    if not cookie_header:
        return None
    kept: list[str] = []
    for part in cookie_header.split(";"):
        item = part.strip()
        if not item:
            continue
        name = item.split("=", 1)[0].strip().lower()
        if (
            name in DAEMON_COOKIE_NAMES
            or name == PREVIEW_SESSION_COOKIE
            or name.startswith("switchbay_")
        ):
            continue
        kept.append(item)
    if not kept:
        return None
    return "; ".join(kept)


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
        cleaned = normalize_origin(origin)
        if cleaned and cleaned not in origins:
            origins.append(cleaned)
    return "frame-ancestors " + " ".join(origins)


def parse_csp(csp: str) -> list[tuple[str, str]]:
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
    """Keep an upstream CSP, but never weaken ``frame-ancestors``."""
    required = frame_ancestors_value(
        daemon_port=daemon_port,
        remote_switchbay_origins=remote_switchbay_origins,
    )
    allowed_tokens = set(required.split()[1:])
    if not upstream_csp or not upstream_csp.strip():
        return required

    merged: list[str] = []
    saw_frame = False
    for name, value in parse_csp(upstream_csp):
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


def stamp_security_headers(
    headers: MutableMapping[str, str],
    *,
    daemon_port: int = DEFAULT_DAEMON_PORT,
    remote_switchbay_origins: Collection[str] = (),
    permissions_policy: str | None = None,
) -> None:
    """Stamp mandatory preview headers, clamping every CSP header."""
    getall = getattr(headers, "getall", None)
    csps: list[str] = []
    if callable(getall):
        try:
            csps = list(getall("Content-Security-Policy"))
        except KeyError:
            csps = []
    elif headers.get("Content-Security-Policy"):
        csps = [headers["Content-Security-Policy"]]

    if hasattr(headers, "popall"):
        headers.popall("Content-Security-Policy", None)  # type: ignore[attr-defined]
    else:
        while "Content-Security-Policy" in headers:
            del headers["Content-Security-Policy"]

    merged = [
        merge_content_security_policy(
            csp,
            daemon_port=daemon_port,
            remote_switchbay_origins=remote_switchbay_origins,
        )
        for csp in (csps or [None])
    ]
    add = getattr(headers, "add", None)
    if callable(add) and len(merged) > 1:
        for value in merged:
            add("Content-Security-Policy", value)
    else:
        headers["Content-Security-Policy"] = "; ".join(merged) if len(merged) > 1 else merged[0]

    headers["X-Content-Type-Options"] = "nosniff"
    headers["Referrer-Policy"] = "no-referrer"
    headers["Permissions-Policy"] = (
        permissions_policy if permissions_policy else DEFAULT_PERMISSIONS_POLICY
    )


def forwarded_proto_for(
    request_scheme: str,
    hostname: str,
    *,
    remote_preview_hosts: Collection[str] = (),
    remote_preview_suffixes: Collection[str] = (),
    remote_preview_origins: Collection[str] = (),
    remote_path_hosts: Collection[str] = (),
) -> str:
    """Scheme advertised as ``X-Forwarded-Proto``.

    Local preview origins are HTTP. A configured remote preview host,
    including a path-routed tailnet host, uses the scheme of the
    matching remote origin when one is set.
    """
    host = hostname.lower()
    remote_hosts = {h.lower() for h in remote_preview_hosts}
    path_hosts = {h.lower() for h in remote_path_hosts}
    suffixes = tuple(s.lower().lstrip(".") for s in remote_preview_suffixes)
    is_remote = host in remote_hosts or host in path_hosts or any(
        host == suf or host.endswith("." + suf) for suf in suffixes
    )
    if is_remote:
        for origin in remote_preview_origins:
            parts = urlsplit(normalize_origin(origin))
            if (parts.hostname or "").lower() == host and parts.scheme:
                return parts.scheme
        return "https"
    return request_scheme or "http"
