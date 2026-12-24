"""Short-lived preview-origin tokens and the preview session cookie.

The daemon mints an HMAC token bound to one preview origin, workspace,
and actor. The preview listener exchanges that token at ``/_sb/_auth``,
sets a host-only ``HttpOnly; SameSite=Lax`` cookie, and redirects to
the preview path without the token. A daemon session cookie is not a
preview credential, and a preview session cookie is not a daemon
credential.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from . import statedir
from .federation import secure
from .preview_labels import preview_label_for_workspace
from .preview_proxy_types import bound_port, config_of
from .preview_security import (
    DAEMON_COOKIE_NAMES,
    PREVIEW_SESSION_COOKIE,
    forwarded_proto_for,
)

log = logging.getLogger("switchbay.preview_origin_auth")

EXCHANGE_PATH = "/_sb/_auth"
DEFAULT_TTL_SECONDS = 180
MIN_TTL_SECONDS = 120
MAX_TTL_SECONDS = 300
SESSION_TTL_SECONDS = 600

_KEY_BYTES = 32
_lock = threading.Lock()
# Windows opens os.open() in text mode unless O_BINARY is set. A random
# key byte of 0x0A would otherwise be written as CRLF and fail the
# 32-byte length check on the next read.
_O_BINARY = getattr(os, "O_BINARY", 0)


class PreviewOriginAuthError(ValueError):
    """Raised when a preview-origin token cannot be minted."""


@dataclass(frozen=True)
class MintedToken:
    token: str
    origin: str
    workspace: str
    actor: str
    exp: int
    path: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "token": self.token,
            "origin": self.origin,
            "workspace": self.workspace,
            "actor": self.actor,
            "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.exp)),
            "path": self.path,
            "exchange_path": EXCHANGE_PATH,
        }


def _now() -> float:
    return time.time()


def mint(
    *,
    workspace: Path,
    origin: str,
    actor: str = "local",
    path: str = "/",
    ttl_seconds: int | None = None,
    shared_origins: Collection[str] = (),
) -> MintedToken:
    """Mint a single-use token bound to one preview origin and workspace."""
    resolved = _resolved_workspace(workspace)
    bound = assert_origin_for_workspace(
        origin, resolved, shared_origins=shared_origins,
    )
    safe_path = safe_preview_path(path)
    ttl = DEFAULT_TTL_SECONDS if ttl_seconds is None else int(ttl_seconds)
    if ttl < MIN_TTL_SECONDS or ttl > MAX_TTL_SECONDS:
        raise PreviewOriginAuthError(
            f"ttl_seconds must be between {MIN_TTL_SECONDS} and {MAX_TTL_SECONDS}",
        )
    identity = (actor or "local").strip() or "local"
    exp = int(_now()) + ttl
    payload = {
        "typ": "preview-exchange",
        "origin": bound,
        "workspace": str(resolved),
        "actor": identity,
        "exp": exp,
        "jti": secrets.token_hex(16),
        "path": safe_path,
    }
    return MintedToken(
        token=_sign(payload),
        origin=bound,
        workspace=str(resolved),
        actor=identity,
        exp=exp,
        path=safe_path,
    )


def normalize_origin(origin: str) -> str:
    """Return ``scheme://host:port`` with the default port filled in."""
    raw = (origin or "").strip()
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise PreviewOriginAuthError("origin must be an http(s) preview origin")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise PreviewOriginAuthError("origin must not include userinfo, query, or fragment")
    if parts.path not in ("", "/"):
        raise PreviewOriginAuthError("origin must not include a path")
    host = parts.hostname.lower()
    if ":" in host or host.startswith("["):
        raise PreviewOriginAuthError("origin host is not a preview host")
    port = parts.port
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    if port < 1 or port > 65535:
        raise PreviewOriginAuthError("origin port is invalid")
    return f"{parts.scheme}://{host}:{port}"


