"""Regression coverage for the shared-thread review fixes."""

from __future__ import annotations

import json

import pytest
from aiohttp import web

from switchbay import admin_policy, conversations, daemon, thread_modes
from switchbay.sync.client import ThreadSync
from switchbay.sync.crypto import Identity
from switchbay.sync.errors import SyncError
from switchbay.sync.runtime import confirm_shared_agent, intercept_chat, on_applied_messages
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


async def _serve(tmp_path):
    data = tmp_path / "server"
    data.mkdir(parents=True, exist_ok=True)
    config = ServerConfig(
        database_url=f"sqlite:///{data / 'sync.db'}",
        blob_dir=str(data / "blobs"),
        max_bytes=1024,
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


def _pair_local_identity(home):
    """Use the on-disk identity so intercept_chat signs as the same member."""
    ada_ws = home / "ada-local"
    bea_ws = home / "bea-local"
    ada_ws.mkdir()
    bea_ws.mkdir()
    return ThreadSync(ada_ws), ThreadSync(bea_ws)


def _app(workspace, client):
    app = daemon.build_app(workspace)
    app.on_startup.clear()
    app["thread_sync_slot"] = {"client": client}
    return app


async def test_private_local_thread_does_not_publish_its_title(home):
    url, runner = await _serve(home)
    ada, bea = _pair(home)
    try:
        local = conversations.new_thread(ada.workspace, "room")
        await ada.share_thread(local, server_url=url)
        invite = await ada.create_invite(local, "editor")
        joined = await bea.join_invite(invite["invite"])
        bea_local = joined["thread"]["local_thread_id"]
        await ada.pull(local)
        await bea.pull(bea_local)
        planning = ada.open_side_thread(local, "Secret Planning")
        remote = ada.store.thread_by_local(local)["remote_thread_id"]
        await ada.set_side_visibility(planning["side_thread_id"], "private")
        assert ada.store.outbox(remote) == []
        await ada.set_side_visibility(planning["side_thread_id"], "visible")
        await bea.pull(bea_local)
        peers = bea.store.peer_locals(bea_local)
        assert any(row["title"] == "Secret Planning" for row in peers)
        await ada.set_side_visibility(planning["side_thread_id"], "private")
        incoming = await bea.pull(bea_local)
        assert incoming
        assert incoming[-1]["payload_kind"] == "local_thread_meta"
        assert incoming[-1]["text"] == ""
        assert bea.store.peer_locals(bea_local) == []
    finally:
        await ada.aclose()
        await bea.aclose()
        await runner.cleanup()


async def test_designated_host_ignores_meta_agent_and_unconfirmed_mentions(home):
    url, runner = await _serve(home)
    ada, bea = _pair_local_identity(home)
    ran: list[str] = []

    async def _fake_run(*_args, **_kwargs):
        ran.append("ran")

    try:
        local = conversations.new_thread(ada.workspace, "room")
        await ada.share_thread(local, server_url=url)
        invite = await ada.create_invite(local, "editor")
        joined = await bea.join_invite(invite["invite"])
        bea_local = joined["thread"]["local_thread_id"]
        await ada.publish_profile(local, {
            "name": "Reviewer",
            "instructions": "Check",
            "designated_host_member_id": bea.identity.member_id,
        })
        await bea.pull(bea_local)
        app = _app(bea.workspace, bea)
        import switchbay.sync.runtime as runtime
        original = runtime.run_shared_agent
        runtime.run_shared_agent = _fake_run  # type: ignore[assignment]
        try:
            await on_applied_messages(app, [{
                "local_thread_id": bea_local,
                "text": "@Reviewer",
                "payload_kind": "local_thread_meta",
                "sender_kind": "person",
                "sender_id": ada.identity.member_id,
            }])
            await on_applied_messages(app, [{
                "local_thread_id": bea_local,
                "text": "@Reviewer looping",
                "payload_kind": "assistant",
                "sender_kind": "agent",
                "sender_id": "agent-1",
            }])
            assert ran == []
        finally:
            runtime.run_shared_agent = original

        ada_app = _app(ada.workspace, ada)
        held = await intercept_chat(ada_app, None, "@Reviewer please check", thread_id=local)
        assert held is True
        remote = ada.store.thread_by_local(local)["remote_thread_id"]
        assert ada.store.outbox(remote) == []
        incoming = await bea.pull(bea_local)
        assert incoming == []
    finally:
        await ada.aclose()
        await bea.aclose()
        await runner.cleanup()


async def test_viewer_cannot_invoke_a_shared_agent(home):
    url, runner = await _serve(home)
    ada, bea = _pair(home)
    try:
        local = conversations.new_thread(ada.workspace, "room")
        await ada.share_thread(local, server_url=url)
        profile = await ada.publish_profile(local, {"name": "Reviewer", "instructions": "Check"})
        invite = await ada.create_invite(local, "viewer")
        joined = await bea.join_invite(invite["invite"])
        bea_local = joined["thread"]["local_thread_id"]
        await bea.pull(bea_local)
        app = _app(bea.workspace, bea)
        with pytest.raises(SyncError) as caught:
            await confirm_shared_agent(app, bea_local, "@Reviewer check", profile["id"])
        assert caught.value.status == 403
        assert caught.value.code == "forbidden"
    finally:
        await ada.aclose()
        await bea.aclose()
        await runner.cleanup()


async def test_posted_drafts_and_merged_lines_appear_on_the_sender_rail(home):
    url, runner = await _serve(home)
    ada, _bea = _pair_local_identity(home)
    try:
        alpha = conversations.new_thread(ada.workspace, "Alpha")
        beta = conversations.new_thread(ada.workspace, "Beta")
        await ada.share_thread(alpha, server_url=url)
        await ada.share_thread(beta, server_url=url)
        side = ada.open_side_thread(alpha, "Notes")
        draft = ada.draft_for_group(side["side_thread_id"], "Draft for the group.")
        await ada.post_draft(draft["id"])
        alpha_events = conversations.list_events(ada.workspace, alpha, limit=20)
        assert any(row.get("summary") == "Draft for the group." for row in alpha_events)

        ada.set_side_auto_post(side["side_thread_id"], True)
        posted = await ada.maybe_auto_post(side["side_thread_id"], "Auto update")
        assert posted and posted.get("ok") is True
        alpha_events = conversations.list_events(ada.workspace, alpha, limit=20)
        assert any(row.get("summary") == "Auto update" for row in alpha_events)

        conversations.append_event(ada.workspace, alpha, "user", "copy me")
        await ada.merge_groups(alpha, beta, "full_history")
        beta_events = conversations.list_events(ada.workspace, beta, limit=40)
        assert any("copy me" in str(row.get("summary") or "") for row in beta_events)

        app = _app(ada.workspace, ada)
        await ada.merge_groups(alpha, beta, "future_only")
        handled = await intercept_chat(app, None, "later line", thread_id=alpha)
        assert handled is True
        beta_events = conversations.list_events(ada.workspace, beta, limit=40)
        assert any(row.get("summary") == "later line" for row in beta_events)
    finally:
        await ada.aclose()
        await runner.cleanup()


async def test_heartbeat_does_not_clobber_agent_running(home):
    url, runner = await _serve(home)
    ada, bea = _pair(home)
    try:
        local = conversations.new_thread(ada.workspace, "room")
        await ada.share_thread(local, server_url=url)
        invite = await ada.create_invite(local, "editor")
        joined = await bea.join_invite(invite["invite"])
        bea_local = joined["thread"]["local_thread_id"]
        ada.mark_agent_running(local, "Reviewer")
        await ada.heartbeat(local, state="online")
        live = await bea.presence_view(bea_local)
        assert any(
            row["member_id"] == ada.identity.member_id
            and row["state"] == "agent_running"
            and row.get("agent_name") == "Reviewer"
            for row in live
        )
        ada.clear_agent_running(local)
        await ada.heartbeat(local, state="online")
        live = await bea.presence_view(bea_local)
        assert any(
            row["member_id"] == ada.identity.member_id and row["state"] == "online"
            for row in live
        )
    finally:
        await ada.aclose()
        await bea.aclose()
        await runner.cleanup()


async def test_add_colleague_looks_up_the_member_id(home):
    url, runner = await _serve(home)
    ada, bea = _pair(home)
    extras: list[ThreadSync] = []
    try:
        ada.configure(server_url=url)
        bea.configure(server_url=url)
        local = conversations.new_thread(ada.workspace, "room")
        await ada.share_thread(local, server_url=url)
        await ada.register_directory()
        await bea.register_directory()
        for i in range(51):
            ws = home / f"member-{i:02d}"
            ws.mkdir()
            client = ThreadSync(ws, identity=Identity.generate(f"Member {i:02d}"))
            client.configure(server_url=url)
            await client.register_directory()
            extras.append(client)
        listed = await ada.directory("")
        assert len(listed) == 50
        target = extras[-1]
        assert all(row["member_id"] != target.identity.member_id for row in listed)
        view = await ada.add_colleague(local, target.identity.member_id, "editor")
        assert any(member["member_id"] == target.identity.member_id for member in view["members"])
    finally:
        for client in extras:
            await client.aclose()
        await ada.aclose()
        await bea.aclose()
        await runner.cleanup()


def test_thread_modes_fail_closed_when_share_lookup_raises(tmp_path, monkeypatch):
    tid = conversations.new_thread(tmp_path, "room")

    def boom(self, local_thread_id):
        raise RuntimeError("store unavailable")

    monkeypatch.setattr(
        "switchbay.sync.localstore.LocalStore.thread_by_local", boom,
    )
    stored = thread_modes.put(
        tmp_path, tid, {"web": True, "browser": True, "computer": True},
        update_last=True,
    )
    assert stored == {"web": False, "browser": False, "computer": False}
    assert thread_modes.get(tmp_path, tid) == {
        "web": False, "browser": False, "computer": False,
    }
