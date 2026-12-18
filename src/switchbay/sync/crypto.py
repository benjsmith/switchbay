"""Device identity, thread keys, invites, and agent certificates.

Message bodies use AES-256-GCM under a per-thread key. That key is
wrapped to each member with X25519 and HKDF. Signing uses Ed25519.
The sync server stores the ciphertext and the wraps. It does not
receive the thread key.

A removed member keeps any key epoch they already unwrapped, which is
how they still read history they already have. New epochs are wrapped
only to members who remain.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import uuid
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .errors import SyncError

INVITE_TTL_SECONDS = 24 * 60 * 60
INVITE_PREFIX = "switchbay-share:v1."
ROLES = ("owner", "editor", "viewer")
INVITE_ROLES = ("owner", "editor", "viewer")
_WRAP_INFO = b"switchbay-thread-key-v1"
_WRAP_AAD = b"switchbay-wrap-v1"
_MSG_AAD_PREFIX = b"switchbay-sync-v1"
_BLOB_AAD_PREFIX = b"switchbay-blob-v1"
_REQ_SKEW_SECONDS = 300


def b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(text + pad)
    except Exception as exc:  # noqa: BLE001
        raise SyncError("invalid base64") from exc


def canonical(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _raw_public(key) -> bytes:
    return key.public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )


def member_id_from_pub(sign_pub: bytes) -> str:
    if len(sign_pub) != 32:
        raise SyncError("signing key must be 32 bytes")
    return "ed25519:" + b64encode(sign_pub)


@dataclass
class Identity:
    """This install's signing key and key-exchange key."""

    sign_private: Ed25519PrivateKey
    kx_private: X25519PrivateKey
    display_name: str = ""

    @classmethod
    def generate(cls, display_name: str = "") -> Identity:
        return cls(Ed25519PrivateKey.generate(), X25519PrivateKey.generate(), display_name)

    @property
    def sign_pub(self) -> bytes:
        return _raw_public(self.sign_private.public_key())

    @property
    def kx_pub(self) -> bytes:
        return _raw_public(self.kx_private.public_key())

    @property
    def member_id(self) -> str:
        return member_id_from_pub(self.sign_pub)

    def sign(self, message: bytes) -> bytes:
        return self.sign_private.sign(message)

    def to_json(self) -> dict:
        sign_raw = self.sign_private.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        kx_raw = self.kx_private.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        return {
            "v": 1,
            "sign_priv": b64encode(sign_raw),
            "kx_priv": b64encode(kx_raw),
            "display_name": self.display_name,
        }

    @classmethod
    def from_json(cls, data: dict) -> Identity:
        if int(data.get("v") or 0) != 1:
            raise SyncError("unknown identity version")
        sign = Ed25519PrivateKey.from_private_bytes(b64decode(str(data["sign_priv"])))
        kx = X25519PrivateKey.from_private_bytes(b64decode(str(data["kx_priv"])))
        return cls(sign, kx, str(data.get("display_name") or ""))


def verify_signature(sign_pub: bytes, message: bytes, signature: bytes) -> None:
    try:
        Ed25519PublicKey.from_public_bytes(sign_pub).verify(signature, message)
    except Exception as exc:  # noqa: BLE001
        raise SyncError("signature rejected", code="bad_signature", status=401) from exc


def request_message(ts: int, method: str, path: str, body: bytes) -> bytes:
    digest = hashlib.sha256(body).digest()
    return f"{int(ts)}\n{method.upper()}\n{path}\n".encode("ascii") + digest


def sign_request(identity: Identity, method: str, path: str, body: bytes, ts: int | None = None) -> dict[str, str]:
    stamp = int(time.time()) if ts is None else int(ts)
    message = request_message(stamp, method, path, body)
    return {
        "X-Switchbay-Member": identity.member_id,
        "X-Switchbay-Sign-Pub": b64encode(identity.sign_pub),
        "X-Switchbay-Ts": str(stamp),
        "X-Switchbay-Sig": b64encode(identity.sign(message)),
    }


def verify_request(
    *,
    member: str,
    sign_pub_b64: str,
    ts: str,
    signature_b64: str,
    method: str,
    path: str,
    body: bytes,
    now: float | None = None,
) -> bytes:
    """Return the verified signing public key."""
    try:
        stamp = int(ts)
    except (TypeError, ValueError) as exc:
        raise SyncError("missing request timestamp", code="bad_signature", status=401) from exc
    current = time.time() if now is None else now
    if abs(current - stamp) > _REQ_SKEW_SECONDS:
        raise SyncError("request timestamp is outside the allowed window", code="bad_signature", status=401)
    try:
        sign_pub = b64decode(sign_pub_b64)
        signature = b64decode(signature_b64)
    except SyncError as exc:
        raise SyncError("invalid request signature", code="bad_signature", status=401) from exc
    if member_id_from_pub(sign_pub) != member:
        raise SyncError("member id does not match the signing key", code="bad_signature", status=401)
    verify_signature(sign_pub, request_message(stamp, method, path, body), signature)
    return sign_pub


