"""Whether sharing is on, and which backend a locked install may use.

Sharing stays off until a sync server URL is set, or until enterprise
policy names a backend and (for the self-hosted server) its URL.
``thread_sync.lock`` freezes the URL and the allowed backends.
"""

from __future__ import annotations

from typing import Any

from switchbay import admin_policy, app_settings

from .errors import PolicyLocked, SharingDisabled
from .transport import KNOWN_BACKENDS

_READY = frozenset({"e2ee"})


def admin_block() -> dict[str, Any]:
    raw = admin_policy.load().get("thread_sync")
    return raw if isinstance(raw, dict) else {}


def effective() -> dict[str, Any]:
    """Resolved view for the settings screen and the share API."""
    block = admin_block()
    allowed = list(block.get("backends") or ["e2ee"])
    lock = bool(block.get("lock"))
    policy_url = str(block.get("server_url") or "").strip().rstrip("/")
    feature_on = admin_policy.feature_enabled("thread_sharing")
    user_backend = (app_settings.get_sync_backend() or "e2ee").strip()
    user_url = app_settings.get_sync_server_url().strip().rstrip("/")
    if lock:
        backend = user_backend if user_backend in allowed else (allowed[0] if allowed else "")
        server_url = policy_url
    else:
        backend = user_backend if user_backend in allowed else (allowed[0] if allowed else "e2ee")
        server_url = user_url or policy_url
    reason = ""
    if not feature_on:
        reason = "disabled_by_policy"
    elif backend not in _READY:
        reason = "backend_unavailable"
    elif backend == "e2ee" and not server_url:
        reason = "no_sync_server"
    return {
        "enabled": feature_on and not reason,
        "reason": reason,
        "lock": lock,
        "backend": backend,
        "backends": allowed,
        "server_url": server_url,
        "server_url_origin": (
            "settings" if lock and policy_url else app_settings.get_sync_server_url_origin()
        ),
        "backend_ready": backend in _READY,
        "feature_enabled": feature_on,
    }


def require_sharing(*, server_url: str | None = None, backend: str | None = None) -> dict[str, Any]:
    """Raise when sharing is off, locked to another URL, or not implemented."""
    view = effective()
    if not view["feature_enabled"]:
        raise SharingDisabled("thread sharing is disabled by admin policy", code="disabled_by_policy")
    chosen = (backend or view["backend"] or "").strip()
    if chosen not in view["backends"]:
        if view["lock"]:
            raise PolicyLocked("enterprise policy does not allow that sync backend")
        raise SharingDisabled(
            "that sync backend is not allowed",
            code="backend_not_allowed",
        )
    if chosen not in _READY:
        raise SharingDisabled(
            f"{chosen} sync is not available in this version",
            code="backend_unavailable",
        )
    url = (server_url if server_url is not None else view["server_url"]).strip().rstrip("/")
    if view["lock"] and url and view["server_url"] and url != view["server_url"]:
        raise PolicyLocked("enterprise policy locks the sync server URL")
    if view["lock"] and view["server_url"]:
        url = view["server_url"]
    if chosen == "e2ee" and not url:
        raise SharingDisabled(
            "set a sync server URL before sharing a thread",
            code="no_sync_server",
        )
    view = dict(view)
    view["backend"] = chosen
    view["server_url"] = url
    view["enabled"] = True
    view["reason"] = ""
    return view


def configure(
    *,
    server_url: str | None = None,
    backend: str | None = None,
    origin: str = "settings",
) -> dict[str, Any]:
    """Save the user's server URL and backend, unless policy locks them."""
    view = effective()
    if not view["feature_enabled"]:
        raise SharingDisabled("thread sharing is disabled by admin policy", code="disabled_by_policy")
    if backend is not None:
        name = backend.strip()
        if name not in KNOWN_BACKENDS:
            raise SharingDisabled(f"unknown sync backend {name}", code="unknown_backend")
        if name not in view["backends"]:
            if view["lock"]:
                raise PolicyLocked("enterprise policy does not allow that sync backend")
            raise SharingDisabled("that sync backend is not allowed", code="backend_not_allowed")
        if view["lock"] and name != view["backend"]:
            raise PolicyLocked("enterprise policy locks the sync backend")
        app_settings.set_sync_backend(name)
    if server_url is not None:
        url = server_url.strip().rstrip("/")
        if view["lock"]:
            if view["server_url"] and url and url != view["server_url"]:
                raise PolicyLocked("enterprise policy locks the sync server URL")
            if view["server_url"] and not url:
                raise PolicyLocked("enterprise policy locks the sync server URL")
        if url and not (url.startswith("https://") or url.startswith("http://")):
            raise SharingDisabled("sync server URL must start with https:// or http://", code="bad_url")
        app_settings.set_sync_server_url(url, origin=origin)
    return effective()
