"""Non-secret Live Preview variables for terminals and rail CLI sessions.

Spawn paths must never fail because ``SWITCHBAY_PREVIEW_PORT`` is
invalid: they fall back to the default listener port. The
``switchbay preview`` CLI reports a bad port explicitly.
"""

from __future__ import annotations

import os
from pathlib import Path

from .preview_labels import (
    DEFAULT_PREVIEW_PORT,
    PreviewProxyError,
    default_preview_url,
    resolve_workspace,
)


def preview_listen_port(*, strict: bool = True) -> int:
    """Preview listener port from ``SWITCHBAY_PREVIEW_PORT`` or 8769.

    ``strict=True`` raises ``PreviewProxyError`` on a bad value (CLI).
    ``strict=False`` falls back to the default port (session env).
    """
    raw = (os.environ.get("SWITCHBAY_PREVIEW_PORT") or "").strip()
    if not raw:
        return DEFAULT_PREVIEW_PORT
    try:
        port = int(raw)
    except ValueError as exc:
        if strict:
            raise PreviewProxyError(
                f"invalid SWITCHBAY_PREVIEW_PORT: {raw!r}"
            ) from exc
        return DEFAULT_PREVIEW_PORT
    if port < 1 or port > 65535:
        if strict:
            raise PreviewProxyError(f"invalid SWITCHBAY_PREVIEW_PORT: {raw!r}")
        return DEFAULT_PREVIEW_PORT
    return port


def preview_session_env(workspace: Path) -> dict[str, str]:
    """``SWITCHBAY_WORKSPACE`` and ``SWITCHBAY_PREVIEW_URL`` for a spawn."""
    resolved = resolve_workspace(workspace)
    return {
        "SWITCHBAY_WORKSPACE": str(resolved),
        "SWITCHBAY_PREVIEW_URL": default_preview_url(
            resolved, port=preview_listen_port(strict=False)
        ),
    }


def with_preview_session_env(
    env: dict[str, str],
    workspace: Path,
) -> dict[str, str]:
    """Return *env* plus the preview session variables."""
    out = dict(env)
    out.update(preview_session_env(workspace))
    return out
