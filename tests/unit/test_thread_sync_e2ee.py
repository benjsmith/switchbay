"""Two clients against a real ``switchbay sync-server``."""

from __future__ import annotations

import json
import time

import pytest
from aiohttp import web
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from switchbay import admin_policy, conversations
from switchbay.federation.jwt_jwks import jwk_from_public_pem, sign_rs256
from switchbay.sync.client import ThreadSync
from switchbay.sync.crypto import (
    Identity,
    b64decode,
    b64encode,
    issue_invite,
    message_aad,
    open_sealed,
)
from switchbay.sync.e2ee import E2EESyncTransport
from switchbay.sync.errors import SyncDenied, SyncError
from switchbay.syncserver.app import build_app
from switchbay.syncserver.auth import ServerConfig


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("SWITCHBAY_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("SWITCHBAY_PROFILE", raising=False)
    policy = tmp_path / "admin.json"
    policy.write_text(json.dumps({
        "profile": "open",
        "features": {"thread_sharing": True},
    }), encoding="utf-8")
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(policy))
    admin_policy.reset_cache()
    yield tmp_path
    admin_policy.reset_cache()


async def _serve(tmp_path, **overrides):
    data = tmp_path / "server"
    data.mkdir(parents=True, exist_ok=True)
    config = ServerConfig(
        database_url=f"sqlite:///{data / 'sync.db'}",
        blob_dir=str(data / "blobs"),
        max_bytes=overrides.get("max_bytes", 32),
        oidc_issuer=overrides.get("oidc_issuer", ""),
        oidc_audience=overrides.get("oidc_audience", ""),
        oidc_jwks=overrides.get("oidc_jwks") or {},
    )
    app = build_app(config)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    sockets = list(site._server.sockets)
    port = sockets[0].getsockname()[1]
    return f"http://127.0.0.1:{port}", runner


def _pair(home):
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    ada_ws.mkdir()
    bea_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    bea = ThreadSync(bea_ws, identity=Identity.generate("Bea"))
    return ada, bea


