"""``switchbay sync-server`` — a small store-and-forward server.

SQLite and a local blob directory are enough to run it. Postgres and
S3 are optional. TLS is the default; ``--http`` is only for a loopback
listener unless ``--allow-insecure-http`` is set.
"""

from __future__ import annotations

import argparse
import datetime
import os
import socket
from pathlib import Path

from aiohttp import web

from switchbay.syncserver.app import build_app
from switchbay.syncserver.auth import ServerConfig
from switchbay.syncserver.blobs import DEFAULT_MAX_BYTES


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="switchbay sync-server")
    parser.add_argument("--data", default=os.environ.get("SWITCHBAY_SYNC_DATA", "./switchbay-sync-data"))
    parser.add_argument("--host", default=os.environ.get("SWITCHBAY_SYNC_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SWITCHBAY_SYNC_PORT", "8443")))
    parser.add_argument("--database", default=os.environ.get("SWITCHBAY_SYNC_DATABASE", ""))
    parser.add_argument("--http", action="store_true", default=_env_flag("SWITCHBAY_SYNC_HTTP"))
    parser.add_argument("--allow-insecure-http", action="store_true", default=_env_flag("SWITCHBAY_SYNC_ALLOW_INSECURE_HTTP"))
    parser.add_argument("--cert", default=os.environ.get("SWITCHBAY_SYNC_CERT", ""))
    parser.add_argument("--key", default=os.environ.get("SWITCHBAY_SYNC_KEY", ""))
    parser.add_argument("--blob-backend", default=os.environ.get("SWITCHBAY_SYNC_BLOB_BACKEND", "disk"), choices=("disk", "s3"))
    parser.add_argument("--blob-dir", default=os.environ.get("SWITCHBAY_SYNC_BLOB_DIR", ""))
    parser.add_argument("--max-bytes", type=int, default=int(os.environ.get("SWITCHBAY_SYNC_MAX_BYTES", str(DEFAULT_MAX_BYTES))))
    parser.add_argument("--retention-days", type=float, default=float(os.environ.get("SWITCHBAY_SYNC_RETENTION_DAYS", "0")))
    parser.add_argument("--s3-bucket", default=os.environ.get("SWITCHBAY_SYNC_S3_BUCKET", ""))
    parser.add_argument("--s3-region", default=os.environ.get("SWITCHBAY_SYNC_S3_REGION", "us-east-1"))
    parser.add_argument("--s3-access-key", default=os.environ.get("SWITCHBAY_SYNC_S3_ACCESS_KEY", ""))
    parser.add_argument("--s3-secret-key", default=os.environ.get("SWITCHBAY_SYNC_S3_SECRET_KEY", ""))
    parser.add_argument("--s3-endpoint", default=os.environ.get("SWITCHBAY_SYNC_S3_ENDPOINT", ""))
    parser.add_argument("--oidc-issuer", default=os.environ.get("SWITCHBAY_SYNC_OIDC_ISSUER", ""))
    parser.add_argument("--oidc-audience", default=os.environ.get("SWITCHBAY_SYNC_OIDC_AUDIENCE", ""))
    parser.add_argument("--oidc-jwks-url", default=os.environ.get("SWITCHBAY_SYNC_OIDC_JWKS", ""))
    args = parser.parse_args(argv)

    if args.http and not _loopback(args.host) and not args.allow_insecure_http:
        print("refusing plaintext HTTP on a non-loopback address; pass --allow-insecure-http to override")
        return 2

    data = Path(args.data).expanduser()
    data.mkdir(parents=True, exist_ok=True)
    database = args.database.strip() or f"sqlite:///{data / 'sync.db'}"
    retention = _retention(args.retention_days)
    config = ServerConfig(
        database_url=database,
        blob_dir=args.blob_dir or str(data / "blobs"),
        blob_backend=args.blob_backend,
        max_bytes=args.max_bytes,
        retention_seconds=retention,
        s3_bucket=args.s3_bucket,
        s3_region=args.s3_region,
        s3_access_key=args.s3_access_key,
        s3_secret_key=args.s3_secret_key,
        s3_endpoint=args.s3_endpoint,
        oidc_issuer=args.oidc_issuer,
        oidc_audience=args.oidc_audience,
        oidc_jwks_url=args.oidc_jwks_url,
    )
    ssl_context = None
    if not args.http:
        cert, key = _cert_paths(args.cert, args.key, data)
        import ssl
        ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_context.load_cert_chain(cert, key)
    scheme = "http" if args.http else "https"
    print(f"switchbay sync server on {scheme}://{args.host}:{args.port} ({config.blob_backend}, {database})")
    web.run_app(
        build_app(config),
        host=args.host,
        port=args.port,
        ssl_context=ssl_context,
        print=None,
    )
    return 0


def _retention(days: float) -> float | None:
    seconds_env = os.environ.get("SWITCHBAY_SYNC_RETENTION_SECONDS", "").strip()
    if seconds_env:
        value = float(seconds_env)
        return value if value > 0 else None
    if days and days > 0:
        return days * 86400
    return None


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def _loopback(host: str) -> bool:
    return host in ("127.0.0.1", "::1", "localhost")


def _cert_paths(cert: str, key: str, data: Path) -> tuple[str, str]:
    if cert and key:
        return cert, key
    cert_path = data / "tls.crt"
    key_path = data / "tls.key"
    if not cert_path.is_file() or not key_path.is_file():
        _write_self_signed(cert_path, key_path)
        print(f"wrote a self-signed certificate at {cert_path}")
    return str(cert_path), str(key_path)


def _write_self_signed(cert_path: Path, key_path: Path) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, socket.gethostname() or "switchbay-sync")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=825))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
