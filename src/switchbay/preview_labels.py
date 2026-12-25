"""Workspace preview labels and origin URLs for the Live Preview listener.

Labels follow ``statedir.workspace_state_dir`` identity (resolved path,
slug prefix, hash suffix) with an 8-character digest, then RFC 1123
normalization so each workspace gets a ``<label>.localhost`` origin.
"""

from __future__ import annotations

import hashlib
import re
import string
from pathlib import Path

DEFAULT_PREVIEW_PORT = 8769
DEFAULT_DAEMON_PORT = 8765
DEFAULT_SYNC_PORT = 8443
DEFAULT_SERVER_ID = "default"
COMPANION_PREFIX = "/_sb"

DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
COMPANION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")

_ASCII_ALNUM = frozenset(string.ascii_lowercase + string.digits)


class PreviewProxyError(ValueError):
    """Raised when preview proxy configuration is invalid."""


def resolve_workspace(workspace: Path) -> Path:
    try:
        return Path(workspace).expanduser().resolve()
    except OSError:
        return Path(workspace).expanduser()


def workspace_digest(workspace: Path) -> str:
    resolved = resolve_workspace(workspace)
    return hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:8]


def workspace_slug(name: str) -> str:
    """ASCII DNS slug. Non-ASCII and punctuation become hyphens."""
    keep: list[str] = []
    for raw in name.lower():
        if raw in _ASCII_ALNUM or raw in "-_":
            keep.append(raw)
        else:
            keep.append("-")
    slug = "".join(keep).strip("-_").replace("_", "-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug.strip("-")[:40]


def normalize_dns_label(label: str) -> str:
    cleaned = label.strip("-").lower()
    if not cleaned:
        raise PreviewProxyError(f"preview label is not a DNS label: {label!r}")
    if len(cleaned) > 63:
        cleaned = cleaned[:63].strip("-")
    if not DNS_LABEL_RE.fullmatch(cleaned):
        raise PreviewProxyError(f"preview label is not a DNS label: {label!r}")
    return cleaned


def preview_label_for_workspace(workspace: Path) -> str:
    """Stable DNS label: ASCII slug + first 8 hex of sha256(path).

    When the folder name slugifies to empty (non-ASCII-only names,
    punctuation-only names), the label is ``ws-<hash8>``.
    """
    resolved = resolve_workspace(workspace)
    digest = workspace_digest(resolved)
    slug = workspace_slug(resolved.name)
    if not slug:
        return normalize_dns_label(f"ws-{digest}")
    max_slug = 63 - 1 - len(digest)
    slug = slug[:max_slug].strip("-")
    if not slug:
        return normalize_dns_label(f"ws-{digest}")
    return normalize_dns_label(f"{slug}-{digest}")


def check_port(port: int) -> int:
    if not isinstance(port, int) or port < 0 or port > 65535:
        raise PreviewProxyError(f"invalid preview port: {port!r}")
    return port


def assert_companion_id(server_id: str) -> None:
    if not COMPANION_ID_RE.fullmatch(server_id or ""):
        raise PreviewProxyError(f"invalid companion server id: {server_id!r}")


def preview_base_path(server_id: str | None = None) -> str:
    """``\"/\"`` for the default server, ``\"/_sb/<id>/\"`` for a companion."""
    if server_id is None or server_id == DEFAULT_SERVER_ID:
        return "/"
    assert_companion_id(server_id)
    return f"{COMPANION_PREFIX}/{server_id}/"


def default_preview_url(
    workspace: Path,
    *,
    port: int = DEFAULT_PREVIEW_PORT,
) -> str:
    """``http://<ws>.localhost:<port>/`` for the workspace default server."""
    label = preview_label_for_workspace(workspace)
    return f"http://{label}.localhost:{check_port(port)}/"


def companion_preview_url(
    workspace: Path,
    server_id: str,
    *,
    port: int = DEFAULT_PREVIEW_PORT,
) -> str:
    """``http://<ws>.localhost:<port>/_sb/<id>/`` for companion *server_id*."""
    label = preview_label_for_workspace(workspace)
    base = preview_base_path(server_id)
    return f"http://{label}.localhost:{check_port(port)}{base}"