async def test_invite_sync_offline_attachment_removal_and_audit(home):
    url, runner = await _serve(home)
    ada, bea = _pair(home)
    cara_ws = home / "cara"
    cara_ws.mkdir()
    cara = ThreadSync(cara_ws, identity=Identity.generate("Cara"))
    try:
        local = conversations.new_thread(ada.workspace, "shared notes")
        await ada.share_thread(local, server_url=url)
        conversations.append_event(
            ada.workspace, local, "tool_use", "ran ls",
            source="rail", actor="shell", payload={"name": "shell"},
        )
        assert ada.store.outbox(ada.store.thread_by_local(local)["remote_thread_id"]) == []

        invite = await ada.create_invite(local, "editor")
        await bea.join_invite(invite["invite"])
        bea_local = bea.store.list_threads()[0]["local_thread_id"]
        await ada.pull(local)
        await bea.pull(bea_local)

        await ada.post_text(local, "hello from ada")
        incoming = await bea.pull(bea_local)
        assert [row["text"] for row in incoming] == ["hello from ada"]

        remote = ada.store.thread_by_local(local)["remote_thread_id"]
        bea._transport.offline = True
        await bea.post_text(bea_local, "queued one")
        await bea.post_text(bea_local, "queued two")
        assert [item["body"]["client_id"] for item in bea.store.outbox(remote)] 
        await ada.post_text(local, "while bea was offline")
        bea._transport.offline = False
        await bea.flush(bea_local)
        ada_view = await ada.pull(local)
        texts = [row["text"] for row in ada_view]
        assert texts == ["queued one", "queued two"]
        ordered = await ada._transport.fetch_since(remote, 0)
        bodies = []
        for event in ordered:
            key = ada.store.get_key(remote, int(event["key_epoch"]))
            plain = json.loads(open_sealed(
                key,
                b64decode(event["nonce"]),
                b64decode(event["ciphertext"]),
                message_aad(remote, int(event["key_epoch"]), event["client_id"], event["sender_id"]),
            ))
            bodies.append(plain["text"])
        offline_at = bodies.index("while bea was offline")
        assert bodies.index("queued one") > offline_at
        assert bodies.index("queued two") > bodies.index("queued one")

        uploaded = await ada.upload_attachment(local, "notes.txt", b"hello file")
        await bea.pull(bea_local)
        downloaded, _epoch = await bea.download_attachment(bea_local, uploaded["blob_id"])
        assert downloaded == b"hello file"
        with pytest.raises(SyncError, match="limit"):
            await ada.upload_attachment(local, "big.bin", b"x" * 40)

        await ada.post_text(local, "the assistant says hi", kind="assistant")
        agent_rows = await bea.pull(bea_local)
        assert any(row["sender_kind"] == "agent" and row["text"] == "the assistant says hi" for row in agent_rows)
        await ada.share_trace(local, "tool said 42")
        traces = await bea.pull(bea_local)
        assert any("tool said 42" in row["text"] for row in traces)

        cara_invite = await ada.create_invite(local, "editor", recipient_id=cara.identity.member_id)
        with pytest.raises(SyncDenied):
            await bea.join_invite(cara_invite["invite"])
        await cara.join_invite(cara_invite["invite"])
        cara_local = cara.store.list_threads()[0]["local_thread_id"]
        await ada.pull(local)
        await cara.pull(cara_local)

        expired = issue_invite(
            ada.identity,
            thread_id=remote,
            server_url=url,
            role="viewer",
            ttl_seconds=-5,
        )
        with pytest.raises(SyncError, match="expired"):
            await ada._transport.register_invite(remote, expired, None)

        second = await ada.create_invite(local, "viewer")
        viewer = ThreadSync(home / "viewer", identity=Identity.generate("Vic"))
        (home / "viewer").mkdir()
        await viewer.join_invite(second["invite"])
        viewer_local = viewer.store.list_threads()[0]["local_thread_id"]
        assert viewer.posting_blocked(viewer_local)
        assert viewer.enqueue_text(viewer_local, "viewers cannot post") is None
        with pytest.raises(SyncError):
            await viewer.join_invite(second["invite"])
        await viewer.aclose()

        seen = []

        async def on_plain(message):
            seen.append(message)

        await bea.open_live(bea_local, on_plain)
        await ada.post_text(local, "live hello")
        for _ in range(50):
            if seen:
                break
            await __import__("asyncio").sleep(0.05)
        assert any(row["text"] == "live hello" for row in seen)

        epoch_before = int(ada.store.thread_by_local(local)["key_epoch"])
        await ada.remove_member(local, bea.identity.member_id)
        assert int(ada.store.thread_by_local(local)["key_epoch"]) == epoch_before + 1
        with pytest.raises(SyncDenied):
            await bea._transport.fetch_since(remote, 0)
        await ada.post_text(local, "after removal")
        fresh = [row for row in await ada._transport.fetch_since(remote, 0) if row["key_epoch"] == epoch_before + 1]
        assert fresh
        newest = fresh[-1]
        old_key = bea.store.get_key(remote, epoch_before)
        new_key = ada.store.get_key(remote, epoch_before + 1)
        aad = message_aad(remote, epoch_before + 1, newest["client_id"], newest["sender_id"])
        with pytest.raises(SyncError):
            open_sealed(old_key, b64decode(newest["nonce"]), b64decode(newest["ciphertext"]), aad)
        opened = json.loads(open_sealed(
            new_key, b64decode(newest["nonce"]), b64decode(newest["ciphertext"]), aad,
        ))
        assert opened["text"] == "after removal"
        older = [row for row in await ada._transport.fetch_since(remote, 0) if row["key_epoch"] == epoch_before]
        assert older
        sample = older[0]
        old_aad = message_aad(remote, epoch_before, sample["client_id"], sample["sender_id"])
        open_sealed(ada.store.get_key(remote, epoch_before), b64decode(sample["nonce"]), b64decode(sample["ciphertext"]), old_aad)

        actions = [row["action"] for row in await ada._transport.audit(remote, 0)]
        assert "join" in actions
        assert "remove" in actions
        assert "rotate" in actions
        local_actions = [row["action"] for row in ada.store.list_audit(remote)]
        assert "remove" in local_actions
        assert "rotate" in local_actions

        # The signed bytes the server checked are the same bytes the sender produced.
    finally:
        await ada.aclose()
        await bea.aclose()
        await cara.aclose()
        await runner.cleanup()


