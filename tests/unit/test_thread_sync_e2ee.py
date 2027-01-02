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
        oidc_jwks_url=overrides.get("oidc_jwks_url", ""),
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
        wrap = b64encode(wrap_thread_key(
            thread_key, ident.kx_private, ident.kx_pub,
            thread_id="abc12345abc12345", epoch=1, recipient_id=ident.member_id,
        ))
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


async def test_join_http_focuses_the_shared_thread_and_saves_the_invite_server(home, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from switchbay.httpapi.thread_sync import register_routes
    from switchbay.sync.policy import effective

    url, runner = await _serve(home)
    ada, _bea = _pair(home)
    seen: list[dict] = []

    async def capture(_app, message):
        seen.append(message)

    monkeypatch.setattr("switchbay.daemon._broadcast", capture)
    bea_ws = home / "join-http-bea"
    bea_ws.mkdir()
    app = web.Application()
    app["workspace"] = bea_ws
    app["thread_id"] = conversations.new_thread(bea_ws, "New thread 1")
    register_routes(app)
    try:
        local = conversations.new_thread(ada.workspace, "shared notes")
        await ada.share_thread(local, server_url=url)
        invite = await ada.create_invite(local, "editor")
        async with TestClient(TestServer(app)) as client:
            joined = await client.post("/api/thread-sync/join", json={"invite": invite["invite"]})
            assert joined.status == 200, await joined.text()
            body = await joined.json()
            thread_id = body["thread"]["local_thread_id"]
            assert body["shared"] is True
        # The join handler focuses the new shared thread on the daemon.
        assert app["thread_id"] == thread_id
        assert any(
            msg.get("name") == "thread_focused"
            and (msg.get("value") or {}).get("thread_id") == thread_id
            for msg in seen
        )
        assert effective()["server_url"] == url.rstrip("/")
        titles = [
            row["title"]
            for row in conversations.list_threads(bea_ws)
        ]
        assert "Shared thread" in titles
        client_slot = app.get("thread_sync_slot") or {}
        joined_client = client_slot.get("client")
        if joined_client is not None:
            await joined_client.aclose()
        await ada.aclose()
    finally:
        await runner.cleanup()


async def test_a_new_member_receives_history_after_the_key_is_published(home):
    url, runner = await _serve(home)
    ada_ws = home / "hist-ada"
    cara_ws = home / "hist-cara"
    ada_ws.mkdir()
    cara_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    cara = ThreadSync(cara_ws, identity=Identity.generate("Cara"))
    try:
        local = conversations.new_thread(ada_ws, "notes")
        await ada.share_thread(local, server_url=url)
        await ada.post_text(local, "before one")
        await ada.post_text(local, "before two")
        invite = await ada.create_invite(local, "editor")
        await cara.join_invite(invite["invite"])
        cara_local = cara.store.list_threads()[0]["local_thread_id"]
        # Joining pulls before the owner has published a wrap. The cursor
        # has to stay put so the history is still available afterwards.
        assert int(cara.store.thread_by_local(cara_local)["last_seq"]) == 0
        await ada.pull(local)
        got = await cara.pull(cara_local)
        assert [row["text"] for row in got] == ["before one", "before two"]
    finally:
        await ada.aclose()
        await cara.aclose()
        await runner.cleanup()


async def test_join_after_rotation_receives_the_current_epoch(home):
    url, runner = await _serve(home)
    ada, bea = _pair(home)
    cara_ws = home / "cara-after-rotation"
    cara_ws.mkdir()
    cara = ThreadSync(cara_ws, identity=Identity.generate("Cara"))
    try:
        local = conversations.new_thread(ada.workspace, "rotated")
        await ada.share_thread(local, server_url=url)
        invited = await ada.create_invite(local, "editor")
        await bea.join_invite(invited["invite"])
        remote = ada.store.thread_by_local(local)["remote_thread_id"]
        bea_local = bea.store.thread_by_remote(remote)["local_thread_id"]
        await ada.pull(local)
        await bea.pull(bea_local)
        await ada.post_text(local, "epoch1 message")
        await ada.remove_member(local, bea.identity.member_id)
        await ada.post_text(local, "epoch2 message")
        cara_invite = await ada.create_invite(local, "editor")
        await cara.join_invite(cara_invite["invite"])
        cara_local = cara.store.list_threads()[0]["local_thread_id"]
        await ada.pull(local)
        got = await cara.pull(cara_local)
        assert [row["text"] for row in got] == ["epoch2 message"]
        assert int(cara.store.thread_by_local(cara_local)["last_seq"]) > 0
        await ada.post_text(local, "epoch2 later")
        later = await cara.pull(cara_local)
        assert [row["text"] for row in later] == ["epoch2 later"]
        # An event sealed under an epoch this member does not hold yet
        # must not move the cursor. The next pull still asks for it.
        cursor = int(cara.store.thread_by_local(cara_local)["last_seq"])
        runner.app["store"].append_event(
            thread_id=remote,
            actor_id=ada.identity.member_id,
            client_id="f" * 16,
            sender_id=ada.identity.member_id,
            sender_kind="person",
            editor_id=ada.identity.member_id,
            key_epoch=3,
            nonce=b"\x00" * 12,
            ciphertext=b"\x01" * 16,
            signature=b"\x02" * 64,
            agent_cert="",
        )
        assert await cara.pull(cara_local) == []
        assert int(cara.store.thread_by_local(cara_local)["last_seq"]) == cursor
    finally:
        await ada.aclose()
        await bea.aclose()
        await cara.aclose()
        await runner.cleanup()


async def test_removal_drops_one_thread_and_leaves_the_other_live(home):
    import asyncio

    url, runner = await _serve(home)
    ada, bea = _pair(home)
    try:
        alpha = conversations.new_thread(ada.workspace, "alpha")
        beta = conversations.new_thread(ada.workspace, "beta")
        await ada.share_thread(alpha, server_url=url)
        await ada.share_thread(beta, server_url=url)
        inv_a = await ada.create_invite(alpha, "editor")
        inv_b = await ada.create_invite(beta, "editor")
        await bea.join_invite(inv_a["invite"])
        await bea.join_invite(inv_b["invite"])
        remote_a = ada.store.thread_by_local(alpha)["remote_thread_id"]
        remote_b = ada.store.thread_by_local(beta)["remote_thread_id"]
        bea_a = bea.store.thread_by_remote(remote_a)["local_thread_id"]
        bea_b = bea.store.thread_by_remote(remote_b)["local_thread_id"]
        await ada.pull(alpha)
        await ada.pull(beta)
        await bea.pull(bea_a)
        await bea.pull(bea_b)
        seen: list[dict] = []

        async def on_beta(message):
            if message["local_thread_id"] == bea_b:
                seen.append(message)

        await bea.open_live(bea_a)
        await bea.open_live(bea_b, on_beta)
        await ada.remove_member(alpha, bea.identity.member_id)
        for _ in range(40):
            if bea.store.thread_by_local(bea_a)["role"] == "revoked":
                break
            await asyncio.sleep(0.05)
        assert bea.store.thread_by_local(bea_a)["role"] == "revoked"
        assert bea._transport is not None
        assert bea._transport._ws is not None and not bea._transport._ws.closed
        assert remote_a in bea._transport._revoked
        assert remote_b not in bea._transport._revoked
        with pytest.raises(SyncDenied):
            await bea._transport.fetch_since(remote_a, 0)
        await ada.post_text(beta, "beta still live")
        for _ in range(40):
            if seen:
                break
            await asyncio.sleep(0.05)
        assert [row["text"] for row in seen] == ["beta still live"]
        assert not bea._transport._ws.closed
    finally:
        await ada.aclose()
        await bea.aclose()
        await runner.cleanup()


async def test_oidc_jwks_is_fetched_once_off_the_event_loop(home):
    import asyncio
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    jwk = jwk_from_public_pem(pem, "k1")
    document = json.dumps({"keys": [jwk]}).encode("utf-8")
    hits = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            hits["n"] += 1
            time.sleep(0.4)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(document)))
            self.end_headers()
            self.wfile.write(document)

        def log_message(self, fmt, *args):  # noqa: A003
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    url, runner = await _serve(
        home / "oidc-cache",
        oidc_issuer="https://idp.example",
        oidc_audience="switchbay-sync",
        oidc_jwks_url=f"http://127.0.0.1:{port}/jwks",
    )
    ident = Identity.generate("Ada")
    token = sign_rs256(
        {
            "iss": "https://idp.example",
            "aud": "switchbay-sync",
            "sub": "ada",
            "exp": int(time.time()) + 600,
        },
        key,
        kid="k1",
    )
    authed = E2EESyncTransport(
        server_url=url, identity=ident, authorization=f"Bearer {token}",
    )
    from switchbay.sync.crypto import generate_thread_key, wrap_thread_key

    def wrapped(thread_id: str) -> str:
        raw = generate_thread_key()
        return b64encode(wrap_thread_key(
            raw, ident.kx_private, ident.kx_pub,
            thread_id=thread_id, epoch=1, recipient_id=ident.member_id,
        ))

    try:
        progressed = asyncio.Event()

        async def mark() -> None:
            await asyncio.sleep(0.05)
            progressed.set()

        asyncio.create_task(mark())
        created = await authed.create_thread(
            "abc12345abc12345",
            epoch=1,
            wraps={ident.member_id: wrapped("abc12345abc12345")},
            sign_pub=b64encode(ident.sign_pub),
            kx_pub=b64encode(ident.kx_pub),
            display_name="Ada",
        )
        assert created["role"] == "owner"
        assert progressed.is_set()
        assert hits["n"] == 1
        await authed.create_thread(
            "def67890def67890",
            epoch=1,
            wraps={ident.member_id: wrapped("def67890def67890")},
            sign_pub=b64encode(ident.sign_pub),
            kx_pub=b64encode(ident.kx_pub),
            display_name="Ada",
        )
        assert hits["n"] == 1
    finally:
        await authed.close()
        await runner.cleanup()
        server.shutdown()
        server.server_close()


async def test_daemon_shutdown_closes_the_sync_client(home):
    from switchbay import daemon

    workspace = home / "shutdown-ws"
    workspace.mkdir()
    app = daemon.build_app(workspace)
    names = [getattr(cb, "__name__", "") for cb in app.on_cleanup]
    assert "stop_sync_pump" in names
    runner = web.AppRunner(app)
    await runner.setup()
    task = app["thread_sync_task"]
    client = ThreadSync(workspace, identity=Identity.generate("Ada"))
    transport = await client.transport_for("http://127.0.0.1:9")
    session = transport._session
    app["thread_sync_slot"]["client"] = client
    try:
        assert task is not None and not task.done()
        assert session is not None and not session.closed
    finally:
        await runner.cleanup()
    assert task.done()
    assert session.closed
    for key in (
        "conv_writer_task",
        "_schedule_task",
        "_power_task",
        "_seed_graph_task",
        "workspace_hydrate_task",
    ):
        background = app.get(key)
        assert background is None or background.done()