def generate_thread_key() -> bytes:
    return AESGCM.generate_key(bit_length=256)


def wrap_aad(thread_id: str, epoch: int, recipient_id: str) -> bytes:
    """Bind a wrapped thread key to one thread, epoch, and recipient.

    A server that stores these blobs cannot move a wrap to another
    thread or epoch and have it open.
    """
    return _WRAP_AAD + b"|" + canonical({
        "epoch": int(epoch),
        "recipient_id": recipient_id,
        "thread_id": thread_id,
    })


def wrap_thread_key(
    thread_key: bytes,
    wrapper: X25519PrivateKey,
    recipient_pub: bytes,
    *,
    thread_id: str,
    epoch: int,
    recipient_id: str,
) -> bytes:
    if len(thread_key) != 32:
        raise SyncError("thread key must be 32 bytes")
    if len(recipient_pub) != 32:
        raise SyncError("recipient key must be 32 bytes")
    shared = wrapper.exchange(X25519PublicKey.from_public_bytes(recipient_pub))
    salt = os.urandom(16)
    kek = HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=_WRAP_INFO).derive(shared)
    nonce = os.urandom(12)
    ct = AESGCM(kek).encrypt(nonce, thread_key, wrap_aad(thread_id, epoch, recipient_id))
    return bytes([1]) + _raw_public(wrapper.public_key()) + salt + nonce + ct


def unwrap_thread_key(
    blob: bytes,
    recipient: X25519PrivateKey,
    *,
    thread_id: str,
    epoch: int,
    recipient_id: str,
) -> bytes:
    if len(blob) < 1 + 32 + 16 + 12 + 16 or blob[0] != 1:
        raise SyncError("unknown key wrap")
    wrapper_pub = blob[1:33]
    salt = blob[33:49]
    nonce = blob[49:61]
    ct = blob[61:]
    shared = recipient.exchange(X25519PublicKey.from_public_bytes(wrapper_pub))
    kek = HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=_WRAP_INFO).derive(shared)
    try:
        return AESGCM(kek).decrypt(nonce, ct, wrap_aad(thread_id, epoch, recipient_id))
    except InvalidTag as exc:
        raise SyncError("key wrap rejected") from exc


def message_aad(thread_id: str, epoch: int, client_id: str, sender_id: str) -> bytes:
    return _MSG_AAD_PREFIX + b"|" + canonical({
        "client_id": client_id,
        "epoch": int(epoch),
        "sender_id": sender_id,
        "thread_id": thread_id,
    })


def blob_aad(thread_id: str, blob_id: str, epoch: int) -> bytes:
    return _BLOB_AAD_PREFIX + b"|" + canonical({
        "blob_id": blob_id,
        "epoch": int(epoch),
        "thread_id": thread_id,
    })


def seal(key: bytes, plaintext: bytes, aad: bytes) -> tuple[bytes, bytes]:
    nonce = os.urandom(12)
    return nonce, AESGCM(key).encrypt(nonce, plaintext, aad)


def open_sealed(key: bytes, nonce: bytes, ciphertext: bytes, aad: bytes) -> bytes:
    try:
        return AESGCM(key).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise SyncError("ciphertext rejected") from exc


def pack_blob(epoch: int, nonce: bytes, ciphertext: bytes) -> bytes:
    if len(nonce) != 12:
        raise SyncError("blob nonce must be 12 bytes")
    return b"SB1" + int(epoch).to_bytes(4, "big") + nonce + ciphertext


def unpack_blob(data: bytes) -> tuple[int, bytes, bytes]:
    if len(data) < 3 + 4 + 12 + 16 or data[:3] != b"SB1":
        raise SyncError("unknown attachment framing")
    epoch = int.from_bytes(data[3:7], "big")
    nonce = data[7:19]
    return epoch, nonce, data[19:]