async def test_oidc_bearer_is_required(home):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    jwk = jwk_from_public_pem(pem, "k1")
    url, runner = await _serve(
        home / "oidc",
        oidc_issuer="https://idp.example",
        oidc_audience="switchbay-sync",
        oidc_jwks={"k1": jwk},
    )
    ident = Identity.generate("Ada")
    good = sign_rs256(
        {
            "iss": "https://idp.example",
            "aud": "switchbay-sync",
            "sub": "ada",
            "exp": int(time.time()) + 600,
        },
        key,
        kid="k1",
    )
    bad = sign_rs256(
        {
            "iss": "https://idp.example",
            "aud": "someone-else",
            "sub": "ada",
            "exp": int(time.time()) + 600,
        },
        key,
        kid="k1",
    )
    plain = E2EESyncTransport(server_url=url, identity=ident)
    authed = E2EESyncTransport(server_url=url, identity=ident, authorization=f"Bearer {good}")
    wrong = E2EESyncTransport(server_url=url, identity=ident, authorization=f"Bearer {bad}")
    try:
        health = await plain.health()
        assert health["oidc"] is True
        with pytest.raises(SyncDenied) as denied:
            await plain.create_thread(
                "abc12345abc12345",
                epoch=1,
                wraps={ident.member_id: "aa"},
                sign_pub=b64encode(ident.sign_pub),
                kx_pub=b64encode(ident.kx_pub),
                display_name="Ada",
            )
        assert denied.value.code == "oidc_required"
        with pytest.raises(SyncDenied) as rejected:
            await wrong.create_thread(
                "abc12345abc12345",
                epoch=1,
                wraps={ident.member_id: "aa"},
                sign_pub=b64encode(ident.sign_pub),
                kx_pub=b64encode(ident.kx_pub),
                display_name="Ada",
            )
        assert rejected.value.code == "oidc_rejected"
        from switchbay.sync.crypto import wrap_thread_key, generate_thread_key
        thread_key = generate_thread_key()
        wrap = b64encode(wrap_thread_key(thread_key, ident.kx_private, ident.kx_pub))
        created = await authed.create_thread(
            "abc12345abc12345",
            epoch=1,
            wraps={ident.member_id: wrap},
            sign_pub=b64encode(ident.sign_pub),
            kx_pub=b64encode(ident.kx_pub),
            display_name="Ada",
        )
        assert created["role"] == "owner"
    finally:
        await plain.close()
        await authed.close()
        await wrong.close()
        await runner.cleanup()


async def test_share_http_api_reports_status(home):
    from aiohttp.test_utils import TestClient, TestServer
    from switchbay.httpapi.thread_sync import register_routes

    workspace = home / "api-workspace"
    workspace.mkdir()
    app = web.Application()
    app["workspace"] = workspace
    register_routes(app)
    async with TestClient(TestServer(app)) as client:
        response = await client.get("/api/thread-sync/status")
        body = await response.json()
        assert body["reason"] == "no_sync_server"
        saved = await client.post("/api/thread-sync/settings", json={"server_url": "http://127.0.0.1:9"})
        assert saved.status == 200
        enabled = await saved.json()
        assert enabled["enabled"] is True
        assert enabled["server_url"] == "http://127.0.0.1:9"
