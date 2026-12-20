"""Encrypted attachment bytes.

The default store is a directory on disk. ``s3`` speaks the AWS
Signature Version 4 to any S3-compatible endpoint. The bytes are the
ciphertext the client uploaded. This module does not decrypt them.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

from switchbay.sync.errors import SyncError

DEFAULT_MAX_BYTES = 25 * 1024 * 1024


class DiskBlobStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, thread_id: str, blob_id: str) -> Path:
        _safe(thread_id)
        _safe(blob_id)
        return self.root / thread_id / blob_id

    def put(self, thread_id: str, blob_id: str, data: bytes) -> None:
        path = self._path(thread_id, blob_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def get(self, thread_id: str, blob_id: str) -> bytes:
        path = self._path(thread_id, blob_id)
        if not path.is_file():
            raise SyncError("attachment not found", code="not_found", status=404)
        return path.read_bytes()

    def delete(self, thread_id: str, blob_id: str) -> None:
        path = self._path(thread_id, blob_id)
        try:
            path.unlink()
        except FileNotFoundError:
            pass


class S3BlobStore:
    def __init__(
        self,
        *,
        bucket: str,
        region: str,
        access_key: str,
        secret_key: str,
        endpoint: str = "",
    ):
        if not bucket or not access_key or not secret_key:
            raise SyncError("S3 blob storage needs a bucket, access key, and secret key")
        self.bucket = bucket
        self.region = region or "us-east-1"
        self.access_key = access_key
        self.secret_key = secret_key
        self.endpoint = endpoint.rstrip("/")

    def put(self, thread_id: str, blob_id: str, data: bytes) -> None:
        self._send("PUT", thread_id, blob_id, data)

    def get(self, thread_id: str, blob_id: str) -> bytes:
        status, body = self._send("GET", thread_id, blob_id, b"")
        if status == 404:
            raise SyncError("attachment not found", code="not_found", status=404)
        return body

    def delete(self, thread_id: str, blob_id: str) -> None:
        self._send("DELETE", thread_id, blob_id, b"")

    def _send(self, method: str, thread_id: str, blob_id: str, data: bytes) -> tuple[int, bytes]:
        _safe(thread_id)
        _safe(blob_id)
        key = f"{thread_id}/{blob_id}"
        if self.endpoint:
            url = f"{self.endpoint}/{self.bucket}/{key}"
            host = self.endpoint.split("://", 1)[-1]
            canonical_uri = f"/{self.bucket}/{key}"
        else:
            host = f"{self.bucket}.s3.{self.region}.amazonaws.com"
            url = f"https://{host}/{key}"
            canonical_uri = "/" + key
        now = datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        payload_hash = hashlib.sha256(data).hexdigest()
        headers = {
            "host": host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        signed = sign_v4(
            method=method,
            canonical_uri=canonical_uri,
            canonical_query="",
            headers=headers,
            payload_hash=payload_hash,
            access_key=self.access_key,
            secret_key=self.secret_key,
            region=self.region,
            service="s3",
            amz_date=amz_date,
        )
        req = Request(url, data=data if method in ("PUT", "POST") else None, method=method)
        for name, value in headers.items():
            if name == "host":
                continue
            req.add_header(name, value)
        req.add_header("Authorization", signed)
        try:
            with urlopen(req, timeout=30) as resp:  # noqa: S310 — operator-configured endpoint
                return resp.status, resp.read()
        except Exception as exc:  # noqa: BLE001
            status = getattr(exc, "code", None)
            if status:
                body = exc.read() if hasattr(exc, "read") else b""
                if status >= 400:
                    raise SyncError(f"blob store returned {status}", status=int(status)) from exc
                return int(status), body
            raise SyncError(f"blob store request failed: {exc}") from exc


def sign_v4(
    *,
    method: str,
    canonical_uri: str,
    canonical_query: str,
    headers: dict[str, str],
    payload_hash: str,
    access_key: str,
    secret_key: str,
    region: str,
    service: str,
    amz_date: str,
) -> str:
    """AWS Signature Version 4 Authorization header value."""
    lowered = {key.lower(): " ".join(value.split()) for key, value in headers.items()}
    signed_names = ";".join(sorted(lowered))
    canonical_headers = "".join(f"{name}:{lowered[name]}\n" for name in sorted(lowered))
    canonical = "\n".join([
        method.upper(),
        canonical_uri,
        canonical_query,
        canonical_headers,
        signed_names,
        payload_hash,
    ])
    scope_date = amz_date[:8]
    scope = f"{scope_date}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256",
        amz_date,
        scope,
        hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    ])
    key = _hmac(("AWS4" + secret_key).encode("utf-8"), scope_date)
    key = _hmac(key, region)
    key = _hmac(key, service)
    key = _hmac(key, "aws4_request")
    signature = hmac.new(key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return (
        "AWS4-HMAC-SHA256 "
        f"Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_names}, "
        f"Signature={signature}"
    )


def _hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _safe(value: str) -> None:
    if not value or "/" in value or "\\" in value or value in (".", "..") or ".." in value:
        raise SyncError("invalid attachment id")
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    if any(ch not in allowed for ch in value):
        raise SyncError("invalid attachment id")

