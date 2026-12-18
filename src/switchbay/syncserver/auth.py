"""Device signatures and optional OIDC bearer tokens."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from switchbay.sync.crypto import b64decode, verify_request
from switchbay.sync.errors import SyncError


@dataclass
class ServerConfig:
    database_url: str
    blob_dir: str
    blob_backend: str = "disk"
    max_bytes: int = 25 * 1024 * 1024
    retention_seconds: float | None = None
    s3_bucket: str = ""
    s3_region: str = "us-east-1"
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_endpoint: str = ""
    oidc_issuer: str = ""
    oidc_audience: str = ""
    oidc_jwks_url: str = ""
    oidc_jwks: dict[str, dict] = field(default_factory=dict)


@dataclass
class AuthContext:
    member_id: str
    sign_pub: bytes
    oidc_sub: str | None = None


def authenticate(request: Any, body: bytes, config: ServerConfig, *, now: float | None = None) -> AuthContext:
    oidc_sub = _oidc(request, config, now=now)
    try:
        sign_pub = verify_request(
            member=request.headers.get("X-Switchbay-Member", ""),
            sign_pub_b64=request.headers.get("X-Switchbay-Sign-Pub", ""),
            ts=request.headers.get("X-Switchbay-Ts", ""),
            signature_b64=request.headers.get("X-Switchbay-Sig", ""),
            method=request.method,
            path=_signed_path(request),
            body=body,
            now=now,
        )
    except SyncError:
        raise
    return AuthContext(
        member_id=request.headers.get("X-Switchbay-Member", ""),
        sign_pub=sign_pub,
        oidc_sub=oidc_sub,
    )


def _signed_path(request: Any) -> str:
    rel = request.rel_url
    if rel.query_string:
        return f"{rel.path}?{rel.query_string}"
    return rel.path


def _oidc(request: Any, config: ServerConfig, *, now: float | None) -> str | None:
    if not config.oidc_issuer:
        return None
    header = request.headers.get("Authorization", "")
    if not header.lower().startswith("bearer "):
        raise SyncError("OIDC bearer token is required", code="oidc_required", status=401)
    token = header.split(" ", 1)[1].strip()
    from switchbay.federation.jwt_jwks import JWKSCache, TokenError, validate

    cache = JWKSCache(url=config.oidc_jwks_url or "https://invalid.example/jwks")
    if config.oidc_jwks:
        cache.keys = dict(config.oidc_jwks)
        cache.fetched_at = time.time() if now is None else now
    try:
        claims = validate(
            token,
            cache=cache,
            issuer=config.oidc_issuer,
            audience=config.oidc_audience,
            now=now,
        )
    except TokenError as exc:
        raise SyncError(str(exc), code="oidc_rejected", status=401) from exc
    return str(claims.get("sub") or "")


def decode_key(text: str, *, what: str) -> bytes:
    raw = b64decode(text)
    if len(raw) != 32:
        raise SyncError(f"{what} must be 32 bytes")
    return raw