def event_signing_bytes(
    *,
    thread_id: str,
    client_id: str,
    key_epoch: int,
    sender_id: str,
    sender_kind: str,
    nonce: bytes,
    ciphertext: bytes,
) -> bytes:
    return canonical({
        "ciphertext": b64encode(ciphertext),
        "client_id": client_id,
        "key_epoch": int(key_epoch),
        "nonce": b64encode(nonce),
        "sender_id": sender_id,
        "sender_kind": sender_kind,
        "thread_id": thread_id,
    })


def issue_invite(
    identity: Identity,
    *,
    thread_id: str,
    server_url: str,
    role: str,
    recipient_id: str = "",
    ttl_seconds: int = INVITE_TTL_SECONDS,
    now: float | None = None,
) -> str:
    if role not in INVITE_ROLES:
        raise SyncError(f"invite role must be one of {', '.join(INVITE_ROLES)}")
    stamp = time.time() if now is None else now
    body = {
        "v": 1,
        "jti": uuid.uuid4().hex,
        "thread_id": thread_id,
        "server": server_url.rstrip("/"),
        "role": role,
        "exp": int(stamp + ttl_seconds),
        "inviter": identity.member_id,
        "recipient": recipient_id or "",
    }
    raw = canonical(body)
    token = INVITE_PREFIX + b64encode(raw) + "." + b64encode(identity.sign(raw))
    return token


def parse_invite(token: str, *, now: float | None = None, check_exp: bool = True) -> dict:
    if not token.startswith(INVITE_PREFIX):
        raise SyncError("invite link is not a Switch Bay share link")
    rest = token[len(INVITE_PREFIX):]
    if rest.count(".") != 1:
        raise SyncError("invite link is malformed")
    body_b64, sig_b64 = rest.split(".", 1)
    raw = b64decode(body_b64)
    signature = b64decode(sig_b64)
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SyncError("invite link is malformed") from exc
    if not isinstance(body, dict) or int(body.get("v") or 0) != 1:
        raise SyncError("invite link is malformed")
    if canonical(body) != raw:
        raise SyncError("invite link is malformed")
    current = time.time() if now is None else now
    if check_exp and current > float(body.get("exp") or 0):
        raise SyncError("invite link has expired", code="invite_expired")
    body["_raw"] = raw
    body["_sig"] = signature
    body["_token"] = token
    return body


def verify_invite(token: str, inviter_sign_pub: bytes, *, now: float | None = None) -> dict:
    body = parse_invite(token, now=now, check_exp=True)
    if member_id_from_pub(inviter_sign_pub) != str(body.get("inviter") or ""):
        raise SyncError("invite signer does not match the inviter")
    verify_signature(inviter_sign_pub, body["_raw"], body["_sig"])
    return body


def agent_cert_body(
    *,
    thread_id: str,
    agent_id: str,
    agent_sign_pub: bytes,
    editor_id: str,
    name: str,
) -> dict:
    return {
        "v": 1,
        "thread_id": thread_id,
        "agent_id": agent_id,
        "agent_sign_pub": b64encode(agent_sign_pub),
        "editor_id": editor_id,
        "name": name[:80],
    }


def issue_agent_cert(editor: Identity, *, thread_id: str, agent_sign_pub: bytes, name: str) -> tuple[str, str]:
    """Return ``(agent_id, cert)``. The agent id is the agent's own signing key."""
    agent_id = member_id_from_pub(agent_sign_pub)
    body = agent_cert_body(
        thread_id=thread_id,
        agent_id=agent_id,
        agent_sign_pub=agent_sign_pub,
        editor_id=editor.member_id,
        name=name,
    )
    raw = canonical(body)
    cert = b64encode(raw) + "." + b64encode(editor.sign(raw))
    return agent_id, cert


def verify_agent_cert(cert: str, *, thread_id: str, editor_sign_pub: bytes) -> dict:
    if cert.count(".") != 1:
        raise SyncError("agent certificate is malformed")
    raw_b64, sig_b64 = cert.split(".", 1)
    raw = b64decode(raw_b64)
    signature = b64decode(sig_b64)
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SyncError("agent certificate is malformed") from exc
    if canonical(body) != raw:
        raise SyncError("agent certificate is malformed")
    if str(body.get("thread_id") or "") != thread_id:
        raise SyncError("agent certificate is for a different thread")
    if str(body.get("editor_id") or "") != member_id_from_pub(editor_sign_pub):
        raise SyncError("agent certificate signer does not match the editor")
    if str(body.get("agent_id") or "") != member_id_from_pub(b64decode(str(body.get("agent_sign_pub") or ""))):
        raise SyncError("agent id does not match the agent key")
    verify_signature(editor_sign_pub, raw, signature)
    return body


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
