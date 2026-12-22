"""Trust Tailscale identity headers only on an active loopback Serve path.

``tailscale serve`` adds ``Tailscale-User-Login`` and related headers when
it forwards a tailnet request to loopback. Any local caller can set the
same headers. Switch Bay accepts a remote request only when all of these
hold:

- Tailscale Serve is active for this process
- the TCP peer is loopback (``127.0.0.1`` or ``::1``)
- the Host is the configured tailnet name and Serve port
- ``Tailscale-User-Login`` is a usable login, and is in
  ``SWITCHBAY_TAILSCALE_USERS`` when that allowlist is set

The lookup is the request's peer address. It does not scan ``/proc``,
and it does not run ``lsof`` or ``netstat``. ``Tailscale-*`` headers are
stripped before a preview request is forwarded upstream.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Mapping
from dataclasses import dataclass

TAILSCALE_USER_LOGIN = "Tailscale-User-Login"
TAILSCALE_USER_NAME = "Tailscale-User-Name"
TAILSCALE_USER_PROFILE_PIC = "Tailscale-User-Profile-Pic"
TAILSCALE_HEADERS_INFO = "Tailscale-Headers-Info"

TAILSCALE_HEADER_NAMES = (
    TAILSCALE_USER_LOGIN,
    TAILSCALE_USER_NAME,
    TAILSCALE_USER_PROFILE_PIC,
    TAILSCALE_HEADERS_INFO,
)

_MAX_LOGIN = 254


@dataclass(frozen=True)
class IdentityDecision:
    """``none`` means no Tailscale claim. Every other kind is a decision.

    ``trusted`` is the only kind whose ``login`` may be used.
    ``spoofed`` is a direct request that presented Tailscale headers.
    ``untrusted`` is a tailnet Host whose peer is not loopback.
    ``missing`` is a loopback tailnet request without a usable login.
    ``denied`` is a usable login that is not on the allowlist.
    """

    kind: str
    login: str = ""


def identity_headers_present(headers: Mapping[str, str]) -> bool:
    """True when any Tailscale identity header is non-empty."""
    for name in TAILSCALE_HEADER_NAMES:
        value = headers.get(name)
        if value is not None and str(value).strip():
            return True
    return False


def valid_login(value: str) -> bool:
    """Tailscale login, ``user@domain`` (``user@github`` has no dot)."""
    raw = value or ""
    if any(ord(ch) < 32 for ch in raw):
        return False
    login = raw.strip()
    if not login or len(login) > _MAX_LOGIN or login.count("@") != 1:
        return False
    if any(ch in login for ch in " <>\"'\\"):
        return False
    user, domain = login.split("@", 1)
    if not user or not domain:
        return False
    if domain.startswith(".") or domain.endswith(".") or ".." in domain:
        return False
    return True


def login_allowed(login: str, allowed_users: tuple[str, ...] = ()) -> bool:
    """True when *login* is usable and, if an allowlist is set, listed."""
    if not valid_login(login):
        return False
    if not allowed_users:
        return True
    wanted = login.strip().lower()
    return wanted in {item.strip().lower() for item in allowed_users if item.strip()}


def decide_identity(
    headers: Mapping[str, str],
    *,
    remote_request: bool,
    via_trusted_proxy: bool,
    allowed_users: tuple[str, ...] = (),
) -> IdentityDecision:
    """Decide whether Tailscale identity headers may be trusted.

    A remote request is one whose Host is the configured tailnet Serve
    name and whose Serve mapping is active. Headers on any other request
    are spoofed, even when the peer is loopback.
    """
    present = identity_headers_present(headers)
    login = str(headers.get(TAILSCALE_USER_LOGIN) or "").strip()
    if remote_request:
        if not via_trusted_proxy:
            return IdentityDecision("untrusted")
        if not valid_login(login):
            return IdentityDecision("missing")
        if not login_allowed(login, allowed_users):
            return IdentityDecision("denied")
        return IdentityDecision("trusted", login=login)
    if present:
        return IdentityDecision("spoofed")
    return IdentityDecision("none")


def request_via_trusted_proxy(
    request: object,
    checker: Callable[[object], bool] | None,
) -> bool:
    """True when the TCP peer is loopback.

    *checker* is a test seam. Production passes ``None`` and reads the
    peer address. A client header is never enough.
    """
    if checker is not None:
        return bool(checker(request))
    return peer_is_loopback(request)


def peer_is_loopback(request: object) -> bool:
    """True when this connection's peer address is loopback."""
    remote = getattr(request, "remote", None)
    if remote:
        return _is_loopback(str(remote))
    transport = getattr(request, "transport", None)
    if transport is None:
        return False
    get_extra = getattr(transport, "get_extra_info", None)
    if not callable(get_extra):
        return False
    peer = get_extra("peername")
    if not peer:
        return False
    return _is_loopback(str(peer[0]))


def _is_loopback(host: str) -> bool:
    text = (host or "").strip().lower()
    if text.startswith("::ffff:"):
        text = text.split("::ffff:", 1)[1]
    if text in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False
