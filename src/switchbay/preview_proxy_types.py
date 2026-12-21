"""Shared types and aiohttp app keys for the Live Preview listener."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from aiohttp import ClientSession, ClientTimeout, web

from .preview_labels import (
    DEFAULT_DAEMON_PORT,
    DEFAULT_PREVIEW_PORT,
    PreviewProxyError,
)

PreviewServerState = Literal[
    "running",
    "stopped",
    "starting",
    "failed",
    "not_approved",
]
SERVER_STATES = frozenset({
    "running",
    "stopped",
    "starting",
    "failed",
    "not_approved",
})

HtmlTransform = Callable[[str], str]

RESOLVER_KEY: web.AppKey[object] = web.AppKey("preview_resolver", object)
CONFIG_KEY: web.AppKey[object] = web.AppKey("preview_config", object)
RUNTIME_KEY: web.AppKey[dict] = web.AppKey("preview_runtime", dict)
HTTP_KEY: web.AppKey[ClientSession] = web.AppKey("preview_http", ClientSession)
SOCKETS_KEY: web.AppKey[set] = web.AppKey("preview_ws_sockets", set)


@dataclass(frozen=True)
class PreviewTarget:
    """Resolved upstream for one workspace server."""

    upstream_url: str | None
    state: PreviewServerState
    permissions_policy: str | None = None
    html_transform: HtmlTransform | None = None

    def __post_init__(self) -> None:
        if self.state not in SERVER_STATES:
            raise PreviewProxyError(f"unknown preview server state: {self.state!r}")


class PreviewResolver(Protocol):
    def workspace_known(self, workspace_label: str) -> bool: ...

    def resolve(self, workspace_label: str, server_id: str) -> PreviewTarget | None: ...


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


@dataclass(frozen=True)
class PreviewRoute:
    server_id: str
    upstream_path: str
    redirect_to: str | None = None


@dataclass
class PreviewProxyConfig:
    port: int = DEFAULT_PREVIEW_PORT
    daemon_port: int = DEFAULT_DAEMON_PORT
    bind_host: str = "127.0.0.1"
    remote_preview_hosts: tuple[str, ...] = ()
    remote_preview_suffixes: tuple[str, ...] = ()
    remote_switchbay_origins: tuple[str, ...] = ()
    remote_preview_origins: tuple[str, ...] = ()
    # Exact tailnet host whose workspace is the first path segment.
    remote_path_hosts: tuple[str, ...] = ()
    remote_path_port: int = 0
    # Test seam. None means "the connecting process must be tailscaled".
    trusted_proxy: Callable[[Any], bool] | None = None
    allowed_tailscale_users: tuple[str, ...] = ()
    workspace_lookup: Callable[[str], Path | None] | None = None


def new_preview_session() -> ClientSession:
    return ClientSession(
        timeout=ClientTimeout(total=None, connect=5, sock_connect=5),
        auto_decompress=False,
    )


def config_of(request: web.Request) -> PreviewProxyConfig:
    cfg = request.app.get(CONFIG_KEY)
    if isinstance(cfg, PreviewProxyConfig):
        return cfg
    return PreviewProxyConfig()


def bound_port(request: web.Request) -> int:
    runtime = request.app.get(RUNTIME_KEY) or {}
    port = runtime.get("bound_port")
    if isinstance(port, int) and port > 0:
        return port
    cfg_port = config_of(request).port
    return cfg_port if cfg_port > 0 else DEFAULT_PREVIEW_PORT


def session_of(request: web.Request) -> ClientSession:
    session = request.app.get(HTTP_KEY)
    if session is None or session.closed:
        raise PreviewProxyError("preview HTTP session is not running")
    return session
