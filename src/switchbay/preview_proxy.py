"""Isolated Live Preview reverse proxy on loopback port 8769.

The Switchbay daemon stays on :8765. Preview apps run on a separate
``aiohttp.web.Application`` bound to ``127.0.0.1:8769`` so each
workspace gets its own origin (``http://<label>.localhost:8769/``).
Companion servers mount under the reserved ``/_sb/<id>/`` prefix.

Public helpers are re-exported here so callers can import from
``switchbay.preview_proxy``. Daemon route wiring lives in a follow-up
change. aiohttp's own HTTP parser can still emit a bare 400 for a
malformed request line before ``on_response_prepare`` runs; browsers
never send that shape.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import aiohttp
from aiohttp import hdrs, web

from .preview_forward import (
    placeholder_response,
    plain_response,
    proxy_http,
    proxy_websocket,
)
from .preview_labels import (
    COMPANION_ID_RE,
    COMPANION_PREFIX,
    DEFAULT_DAEMON_PORT,
    DEFAULT_PREVIEW_PORT,
    DEFAULT_SERVER_ID,
    DNS_LABEL_RE,
    PreviewProxyError,
    assert_companion_id,
    check_port,
    companion_preview_url,
    default_preview_url,
    preview_base_path,
    preview_label_for_workspace,
)
from .preview_security import (
    DEFAULT_PERMISSIONS_POLICY,
    ParsedHost,
    UpstreamNotLoopback,
    assert_loopback_upstream,
    is_preview_origin,
    parse_host_header,
    reject_preview_origins_middleware,
    stamp_security_headers,
)
from .preview_errors import (
    INGEST_PATH,
    attach_error_bridge_transform,
    handle_preview_error_ingest,
    is_preview_error_ingest_path,
    lookup_ingest_workspace,
)
from .preview_remote import remote_location_prefix, split_remote_preview_path
from .tailscale_identity import decide_identity, request_via_trusted_proxy
from .preview_static import StaticPreviewServer
from .preview_proxy_types import (
    CONFIG_KEY,
    HTTP_KEY,
    RESOLVER_KEY,
    RUNTIME_KEY,
    SOCKETS_KEY,
    DictPreviewResolver,
    PreviewProxyConfig,
    PreviewResolver,
    PreviewRoute,
    PreviewServerState,
    PreviewTarget,
    bound_port,
    config_of,
    new_preview_session,
)

# Existing tests import the private regex from this module.
_DNS_LABEL_RE = DNS_LABEL_RE
_COMPANION_ID_RE = COMPANION_ID_RE
_assert_companion_id = assert_companion_id
_check_port = check_port

log = logging.getLogger("switchbay.preview_proxy")


@dataclass(frozen=True)
class ClassifiedHost:
    label: str
    preview_host: str
    path_routed: bool = False


def match_preview_path(path: str) -> PreviewRoute | None:
    """Map a preview request path to a server id and upstream path."""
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
        if not COMPANION_ID_RE.fullmatch(server_id):
            return None
        if tail is None:
            return PreviewRoute(
                server_id=server_id,
                upstream_path="/",
                redirect_to=f"{COMPANION_PREFIX}/{server_id}/",
            )
        return PreviewRoute(server_id=server_id, upstream_path=upstream or "/")
    return PreviewRoute(server_id=DEFAULT_SERVER_ID, upstream_path=raw)


def is_websocket_upgrade(request: web.Request) -> bool:
    upgrade = (request.headers.get(hdrs.UPGRADE) or "").lower()
    connection = (request.headers.get(hdrs.CONNECTION) or "").lower()
    return upgrade == "websocket" and "upgrade" in connection


class PreviewProxy:
    """Separate preview ``Application`` and TCP listener."""

    def __init__(
        self,
        resolver: PreviewResolver,
        config: PreviewProxyConfig | None = None,
    ) -> None:
        self.resolver = resolver
        self.config = config or PreviewProxyConfig()
        check_port(self.config.port)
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
        runner = web.AppRunner(self.app, shutdown_timeout=2.0)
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
        self.app[RUNTIME_KEY]["bound_port"] = self.bound_port
        log.info("preview listener on %s:%s", self.config.bind_host, self.bound_port)
        return self.bound_port

    async def stop(self) -> None:
        await close_preview_sockets(self.app)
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
    app[RESOLVER_KEY] = resolver
    app[CONFIG_KEY] = cfg
    app[RUNTIME_KEY] = {"bound_port": cfg.port}
    app[SOCKETS_KEY] = set()
    app.on_response_prepare.append(stamp_response_headers)

    async def _open_session(application: web.Application) -> None:
        application[HTTP_KEY] = new_preview_session()

    async def _close_session(application: web.Application) -> None:
        sess = application.get(HTTP_KEY)
        if sess is not None and not sess.closed:
            await sess.close()

    app.on_startup.append(_open_session)
    app.on_shutdown.append(close_preview_sockets)
    app.on_cleanup.append(_close_session)
    app.router.add_route("*", "/", handle_preview)
    app.router.add_route("*", "/{path:.*}", handle_preview)
    return app


async def close_preview_sockets(app: web.Application) -> None:
    tracked = app.get(SOCKETS_KEY)
    sockets = list(tracked or ())
    if tracked is not None:
        tracked.clear()
    for sock in sockets:
        if getattr(sock, "closed", False):
            continue
        try:
            await sock.close()
        except (ConnectionResetError, RuntimeError, aiohttp.ClientError) as exc:
            log.info("preview websocket close during shutdown: %s", exc)


async def stamp_response_headers(
    request: web.Request,
    response: web.StreamResponse,
) -> None:
    cfg = config_of(request)
    policy = response.headers.get("Permissions-Policy")
    stamp_security_headers(
        response.headers,
        daemon_port=cfg.daemon_port,
        remote_switchbay_origins=cfg.remote_switchbay_origins,
        permissions_policy=policy,
    )
    cookie_header = request.get("preview_set_cookie")
    if isinstance(cookie_header, str) and cookie_header:
        response.headers.add("Set-Cookie", cookie_header)


def classify_preview_host(
    parsed: ParsedHost,
    config: PreviewProxyConfig,
    listener_port: int,
) -> ClassifiedHost | web.Response:
    hostname = parsed.hostname
    path_hosts = {h.lower().rstrip(".") for h in config.remote_path_hosts}
    if hostname in path_hosts and config.remote_path_port:
        if parsed.port != config.remote_path_port:
            return plain_response(403, "Forbidden")
        return ClassifiedHost(label="", preview_host=hostname, path_routed=True)

    if parsed.port is not None and listener_port and parsed.port != listener_port:
        return plain_response(403, "Forbidden")

    remote_hosts = {h.lower() for h in config.remote_preview_hosts}
    if hostname in remote_hosts:
        if "." not in hostname:
            return plain_response(403, "Forbidden")
        label = hostname.split(".", 1)[0]
        if not DNS_LABEL_RE.fullmatch(label):
            return plain_response(403, "Forbidden")
        return ClassifiedHost(label=label, preview_host=hostname)

    for suffix in config.remote_preview_suffixes:
        suf = suffix.lower().lstrip(".")
        ending = "." + suf
        if hostname.endswith(ending):
            label = hostname[: -len(ending)]
            if label and "." not in label and DNS_LABEL_RE.fullmatch(label):
                return ClassifiedHost(label=label, preview_host=hostname)
            return plain_response(403, "Forbidden")

    if hostname in {"localhost", "127.0.0.1", "::1", "[::1]"}:
        return plain_response(403, "Forbidden")

    if hostname.endswith(".localhost"):
        label = hostname[: -len(".localhost")]
        if not label or "." in label or not DNS_LABEL_RE.fullmatch(label):
            return plain_response(403, "Forbidden")
        return ClassifiedHost(label=label, preview_host=hostname)

    return plain_response(403, "Forbidden")


def preview_authority(preview_host: str, parsed: ParsedHost, request: web.Request) -> str:
    host_port = parsed.port or bound_port(request)
    if host_port:
        return f"{preview_host}:{host_port}"
    return preview_host


def resolve_preview_target(
    request: web.Request,
    workspace_label: str,
    *,
    path: str | None = None,
) -> tuple[PreviewRoute, PreviewTarget] | web.Response:
    resolver: PreviewResolver = request.app[RESOLVER_KEY]
    if not resolver.workspace_known(workspace_label):
        return plain_response(404, "Not Found")
    route = match_preview_path(request.path if path is None else path)
    if route is None:
        return plain_response(404, "Not Found")
    target = resolver.resolve(workspace_label, route.server_id)
    if target is None:
        return plain_response(404, "Not Found")
    return route, target


def _with_preview_cookie(
    response: web.StreamResponse,
    cookie_header: str | None,
) -> web.StreamResponse:
    if cookie_header:
        response.headers.add("Set-Cookie", cookie_header)
    return response


def _trusted_preview_login(
    request: web.Request,
    config: PreviewProxyConfig,
    classified: ClassifiedHost,
) -> str:
    """Return the trusted tailnet login for a remote preview request."""
    if not classified.path_routed:
        return ""
    via_proxy = request_via_trusted_proxy(request, config.trusted_proxy)
    decision = decide_identity(
        request.headers,
        remote_request=True,
        via_trusted_proxy=via_proxy,
        allowed_users=config.allowed_tailscale_users,
    )
    if decision.kind == "trusted":
        return decision.login
    return ""


def _identity_rejection(
    request: web.Request,
    config: PreviewProxyConfig,
    classified: ClassifiedHost,
) -> web.Response | None:
    """403 unless identity headers are absent, or trusted on a tailnet host.

    Direct callers can set ``Tailscale-User-Login``. Those headers are
    trusted only when the Host is the path-routed tailnet preview host
    and the connection is the configured local Tailscale Serve proxy.
    """
    remote = classified.path_routed
    via_proxy = (
        request_via_trusted_proxy(request, config.trusted_proxy) if remote else False
    )
    decision = decide_identity(
        request.headers,
        remote_request=remote,
        via_trusted_proxy=via_proxy,
        allowed_users=config.allowed_tailscale_users,
    )
    if decision.kind == "none":
        return None
    if decision.kind != "trusted":
        log.warning(
            "rejected tailscale identity on preview: kind=%s host=%s path=%s",
            decision.kind,
            classified.preview_host,
            request.path,
        )
        return plain_response(403, "Forbidden")
    return None


def _redirect(location: str, request: web.Request) -> web.Response:
    if request.query_string:
        location = f"{location}?{request.query_string}"
    return web.Response(status=308, headers={"Location": location})


async def handle_preview(request: web.Request) -> web.StreamResponse:
    parsed = parse_host_header(request.headers.get("Host"))
    if parsed is None:
        return plain_response(400, "Bad Request")

    cfg = config_of(request)
    classified = classify_preview_host(parsed, cfg, bound_port(request))
    if isinstance(classified, web.Response):
        return classified

    rejected = _identity_rejection(request, cfg, classified)
    if rejected is not None:
        return rejected

    if request.path.rstrip("/") == "/_sb/_auth":
        from .preview_origin_auth import handle_exchange
        return await handle_exchange(
            request,
            preview_host=classified.preview_host,
            parsed_port=parsed.port,
            path_routed=classified.path_routed,
        )

    label = classified.label
    route_path = request.path
    path_prefix = ""
    if classified.path_routed:
        split = split_remote_preview_path(request.path)
        if split is None:
            return plain_response(404, "Not Found")
        label, inner = split
        if inner == "":
            if is_websocket_upgrade(request):
                inner = "/"
            else:
                return _redirect(f"/{label}/", request)
        route_path = inner
        path_prefix = f"/{label}"

    from .preview_origin_auth import (
        issue_session_cookie,
        remote_session_required,
        request_origin,
        request_session_ok,
        session_set_cookie_header,
    )
    lookup = cfg.workspace_lookup
    known = lookup(label) if lookup is not None else None
    pending_cookie = None
    if known is not None and remote_session_required(classified.preview_host, request):
        if not request_session_ok(
            request,
            label=label,
            preview_host=classified.preview_host,
            parsed_port=parsed.port,
        ):
            login = _trusted_preview_login(request, cfg, classified)
            if not login:
                return plain_response(403, "Forbidden")
            origin = request_origin(request, classified.preview_host, parsed.port)
            pending_cookie = session_set_cookie_header(
                issue_session_cookie(
                    origin=origin,
                    workspace=Path(known),
                    actor=login,
                ),
                origin=origin,
            )
            request["preview_set_cookie"] = pending_cookie

    if is_preview_error_ingest_path(route_path):
        return _with_preview_cookie(
            await _handle_error_ingest(request, label),
            pending_cookie,
        )

    resolved = resolve_preview_target(request, label, path=route_path)
    if isinstance(resolved, web.Response):
        return _with_preview_cookie(resolved, pending_cookie)
    route, target = resolved
    ingest_path = f"{path_prefix}{INGEST_PATH}" if path_prefix else INGEST_PATH
    target = _with_error_bridge(
        request, label, route.server_id, target, ingest_path=ingest_path,
    )

    if route.redirect_to and not is_websocket_upgrade(request):
        location = f"{path_prefix}{route.redirect_to}"
        return _with_preview_cookie(_redirect(location, request), pending_cookie)

    if target.state != "running" or not target.upstream_url:
        state = target.state if target.state != "running" else "failed"
        return _with_preview_cookie(
            placeholder_response(
                state,
                route.server_id,
                permissions_policy=target.permissions_policy,
            ),
            pending_cookie,
        )

    try:
        upstream_base = assert_loopback_upstream(target.upstream_url)
    except UpstreamNotLoopback as exc:
        log.error("preview upstream rejected: %s", exc)
        return plain_response(502, "Bad Gateway")

    authority = preview_authority(classified.preview_host, parsed, request)
    if is_websocket_upgrade(request):
        return _with_preview_cookie(
            await proxy_websocket(
                request,
                upstream_base=upstream_base,
                route=route,
                preview_host=classified.preview_host,
                preview_authority=authority,
            ),
            pending_cookie,
        )
    location_prefix = ""
    if path_prefix:
        location_prefix = remote_location_prefix(label, route.server_id)
    return _with_preview_cookie(
        await proxy_http(
            request,
            upstream_base=upstream_base,
            route=route,
            preview_host=classified.preview_host,
            preview_authority=authority,
            target=target,
            location_prefix=location_prefix,
        ),
        pending_cookie,
    )


async def _handle_error_ingest(request: web.Request, label: str) -> web.StreamResponse:
    cfg = config_of(request)
    workspace = lookup_ingest_workspace(label, cfg.workspace_lookup)
    if workspace is None:
        return plain_response(404, "Not Found")
    return await handle_preview_error_ingest(
        request,
        workspace,
        daemon_port=cfg.daemon_port,
    )


def _with_error_bridge(
    request: web.Request,
    label: str,
    server_id: str,
    target: PreviewTarget,
    *,
    ingest_path: str = INGEST_PATH,
) -> PreviewTarget:
    cfg = config_of(request)
    workspace = lookup_ingest_workspace(label, cfg.workspace_lookup)
    transform = attach_error_bridge_transform(
        target.html_transform, workspace, server_id, ingest_path=ingest_path,
    )
    if transform is target.html_transform:
        return target
    return PreviewTarget(
        upstream_url=target.upstream_url,
        state=target.state,
        permissions_policy=target.permissions_policy,
        html_transform=transform,
    )


__all__ = [
    "COMPANION_PREFIX",
    "DEFAULT_DAEMON_PORT",
    "DEFAULT_PERMISSIONS_POLICY",
    "DEFAULT_PREVIEW_PORT",
    "DEFAULT_SERVER_ID",
    "DictPreviewResolver",
    "PreviewProxy",
    "PreviewProxyConfig",
    "PreviewProxyError",
    "PreviewResolver",
    "PreviewServerState",
    "PreviewTarget",
    "StaticPreviewServer",
    "UpstreamNotLoopback",
    "companion_preview_url",
    "default_preview_url",
    "is_preview_origin",
    "preview_base_path",
    "preview_label_for_workspace",
    "reject_preview_origins_middleware",
]
