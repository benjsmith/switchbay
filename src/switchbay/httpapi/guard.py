"""Loopback origin checks and workspace path containment.

Split out of switchbay.daemon so this concept has its own module.
The daemon re-exports every name; tests that monkeypatch
switchbay.daemon still apply, because patched helpers are read
back through _daemon_ns at call time.

Run: python -m switchbay serve --workspace PATH
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
import logging
from aiohttp import web

from switchbay.httpapi._ns import _daemon_ns
from switchbay.tailscale_identity import decide_identity, request_via_trusted_proxy
from switchbay.tailscale_serve import config_from_app, host_is_ui, origin_is_ui

log = logging.getLogger("switchbay.daemon")

def _within(root: Path, candidate: Path) -> bool:
    """True iff resolved `candidate` is inside (or equal to) resolved
    `root`. The single containment predicate for the several handlers
    that resolve a path themselves then need the guard (figures, pack
    files, sketch raster, CSV dir, external-edit) — replaces the
    hand-rolled `root not in c.parents and c != root` copies."""
    try:
        root = root.resolve()
        candidate = candidate.resolve()
    except (OSError, ValueError):
        return False
    return candidate == root or root in candidate.parents

def _safe_resolve(workspace: Path, rel: str) -> Path | None:
    try:
        target = (workspace / rel).resolve()
    except (OSError, ValueError):
        return None
    return target if _within(workspace, target) else None

def _hostname_of(value: str) -> str:
    """Strip scheme + port from an Origin/Host header, returning the
    bare hostname (lowercased). '' for the null/empty/opaque origin."""
    v = (value or "").strip().lower()
    if not v or v == "null":
        return ""
    # Drop scheme (http://, https://, ws://, wss://).
    if "://" in v:
        v = v.split("://", 1)[1]
    # Drop any path/query.
    v = v.split("/", 1)[0]
    # IPv6 literal in brackets: keep the brackets so it matches the set.
    if v.startswith("["):
        end = v.find("]")
        if end != -1:
            return v[: end + 1]
    # Strip :port.
    if ":" in v:
        v = v.rsplit(":", 1)[0]
    return v

def _tailscale_access(request: web.Request) -> str:
    """``allow`` a trusted tailnet UI request, ``reject`` a spoof, else ``neutral``.

    Identity headers are trusted only when the Host is the configured
    tailnet UI host and the TCP peer is the local Tailscale Serve proxy.
    The same headers on a direct loopback call are rejected. The preview
    origin (a different port on the same MagicDNS name) is not the UI.
    """
    cfg = config_from_app(request.app)
    remote_ui = cfg is not None and host_is_ui(request.headers.get("Host"), cfg)
    decision = decide_identity(
        request.headers,
        remote_request=remote_ui,
        via_trusted_proxy=(
            request_via_trusted_proxy(request, cfg.trusted_proxy if cfg else None)
            if remote_ui else False
        ),
        allowed_users=cfg.allowed_users if cfg is not None else (),
    )
    if decision.kind == "none":
        return "neutral"
    if decision.kind != "trusted" or cfg is None:
        return "reject"
    origin = request.headers.get("Origin")
    if origin is not None and not origin_is_ui(origin, cfg):
        return "reject"
    return "allow"


def _origin_host_allowed(request: web.Request) -> bool:
    access = _tailscale_access(request)
    if access == "reject":
        return False
    if access == "allow":
        return True
    origin = request.headers.get("Origin")
    if origin is not None and _hostname_of(origin) not in _daemon_ns._LOOPBACK_HOSTS:
        return False
    # Host header is effectively always present (HTTP/1.1 requires it).
    # A missing Host is not a browser request; allow it (curl -0 etc.).
    host = request.headers.get("Host")
    if host is not None and _hostname_of(host) not in _daemon_ns._LOOPBACK_HOSTS:
        return False
    return True

def _untrusted_html_response(html: str) -> web.Response:
    """Serve model/agent-authored HTML with a locked-down CSP so that,
    even if it's opened directly at the daemon origin (not just inside
    the Report tab's sandboxed iframe), its scripts get an opaque origin
    and cannot reach `/api/*`. `sandbox` without `allow-same-origin`
    forces the null origin; `default-src 'none'` blocks network egress.
    `allow-scripts` keeps interactive reports working."""
    return web.Response(
        text=html,
        content_type="text/html",
        headers={
            "Content-Security-Policy": (
                "sandbox allow-scripts; default-src 'none'; "
                "img-src data: blob:; style-src 'unsafe-inline'; "
                "font-src data:; form-action 'none'; "
                "frame-ancestors 'self'"
            ),
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "SAMEORIGIN",
        },
    )

# Policy for every other page the daemon serves from a file the user or an
# agent wrote: slideshows, report packages, exported SVG or HTML, the
# bundled first-party pages. `sandbox` without `allow-same-origin` gives the
# page an opaque origin, so its script cannot call `/api/*` (the origin
# guard refuses `Origin: null`) and cannot read cookies or storage. The
# page still runs its own script and shows its own media, which is what
# the Slideshow tab, the PDF renderer and the bundled pages need.
# `connect-src 'none'` stops fetch/XHR/WebSocket, `form-action 'none'`
# stops form posts, and `frame-ancestors 'self'` stops another site from
# framing the page.
ISOLATED_PAGE_CSP = (
    "sandbox allow-scripts; default-src 'none'; "
    "script-src 'self' 'unsafe-inline' https:; "
    "style-src 'self' 'unsafe-inline' https:; "
    "img-src 'self' data: blob: https:; "
    "media-src 'self' data: blob: https:; "
    "font-src 'self' data: https:; "
    "worker-src 'self' blob:; "
    "connect-src 'none'; form-action 'none'; "
    "frame-ancestors 'self'"
)
# Response types a browser runs script from when it is opened directly.
_ACTIVE_TYPES = frozenset({
    "text/html", "application/xhtml+xml", "image/svg+xml",
    "text/xml", "application/xml", "text/xsl", "application/xslt+xml",
})

async def _harden_response(request: web.Request, response: web.StreamResponse) -> None:
    """`on_response_prepare` hook, run once the content type is known
    (`FileResponse` only sets it while preparing). Every response gets
    `nosniff`. A page a browser can run script from, served under `/api/`
    or `/figures/`, gets the isolating policy unless its handler already
    chose one."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    path = request.path
    if not (path.startswith("/api/") or path.startswith("/figures/")):
        return
    if (response.content_type or "").lower() not in _ACTIVE_TYPES:
        return
    if "Content-Security-Policy" in response.headers:
        return
    response.headers["Content-Security-Policy"] = ISOLATED_PAGE_CSP
    response.headers["X-Frame-Options"] = "SAMEORIGIN"