def assert_origin_for_workspace(
    origin: str,
    workspace: Path,
    *,
    shared_origins: Collection[str] = (),
) -> str:
    """Require the origin's first label to be this workspace's preview label.

    A configured shared remote preview origin is accepted for any
    workspace. The token and session stay bound to that workspace.
    """
    bound = normalize_origin(origin)
    shared = set()
    for item in shared_origins:
        try:
            shared.add(normalize_origin(item))
        except PreviewOriginAuthError:
            continue
    if bound in shared:
        return bound
    host = urlsplit(bound).hostname or ""
    label = preview_label_for_workspace(workspace)
    if host == f"{label}.localhost":
        return bound
    first, dot, rest = host.partition(".")
    if dot and first == label and rest and rest != "localhost":
        return bound
    raise PreviewOriginAuthError("origin is not bound to this workspace")


def safe_preview_path(path: str | None) -> str:
    """Return a same-origin preview path, or raise."""
    raw = path if isinstance(path, str) and path.strip() else "/"
    raw = raw.strip()
    if not raw.startswith("/") or raw.startswith("//") or "\\" in raw:
        raise PreviewOriginAuthError("path must be a preview path")
    if any(char in raw for char in "\r\n"):
        raise PreviewOriginAuthError("path must be a preview path")
    parts = urlsplit(raw)
    if parts.scheme or parts.netloc:
        raise PreviewOriginAuthError("path must be a preview path")
    cleaned = parts.path or "/"
    if cleaned == EXCHANGE_PATH or cleaned.startswith(EXCHANGE_PATH + "/"):
        raise PreviewOriginAuthError("path must be a preview path")
    return cleaned


def request_origin(
    request: web.Request,
    preview_host: str,
    parsed_port: int | None,
) -> str:
    """Preview origin for this request, including the listener port."""
    cfg = config_of(request)
    scheme = forwarded_proto_for(
        request.scheme or "http",
        preview_host,
        remote_preview_hosts=cfg.remote_preview_hosts,
        remote_preview_suffixes=cfg.remote_preview_suffixes,
        remote_preview_origins=cfg.remote_preview_origins,
        remote_path_hosts=cfg.remote_path_hosts,
    )
    port = parsed_port or bound_port(request)
    return f"{scheme}://{preview_host}:{port}"


def remote_session_required(preview_host: str, request: web.Request) -> bool:
    """Remote preview hosts require the preview session cookie."""
    cfg = config_of(request)
    host = preview_host.lower()
    if host in {item.lower() for item in cfg.remote_preview_hosts}:
        return True
    for suffix in cfg.remote_preview_suffixes:
        cleaned = suffix.lower().lstrip(".")
        if cleaned and (host == cleaned or host.endswith("." + cleaned)):
            return True
    for origin in cfg.remote_preview_origins:
        parts = urlsplit(origin.strip().rstrip("/"))
        if (parts.hostname or "").lower() == host:
            return True
    return False


def request_session_ok(
    request: web.Request,
    *,
    label: str,
    preview_host: str,
    parsed_port: int | None,
) -> bool:
    """True when the preview session cookie matches this origin and workspace."""
    cfg = config_of(request)
    lookup = cfg.workspace_lookup
    if lookup is None:
        return False
    workspace = lookup(label)
    if workspace is None:
        return False
    raw = request.cookies.get(PREVIEW_SESSION_COOKIE)
    if not raw:
        return False
    origin = request_origin(request, preview_host, parsed_port)
    return session_allows(raw, origin=origin, workspace=Path(workspace))


def session_allows(cookie_value: str, *, origin: str, workspace: Path) -> bool:
    """True when *cookie_value* is a live preview session for this binding."""
    data = _unsign(cookie_value)
    if data is None or data.get("typ") != "preview-session":
        return False
    try:
        exp = int(data.get("exp") or 0)
    except (TypeError, ValueError):
        return False
    if exp <= int(_now()):
        return False
    if data.get("origin") != origin:
        return False
    if data.get("workspace") != str(_resolved_workspace(workspace)):
        return False
    actor = data.get("actor")
    return isinstance(actor, str) and bool(actor.strip())


