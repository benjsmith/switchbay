"""Path-prefixed routes for one remote Live Preview origin.

``<label>.localhost`` is a different origin per workspace. A tailnet
MagicDNS name has no wildcard for those labels, so the remote preview
origin carries the workspace in the path:

- ``/<workspace>/`` — that workspace's default preview server
- ``/<workspace>/_sb/<id>/`` — companion server ``<id>``

The label is the same DNS label as ``<label>.localhost``.

Every workspace on this path shares one browser origin,
``https://<host>:<preview-serve-port>``. That origin is separate from
the Switch Bay UI origin. A page in one workspace can request another
workspace's path on the same preview origin. Root-absolute asset URLs
such as ``/app.js`` also resolve at the preview origin root, outside
the workspace prefix. Preview apps should build asset URLs from their
base path. Upstream ``Location`` headers that are root-absolute are
rewritten back under the workspace prefix.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from .preview_labels import DEFAULT_SERVER_ID, DNS_LABEL_RE


def split_remote_preview_path(path: str) -> tuple[str, str] | None:
    """Return ``(label, inner_path)`` or ``None`` when *path* is not prefixed.

    ``inner_path`` is empty when *path* is ``/<label>`` with no trailing
    slash (the caller redirects HTTP to ``/<label>/``). A trailing slash
    on the label alone yields inner path ``/``.
    """
    raw = path or "/"
    if not raw.startswith("/"):
        raw = "/" + raw
    if raw.startswith("//") or "\\" in raw or ".." in raw.split("/"):
        return None
    body = raw[1:]
    if not body:
        return None
    if "/" in body:
        label, rest = body.split("/", 1)
        inner = "/" + rest if rest else "/"
    else:
        label, inner = body, ""
    label = label.lower()
    if not DNS_LABEL_RE.fullmatch(label):
        return None
    return label, inner


def remote_location_prefix(label: str, server_id: str) -> str:
    """Path prefix that a remote preview redirect must stay under."""
    if server_id == DEFAULT_SERVER_ID:
        return f"/{label}"
    return f"/{label}/_sb/{server_id}"


def _loopback_host(host: str) -> bool:
    return host in {"127.0.0.1", "localhost", "::1", "[::1]"}


def _default_port(scheme: str, port: int | None) -> int | None:
    if port is not None:
        return port
    if scheme == "https":
        return 443
    if scheme == "http":
        return 80
    return None


def _rewrite_target(
    parts,
    *,
    upstream_base: str,
    preview_origin: str,
) -> bool:
    """True when an absolute Location points at the upstream or preview origin."""
    host = (parts.hostname or "").lower()
    if not host:
        return False
    port = _default_port(parts.scheme, parts.port)
    if upstream_base:
        upstream = urlsplit(upstream_base)
        upstream_host = (upstream.hostname or "").lower()
        upstream_port = _default_port(upstream.scheme or "http", upstream.port)
        if (
            _loopback_host(host)
            and _loopback_host(upstream_host)
            and port is not None
            and port == upstream_port
        ):
            return True
    if preview_origin:
        preview = urlsplit(preview_origin)
        preview_host = (preview.hostname or "").lower()
        preview_port = _default_port(preview.scheme or "https", preview.port)
        if host == preview_host and port == preview_port:
            return True
    return False


def _prefixed_path(path: str, query: str, fragment: str, base: str) -> str:
    if path == base or path.startswith(base + "/"):
        rewritten = path
    elif path.startswith("/"):
        rewritten = base + path
    else:
        return path
    if query:
        rewritten += "?" + query
    if fragment:
        rewritten += "#" + fragment
    return rewritten


def rewrite_remote_location(
    location: str,
    prefix: str,
    *,
    upstream_base: str = "",
    preview_origin: str = "",
) -> str:
    """Keep a local upstream redirect under *prefix*.

    A single-slash path ``/login`` becomes ``/<workspace>/login`` or
    ``/<workspace>/_sb/<id>/login``. An absolute URL is rewritten only
    when its host is the loopback upstream or the preview origin.
    Protocol-relative URLs and foreign hosts are left unchanged.
    """
    raw = (location or "").strip()
    base = (prefix or "").rstrip("/")
    if not raw or not base:
        return location
    if raw.startswith("//"):
        return location
    if "://" in raw:
        parts = urlsplit(raw)
        if not _rewrite_target(
            parts, upstream_base=upstream_base, preview_origin=preview_origin,
        ):
            return location
        return _prefixed_path(parts.path or "/", parts.query, parts.fragment, base)
    if raw.startswith("/"):
        parts = urlsplit(raw)
        return _prefixed_path(parts.path or "/", parts.query, parts.fragment, base)
    return location
