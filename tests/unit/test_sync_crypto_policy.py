"""Crypto, policy, and local-store checks for thread sharing."""

from __future__ import annotations

import importlib.util
import json
import os
import stat

import pytest

from switchbay import admin_policy, conversations
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from switchbay.sync.client import ThreadSync
from switchbay.sync.crypto import (
    Identity,
    b64encode,
    event_signing_bytes,
    generate_thread_key,
    issue_agent_cert,
    issue_invite,
    message_aad,
    open_sealed,
    parse_invite,
    seal,
    unwrap_thread_key,
    wrap_thread_key,
)
from switchbay.sync.errors import PolicyLocked, SharingDisabled, SyncError
from switchbay.sync.identity import identity_path, load_or_create
from switchbay.sync.localstore import LocalStore, db_path
from switchbay.sync.policy import configure, effective, require_sharing
from switchbay.sync.registry import build
from switchbay.sync.transport import TRANSPORT_METHODS
from switchbay.syncserver.blobs import DEFAULT_MAX_BYTES, sign_v4
from switchbay.syncserver.store import open_store, postgres_schema_sql


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("SWITCHBAY_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("SWITCHBAY_PROFILE", raising=False)
    policy = tmp_path / "admin.json"
    policy.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(policy))
    admin_policy.reset_cache()
    yield tmp_path
    admin_policy.reset_cache()


def _policy(home, body: dict) -> None:
    path = home / "admin.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    admin_policy.reset_cache()


def test_thread_key_round_trip():
    alice = Identity.generate("Ada")
    bob = Identity.generate("Bea")
    thread_key = generate_thread_key()
    wrapped = wrap_thread_key(
        thread_key, alice.kx_private, bob.kx_pub,
        thread_id="t" * 16, epoch=1, recipient_id=bob.member_id,
    )
    assert unwrap_thread_key(
        wrapped, bob.kx_private,
        thread_id="t" * 16, epoch=1, recipient_id=bob.member_id,
    ) == thread_key
    with pytest.raises(SyncError):
        unwrap_thread_key(
            wrapped, bob.kx_private,
            thread_id="t" * 16, epoch=2, recipient_id=bob.member_id,
        )
    with pytest.raises(SyncError):
        unwrap_thread_key(
            wrapped, alice.kx_private,
            thread_id="t" * 16, epoch=1, recipient_id=alice.member_id,
        )


def test_message_seal_rejects_a_different_key():
    key = generate_thread_key()
    other = generate_thread_key()
    aad = message_aad("thread", 1, "client", "sender")
    nonce, ciphertext = seal(key, b"hello", aad)
    assert open_sealed(key, nonce, ciphertext, aad) == b"hello"
    with pytest.raises(SyncError):
        open_sealed(other, nonce, ciphertext, aad)


def test_invite_expires_and_parses():
    alice = Identity.generate("Ada")
    token = issue_invite(
        alice, thread_id="a" * 32, server_url="https://sync.example", role="editor",
    )
    body = parse_invite(token)
    assert body["role"] == "editor"
    assert body["server"] == "https://sync.example"
    expired = issue_invite(
        alice, thread_id="a" * 32, server_url="https://sync.example",
        role="viewer", ttl_seconds=-10,
    )
    with pytest.raises(SyncError, match="expired"):
        parse_invite(expired)


def test_identity_file_is_owner_only(home):
    ident = load_or_create("Ada")
    path = identity_path()
    again = load_or_create()
    assert again.member_id == ident.member_id
    assert path.is_file()
    # Windows only has a read-only flag, so st_mode stays 0o666 there.
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_sync_tables_live_in_conversations_db(home):
    workspace = home / "workspace"
    workspace.mkdir()
    local = conversations.new_thread(workspace, "notes")
    store = LocalStore(workspace)
    assert store.shared_count() == 0
    store.audit("a" * 16, "join", "ed25519:test", {})
    assert db_path(workspace).is_file()
    import sqlite3
    conn = sqlite3.connect(db_path(workspace))
    names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert "threads" in names
    assert "sync_threads" in names
    assert "sync_outbox" in names
    assert local