# The one data route another site's redirect legitimately lands on.
OAUTH_CALLBACK_PATH = "/api/streams/oauth/callback"
# Prefixes a page on another site has no reason to navigate to: the JSON
# API, the same-origin embed proxy, the socket and the figure files.
_NO_CROSS_SITE_NAVIGATION = ("/api/", "/embed", "/ws", "/figures/")

def _navigable_from_other_site(path: str) -> bool:
    """A link on another site may open the app shell. It may not point a
    browser at an API, embed or file route: a navigation carries cookies
    and no CORS check, so it is the one request a hostile page can still
    send. The OAuth redirect back from a provider is the exception."""
    if path == OAUTH_CALLBACK_PATH:
        return True
    return not path.startswith(_NO_CROSS_SITE_NAVIGATION) and path != "/ws"

def _cross_site_request(request: web.Request) -> bool:
    """True for a request another site caused that we refuse. Browsers
    label every request. Only a navigation by GET to the app shell, or
    the OAuth redirect back, is accepted from another site."""
    if request.headers.get("Sec-Fetch-Site") != "cross-site":
        return False
    return not (
        request.method in ("GET", "HEAD")
        and request.headers.get("Sec-Fetch-Mode") == "navigate"
        and _navigable_from_other_site(request.path)
    )

@web.middleware
async def _origin_guard(request: web.Request, handler: Any) -> web.StreamResponse:
    if not _origin_host_allowed(request) or _cross_site_request(request):
        log.warning(
            "rejected cross-origin request: origin=%r host=%r path=%r",
            request.headers.get("Origin"), request.headers.get("Host"),
            request.path,
        )
        return web.json_response(
            {"error": "cross-origin request refused"}, status=403,
        )
    return await handler(request)