def issue_session_cookie(*, origin: str, workspace: Path, actor: str) -> str:
    """Sign a preview session cookie for one origin, workspace, and actor."""
    identity = (actor or "").strip()
    if not identity:
        raise PreviewOriginAuthError("preview session actor is required")
    return _sign({
        "typ": "preview-session",
        "origin": origin,
        "workspace": str(_resolved_workspace(workspace)),
        "actor": identity,
        "exp": int(_now()) + SESSION_TTL_SECONDS,
        "jti": secrets.token_hex(16),
    })


def session_set_cookie_header(value: str, *, origin: str) -> str:
    """``Set-Cookie`` value for a preview session on *origin*."""
    return _session_cookie_header(value, secure=origin.startswith("https://"))


def request_has_preview_cookie(request: web.Request) -> bool:
    return PREVIEW_SESSION_COOKIE in _cookie_names(request.headers.get("Cookie"))


def request_has_daemon_cookie(request: web.Request) -> bool:
    names = _cookie_names(request.headers.get("Cookie"))
    if names & DAEMON_COOKIE_NAMES:
        return True
    return any(name.startswith("switchbay_") for name in names)


def reject_preview_cookie_middleware() -> Any:
    """Daemon middleware: a preview session cookie is never accepted."""

    @web.middleware
    async def _reject(
        request: web.Request,
        handler: Any,
    ) -> web.StreamResponse:
        if request_has_preview_cookie(request):
            log.warning(
                "rejected preview session cookie on daemon: path=%r",
                request.path,
            )
            return web.Response(status=403, text="Forbidden")
        return await handler(request)

    return _reject


def public_exchange_path(path: str, workspace: str, *, path_routed: bool) -> str:
    """Return the browser path an exchange should redirect to."""
    if not path_routed:
        return path
    label = preview_label_for_workspace(Path(workspace))
    prefix = f"/{label}"
    if path == prefix or path.startswith(prefix + "/"):
        return path
    if path == "/":
        return prefix + "/"
    return prefix + path


async def handle_exchange(
    request: web.Request,
    *,
    preview_host: str,
    parsed_port: int | None,
    path_routed: bool = False,
) -> web.Response:
    """Validate a token, set the preview cookie, and redirect without it."""
    if request.method != "GET":
        return web.Response(status=405, text="Method Not Allowed")
    if request_has_daemon_cookie(request):
        return web.Response(status=403, text="Forbidden")
    token = str(request.query.get("token") or "").strip()
    if not token:
        return web.Response(status=403, text="Forbidden")
    origin = request_origin(request, preview_host, parsed_port)
    payload = _unsign(token)
    if payload is None or payload.get("typ") != "preview-exchange":
        return web.Response(status=403, text="Forbidden")
    try:
        exp = int(payload.get("exp") or 0)
    except (TypeError, ValueError):
        return web.Response(status=403, text="Forbidden")
    jti = payload.get("jti")
    if not isinstance(jti, str) or not jti:
        return web.Response(status=403, text="Forbidden")
    if exp <= int(_now()):
        return web.Response(status=403, text="Forbidden")
    if payload.get("origin") != origin:
        _consume(jti, exp)
        return web.Response(status=403, text="Forbidden")
    workspace = payload.get("workspace")
    actor = payload.get("actor")
    path = payload.get("path")
    if not isinstance(workspace, str) or not workspace:
        return web.Response(status=403, text="Forbidden")
    if not isinstance(actor, str) or not actor.strip():
        return web.Response(status=403, text="Forbidden")
    try:
        redirect_path = safe_preview_path(path if isinstance(path, str) else "/")
        redirect_path = public_exchange_path(
            redirect_path, workspace, path_routed=path_routed,
        )
    except PreviewOriginAuthError:
        return web.Response(status=403, text="Forbidden")
    if not _consume(jti, exp):
        return web.Response(status=403, text="Forbidden")
    session = _sign({
        "typ": "preview-session",
        "origin": origin,
        "workspace": workspace,
        "actor": actor.strip(),
        "exp": int(_now()) + SESSION_TTL_SECONDS,
        "jti": secrets.token_hex(16),
    })
    secure_cookie = origin.startswith("https://")
    response = web.Response(
        status=303,
        headers={
            "Location": redirect_path,
            "Cache-Control": "no-store",
        },
    )
    response.headers.add(
        "Set-Cookie",
        _session_cookie_header(session, secure=secure_cookie),
    )
    return response