def test_sharing_stays_off_without_a_server(home):
    view = effective()
    assert view["enabled"] is False
    assert view["reason"] == "no_sync_server"
    with pytest.raises(SharingDisabled):
        require_sharing()


def test_enterprise_lock_rejects_another_server(home):
    _policy(home, {
        "profile": "enterprise",
        "features": {"thread_sharing": True},
        "thread_sync": {
            "lock": True,
            "backends": ["e2ee"],
            "server_url": "https://sync.example",
        },
    })
    view = effective()
    assert view["lock"] is True
    assert view["enabled"] is True
    assert view["server_url"] == "https://sync.example"
    with pytest.raises(PolicyLocked):
        configure(server_url="https://other.example")
    with pytest.raises(PolicyLocked):
        require_sharing(server_url="https://other.example")


def test_enterprise_default_disables_sharing(home):
    _policy(home, {"profile": "enterprise"})
    assert effective()["feature_enabled"] is False
    with pytest.raises(SharingDisabled):
        require_sharing(server_url="https://sync.example")


def test_teams_name_is_reserved_until_an_adapter_exists(home):
    _policy(home, {
        "profile": "open",
        "features": {"thread_sharing": True},
        "thread_sync": {"backends": ["e2ee", "teams"], "server_url": "https://sync.example"},
    })
    configure(backend="teams")
    with pytest.raises(SharingDisabled, match="not available"):
        require_sharing()
    with pytest.raises(SyncError, match="not available"):
        build("teams")
    with pytest.raises(SyncError, match="unknown"):
        build("carrier-pigeon")


def test_transport_has_no_tool_execution():
    assert "execute_tool" not in TRANSPORT_METHODS
    assert "push_event" in TRANSPORT_METHODS
    assert "upload_attachment" in TRANSPORT_METHODS
    assert "remove_member" in TRANSPORT_METHODS


def test_attachment_limit_defaults_to_25_mb():
    assert DEFAULT_MAX_BYTES == 25 * 1024 * 1024


def test_s3_signature_matches_the_aws_get_object_example():
    # AWS general reference, Signature Version 4, GET Object.
    payload = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    header = sign_v4(
        method="GET",
        canonical_uri="/test.txt",
        canonical_query="",
        headers={
            "host": "examplebucket.s3.amazonaws.com",
            "range": "bytes=0-9",
            "x-amz-content-sha256": payload,
            "x-amz-date": "20130524T000000Z",
        },
        payload_hash=payload,
        access_key="AKIAIOSFODNN7EXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
        service="s3",
        amz_date="20130524T000000Z",
    )
    assert header.endswith(
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    )


def test_postgres_schema_and_missing_driver():
    sql = postgres_schema_sql()
    assert "BYTEA" in sql
    assert "BLOB" not in sql
    if importlib.util.find_spec("psycopg") is None:
        with pytest.raises(SyncError, match="psycopg"):
            open_store("postgresql://127.0.0.1/switchbay")
    else:
        with pytest.raises(Exception):
            open_store("postgresql://127.0.0.1:1/switchbay_not_running")


def test_retention_deletes_old_blob_rows(home):
    import time
    store = open_store(f"sqlite:///{home / 'sync.db'}")
    store.create_thread(
        thread_id="abcd1234abcd1234",
        owner_id="ed25519:owner",
        sign_pub=b"k" * 32,
        kx_pub=b"x" * 32,
        display_name="Ada",
        epoch=1,
        wraps={"ed25519:owner": b"wrap"},
    )
    store.record_blob("abcd1234abcd1234", "ed25519:owner", "blobblob", 4, 4)
    assert store.pop_expired(time.time(), None) == []
    expired = store.pop_expired(time.time() + 60, 1)
    assert expired == [("abcd1234abcd1234", "blobblob")]
    assert store.pop_expired(time.time() + 120, 1) == []


