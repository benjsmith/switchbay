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


def rewrite_remote_location(location: str, prefix: str) -> str:
    """Keep a root-absolute upstream redirect under *prefix*.

    ``/login`` becomes ``/<workspace>/login`` or
    ``/<workspace>/_sb/<id>/login``. Relative locations, protocol-relative
    URLs, and locations that already include the prefix are unchanged.
    An absolute URL keeps only its path, so the browser stays on the
    preview origin.
    """
    raw = (location or "").strip()
    base = (prefix or "").rstrip("/")
    if not raw or not base:
        return location
    path = raw
    query = ""
    fragment = ""
    if "://" in raw or raw.startswith("//"):
        parts = urlsplit(raw if "://" in raw else "https:" + raw)
        path = parts.path or "/"
        query = parts.query
        fragment = parts.fragment
    elif raw.startswith("/"):
        parts = urlsplit(raw)
        path = parts.path or "/"
        query = parts.query
        fragment = parts.fragment
    else:
        return location
    if path == base or path.startswith(base + "/"):
        rewritten = path
    elif path.startswith("/"):
        rewritten = base + path
    else:
        return location
    if query:
        rewritten += "?" + query
    if fragment:
        rewritten += "#" + fragment
    return rewritten