def _session_cookie_header(value: str, *, secure: bool) -> str:
    parts = [
        f"{PREVIEW_SESSION_COOKIE}={value}",
        "HttpOnly",
        "SameSite=Lax",
        "Path=/",
        f"Max-Age={SESSION_TTL_SECONDS}",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def _resolved_workspace(workspace: Path) -> Path:
    try:
        return Path(workspace).expanduser().resolve()
    except OSError:
        return Path(workspace).expanduser()


def _cookie_names(header: str | None) -> set[str]:
    names: set[str] = set()
    if not header:
        return names
    for part in header.split(";"):
        item = part.strip()
        if not item:
            continue
        names.add(item.split("=", 1)[0].strip().lower())
    return names


def _sign(payload: dict[str, Any]) -> str:
    body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(_signing_key(), body, hashlib.sha256).digest()
    return _b64(body) + "." + _b64(signature)


def _unsign(token: str) -> dict[str, Any] | None:
    if not isinstance(token, str) or token.count(".") != 1:
        return None
    body_text, sig_text = token.split(".", 1)
    try:
        body = _unb64(body_text)
        signature = _unb64(sig_text)
    except (ValueError, binascii.Error):
        return None
    try:
        key = _signing_key()
    except PreviewOriginAuthError as exc:
        log.warning("preview origin auth key rejected: %s", exc)
        return None
    except OSError as exc:
        log.warning("preview origin auth key unreadable: %s", exc)
        return None
    expected = hmac.new(key, body, hashlib.sha256).digest()
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _signing_key() -> bytes:
    path = statedir.state_root() / "preview" / "origin-auth.key"
    if path.is_file():
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise PreviewOriginAuthError("origin auth key is unreadable") from exc
        if len(data) == _KEY_BYTES:
            return data
        raise PreviewOriginAuthError("origin auth key is invalid")
    secure.owner_dir(path.parent)
    data = secrets.token_bytes(_KEY_BYTES)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_BINARY
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        existing = path.read_bytes()
        if len(existing) == _KEY_BYTES:
            return existing
        raise PreviewOriginAuthError("origin auth key is invalid") from None
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return data


def _used_path() -> Path:
    return statedir.state_root() / "preview" / "used-origin-tokens.jsonl"


def _consume(jti: str, exp: int) -> bool:
    """Record *jti* as used. False when it was already consumed."""
    path = _used_path()
    secure.owner_dir(path.parent)
    now = int(_now())
    with _lock:
        live = _live_rows(path, now)
        if any(row["jti"] == jti for row in live):
            _rewrite_used(path, live)
            return False
        live.append({"jti": jti, "exp": int(exp)})
        _rewrite_used(path, live)
        return True


def _live_rows(path: Path, now: int) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    live: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            row = json.loads(text)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        jti = row.get("jti")
        try:
            exp = int(row.get("exp") or 0)
        except (TypeError, ValueError):
            continue
        if isinstance(jti, str) and jti and exp > now and jti not in seen:
            seen.add(jti)
            live.append({"jti": jti, "exp": exp})
    return live


def _rewrite_used(path: Path, rows: list[dict[str, Any]]) -> None:
    """Replace the used-token file with the still-live rows."""
    tmp = path.with_name(path.name + ".tmp")
    payload = "".join(
        json.dumps(row, sort_keys=True) + "\n" for row in rows
    )
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _O_BINARY, 0o600)
    try:
        os.write(fd, payload.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    try:
        path.chmod(0o600)
    except OSError:
        pass