def test_s3_store_puts_and_gets_ciphertext():
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from switchbay.syncserver.blobs import S3BlobStore

    saved: dict[str, object] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_PUT(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            saved["body"] = self.rfile.read(length)
            saved["auth"] = self.headers.get("Authorization")
            self.send_response(200)
            self.end_headers()

        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.end_headers()
            self.wfile.write(saved["body"])

        def log_message(self, format, *args):  # noqa: A003
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        store = S3BlobStore(
            bucket="bucket",
            region="us-east-1",
            access_key="AKIAIOSFODNN7EXAMPLE",
            secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            endpoint=f"http://127.0.0.1:{port}",
        )
        store.put("threadthread", "blobblob", b"cipher-bytes")
        assert saved["body"] == b"cipher-bytes"
        assert str(saved["auth"]).startswith("AWS4-HMAC-SHA256 ")
        assert store.get("threadthread", "blobblob") == b"cipher-bytes"
    finally:
        server.shutdown()
        server.server_close()


def test_agent_event_rejects_a_sender_that_is_not_the_certified_agent(home):
    editor = Identity.generate("Ada")
    agent_key = Ed25519PrivateKey.generate()
    agent_pub = agent_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )
    remote = "ab" * 16
    agent_id, cert = issue_agent_cert(
        editor, thread_id=remote, agent_sign_pub=agent_pub, name="Switch Bay",
    )
    workspace = home / "agent-ws"
    workspace.mkdir()
    client = ThreadSync(workspace, identity=editor)
    client.store.upsert_member(remote, {
        "member_id": editor.member_id,
        "role": "owner",
        "sign_pub": editor.sign_pub,
        "kx_pub": editor.kx_pub,
        "kind": "person",
        "display_name": "Ada",
        "status": "active",
    })
    nonce = b"\x01" * 12
    ciphertext = b"not-the-real-body"
    wrong_sender = "ed25519:not-the-agent"
    signed = event_signing_bytes(
        thread_id=remote,
        client_id="c" * 16,
        key_epoch=1,
        sender_id=wrong_sender,
        sender_kind="agent",
        nonce=nonce,
        ciphertext=ciphertext,
    )
    event = {
        "sender_id": wrong_sender,
        "sender_kind": "agent",
        "editor_id": editor.member_id,
        "agent_cert": cert,
        "signature": b64encode(agent_key.sign(signed)),
    }
    with pytest.raises(SyncError, match="agent id"):
        client._verify_event(remote, event, signed)
    ok = event_signing_bytes(
        thread_id=remote,
        client_id="c" * 16,
        key_epoch=1,
        sender_id=agent_id,
        sender_kind="agent",
        nonce=nonce,
        ciphertext=ciphertext,
    )
    event["sender_id"] = agent_id
    event["signature"] = b64encode(agent_key.sign(ok))
    client._verify_event(remote, event, ok)


def test_invite_wrap_is_kept_only_for_its_epoch(home):
    from switchbay.syncserver.store import open_store

    thread_id = "abcd1234abcd1234"
    owner = "ed25519:owner"
    joiner = "ed25519:joiner"
    store = open_store(f"sqlite:///{home / 'invites.db'}")
    store.create_thread(
        thread_id=thread_id,
        owner_id=owner,
        sign_pub=b"k" * 32,
        kx_pub=b"x" * 32,
        display_name="Ada",
        epoch=1,
        wraps={owner: b"self"},
    )
    store.register_invite(
        token_hash="h" * 64,
        thread_id=thread_id,
        jti="j" * 16,
        role="editor",
        exp=10**12,
        recipient_id="",
        inviter_id=owner,
        wrap=b"epoch-one",
    )
    store.consume_invite(
        token_hash="h" * 64,
        member_id=joiner,
        sign_pub=b"j" * 32,
        kx_pub=b"y" * 32,
        display_name="Bea",
    )
    assert store.wraps_for(thread_id, joiner)[0]["epoch"] == 1

    store.register_invite(
        token_hash="i" * 64,
        thread_id=thread_id,
        jti="k" * 16,
        role="viewer",
        exp=10**12,
        recipient_id="",
        inviter_id=owner,
        wrap=b"also-epoch-one",
    )
    with store._lock:
        store._exec("UPDATE threads SET current_epoch = 2 WHERE id = ?", (thread_id,))
    late = "ed25519:late"
    store.consume_invite(
        token_hash="i" * 64,
        member_id=late,
        sign_pub=b"l" * 32,
        kx_pub=b"z" * 32,
        display_name="Late",
    )
    assert store.wraps_for(thread_id, late) == []
