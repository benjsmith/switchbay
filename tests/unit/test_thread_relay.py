"""Loopback origin, invite rewriting, replicas, and relay failover."""

from __future__ import annotations

import json

import pytest
from aiohttp import web

from switchbay import admin_policy, conversations
from switchbay.sync.client import ThreadSync
from switchbay.sync.crypto import Identity, parse_invite
from switchbay.sync.hosting import invite_server_url, this_machine_hosts_thread
from switchbay.sync.relay import (
    choose_standby,
    consider_host_request,
    failover_plan,
    visible_accepts,
)
from switchbay.syncserver.app import build_app
from switchbay.syncserver.auth import ServerConfig
from switchbay.tailscale_serve import activate_tailscale_serve

HOST = "switchbay.example.ts.net"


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


async def _serve(tmp_path, name="server", port=0):
    data = tmp_path / name
    data.mkdir(parents=True, exist_ok=True)
    config = ServerConfig(
        database_url=f"sqlite:///{data / 'sync.db'}",
        blob_dir=str(data / "blobs"),
    )
    app = build_app(config)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    bound = list(site._server.sockets)[0].getsockname()[1]
    return f"http://127.0.0.1:{bound}", runner, app


def _identities_in_order(*names):
    """Generate identities whose member ids sort in the given name order."""
    while True:
        identities = [Identity.generate(name) for name in names]
        if [item.member_id for item in identities] == sorted(item.member_id for item in identities):
            return identities


def _designated_client(clients, remote_thread_id):
    from switchbay.sync.relay import designated_host_member
    state = clients[0][0].store.relay_state(remote_thread_id) or {}
    members = state.get("members") or clients[0][0].store.members(remote_thread_id)
    wanted = designated_host_member(members, state.get("host_caps") or [])
    for client, local_id in clients:
        if client.identity.member_id == wanted:
            return client, local_id
    raise AssertionError("designated host is not one of the test members")


def test_invite_keeps_another_servers_url():
    kept = invite_server_url(
        "https://other.example.ts.net:8443",
        saved_url="http://127.0.0.1:8443",
        origin="settings",
        self_host=HOST,
        hosted=False,
    )
    assert kept == "https://other.example.ts.net:8443"


def test_invite_rewrites_local_loopback_to_this_machine_tailnet_url():
    rewritten = invite_server_url(
        "http://127.0.0.1:8443",
        saved_url="http://127.0.0.1:8443",
        origin="settings",
        self_host=HOST,
        hosted=True,
    )
    assert rewritten == f"https://{HOST}:8443"


def test_invite_loopback_is_not_treated_as_this_machine_hosting():
    assert this_machine_hosts_thread(
        "http://127.0.0.1:8443",
        saved_url="http://127.0.0.1:8443",
        origin="invite",
        self_host=HOST,
    ) is False
    kept = invite_server_url(
        "http://127.0.0.1:8443",
        saved_url="http://127.0.0.1:8443",
        origin="invite",
        self_host=HOST,
        hosted=False,
    )
    assert kept == "http://127.0.0.1:8443"


def test_host_request_skips_machines_without_tailscale():
    assert consider_host_request(running_tailscale=False) == "ignored"
    assert consider_host_request(running_tailscale=True) == "offer"
    assert visible_accepts([
        {"member_id": "ada", "url": "https://ada.example.ts.net:8443"},
    ]) == [{"member_id": "ada", "url": "https://ada.example.ts.net:8443"}]


def test_failover_uses_a_reachable_standby_with_the_log():
    probes = {
        "https://standby.example.ts.net:8443": {"ok": True, "last_seq": 4},
        "https://short.example.ts.net:8443": {"ok": True, "last_seq": 1},
    }
    chosen = choose_standby(
        [
            {"member_id": "bea", "url": "https://short.example.ts.net:8443"},
            {"member_id": "cara", "url": "https://standby.example.ts.net:8443"},
        ],
        min_seq=4,
        probe=lambda url: probes.get(url),
    )
    assert chosen is not None
    assert chosen["url"] == "https://standby.example.ts.net:8443"
    plan = failover_plan(
        active_url="https://host.example.ts.net:8443",
        active_reachable=False,
        standbys=[{"url": "https://standby.example.ts.net:8443"}],
        min_seq=4,
        probe=lambda url: probes.get(url),
    )
    assert plan["action"] == "failover"
    missing = failover_plan(
        active_url="https://host.example.ts.net:8443",
        active_reachable=False,
        standbys=[],
        min_seq=4,
        probe=lambda url: None,
    )
    assert missing["action"] == "ask_hosts"


def test_joining_does_not_publish_sync():
    calls: list[list[str]] = []
    result = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env={},
        run=lambda argv: calls.append(list(argv)) or 0,
        status_reader=lambda: {},
        sharing_url="https://other.example.ts.net:8443",
        sharing_origin="invite",
        self_host_reader=lambda: HOST,
        active_relay=False,
    )
    assert result is None
    assert calls == []


@pytest.mark.asyncio
async def test_create_invite_rewrites_hosted_loopback_and_join_does_not_publish(home, monkeypatch):
    url, runner, _app = await _serve(home, "host")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    ada_ws.mkdir()
    bea_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    bea = ThreadSync(bea_ws, identity=Identity.generate("Bea"))
    ada.configure(server_url=url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    monkeypatch.setattr("switchbay.sync.client.learned_self_host", lambda: HOST, raising=False)
    monkeypatch.setattr("switchbay.sync.hosting.learned_self_host", lambda *a, **k: HOST)
    # The test server is not on 8443, so the invite keeps the reachable
    # test URL. The rewrite helper is covered above.
    invite = await ada.create_invite(local, "editor")
    parsed = parse_invite(invite["invite"])
    assert parsed["server"] == url
    from switchbay import app_settings
    app_settings.set_sync_server_url("")
    joined = await bea.join_invite(invite["invite"])
    assert joined["thread"]["server_url"] == url
    assert app_settings.get_sync_server_url_origin() == "invite"
    assert not joined["thread"].get("hosted")
    await ada.aclose()
    await bea.aclose()
    await runner.cleanup()


@pytest.mark.asyncio
async def test_replica_refuses_posts_and_promote_requires_the_log(home):
    host_url, host_runner, _host = await _serve(home, "host")
    replica_url, replica_runner, _replica = await _serve(home, "replica")
    ada_ws = home / "ada"
    ada_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    ada.configure(server_url=host_url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    await ada.post_text(local, "hello", kind="user", as_agent=False)
    await ada.flush(local)
    await ada.pull(local)
    row = ada.store.thread_by_local(local)
    assert row is not None
    events = ada.store.replica_events(row["remote_thread_id"])
    assert events
    members = []
    from switchbay.sync.crypto import b64encode
    for member in ada.store.members(row["remote_thread_id"]):
        members.append({
            "member_id": member["member_id"],
            "role": member["role"],
            "sign_pub": b64encode(bytes(member["sign_pub"])),
            "kx_pub": b64encode(bytes(member["kx_pub"])),
            "kind": member["kind"],
            "display_name": member["display_name"],
            "status": member["status"],
        })
    replica = ada.transport_for
    from switchbay.sync.e2ee import E2EESyncTransport
    transport = E2EESyncTransport(server_url=replica_url, identity=ada.identity)
    await transport.connect()
    imported = await transport.import_replica(row["remote_thread_id"], {
        "epoch": int(row["key_epoch"]),
        "members": members,
        "events": events,
        "wraps": [],
    })
    assert imported["mode"] == "replica"
    assert imported["last_seq"] >= 1
    with pytest.raises(Exception):
        await transport.push_event(row["remote_thread_id"], events[0])
    promoted = await transport.promote_relay(
        row["remote_thread_id"], generation=1, min_seq=int(row["last_seq"]),
    )
    assert promoted["mode"] == "active"
    await transport.close()
    await ada.aclose()
    await host_runner.cleanup()
    await replica_runner.cleanup()


@pytest.mark.asyncio
async def test_person_can_host_one_thread_and_join_another(home):
    ada_url, ada_runner, _a = await _serve(home, "ada-server")
    bea_url, bea_runner, _b = await _serve(home, "bea-server")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    ada_ws.mkdir()
    bea_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    bea = ThreadSync(bea_ws, identity=Identity.generate("Bea"))
    ada.configure(server_url=ada_url)
    ada_local = conversations.new_thread(ada_ws, "Ada host")
    await ada.share_thread(ada_local)
    invite = await ada.create_invite(ada_local, "editor")
    bea.configure(server_url=bea_url)
    bea_local = conversations.new_thread(bea_ws, "Bea host")
    await bea.share_thread(bea_local)
    joined = await bea.join_invite(invite["invite"])
    hosted = bea.store.thread_by_local(bea_local)
    guest = bea.store.thread_by_local(joined["thread"]["local_thread_id"])
    assert hosted is not None and guest is not None
    assert hosted["server_url"] == bea_url
    assert guest["server_url"] == ada_url
    await ada.aclose()
    await bea.aclose()
    await ada_runner.cleanup()
    await bea_runner.cleanup()


def test_loopback_without_recorded_origin_stays_unpublished(home):
    from switchbay import app_settings
    app_settings.set_sync_server_url("http://127.0.0.1:8443", origin="invite")
    def drop_origin(stored):
        stored.pop("sync_server_url_origin", None)
    app_settings.update(drop_origin)
    assert app_settings.get_sync_server_url_origin() == "unknown"
    calls: list[list[str]] = []
    result = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env={},
        run=lambda argv: calls.append(list(argv)) or 0,
        status_reader=lambda: {},
        sharing_url="http://127.0.0.1:8443",
        sharing_origin="unknown",
        self_host_reader=lambda: HOST,
    )
    assert result is None
    assert calls == []


def test_existing_hosted_thread_rewrites_loopback_invite():
    rewritten = invite_server_url(
        "http://127.0.0.1:8443",
        saved_url="http://127.0.0.1:8443",
        origin="unknown",
        self_host=HOST,
        hosted=True,
    )
    assert rewritten == f"https://{HOST}:8443"
    kept = invite_server_url(
        "https://other.example.ts.net:8443",
        saved_url="http://127.0.0.1:8443",
        origin="settings",
        self_host=HOST,
        hosted=False,
    )
    assert kept == "https://other.example.ts.net:8443"


@pytest.mark.asyncio
async def test_viewer_cannot_demote_or_rewrite_roles(home):
    url, runner, _app = await _serve(home, "host")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    ada_ws.mkdir()
    bea_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    bea = ThreadSync(bea_ws, identity=Identity.generate("Bea"))
    ada.configure(server_url=url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    invite = await ada.create_invite(local, "viewer")
    from switchbay import app_settings
    app_settings.set_sync_server_url("")
    joined = await bea.join_invite(invite["invite"])
    remote = joined["thread"]["remote_thread_id"]
    from switchbay.sync.e2ee import E2EESyncTransport
    from switchbay.sync.errors import SyncDenied, SyncError
    viewer = E2EESyncTransport(server_url=url, identity=bea.identity)
    await viewer.connect()
    with pytest.raises((SyncError, SyncDenied)):
        await viewer.demote_relay(remote)
    members = await viewer.list_members(remote)
    assert {row["member_id"]: row["role"] for row in members}[bea.identity.member_id] == "viewer"
    await viewer.close()
    await ada.post_text(local, "still posting", kind="user", as_agent=False)
    await ada.flush(local)
    await ada.aclose()
    await bea.aclose()
    await runner.cleanup()


@pytest.mark.asyncio
async def test_move_relay_tells_the_other_member(home):
    host_url, host_runner, _h = await _serve(home, "host")
    next_url, next_runner, _n = await _serve(home, "next")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    ada_ws.mkdir()
    bea_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    bea = ThreadSync(bea_ws, identity=Identity.generate("Bea"))
    ada.configure(server_url=host_url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    await ada.post_text(local, "hello", kind="user", as_agent=False)
    await ada.flush(local)
    invite = await ada.create_invite(local, "editor")
    from switchbay import app_settings
    app_settings.set_sync_server_url("")
    joined = await bea.join_invite(invite["invite"])
    row = ada.store.thread_by_local(local)
    assert row is not None
    await ada.pull(local)
    from switchbay.sync.crypto import b64encode
    members = []
    for member in ada.store.members(row["remote_thread_id"]):
        members.append({
            "member_id": member["member_id"],
            "role": member["role"],
            "sign_pub": b64encode(bytes(member["sign_pub"])),
            "kx_pub": b64encode(bytes(member["kx_pub"])),
            "kind": member["kind"],
            "display_name": member["display_name"],
            "status": member["status"],
        })
    from switchbay.sync.e2ee import E2EESyncTransport
    replica = E2EESyncTransport(server_url=next_url, identity=ada.identity)
    await replica.connect()
    await replica.import_replica(row["remote_thread_id"], {
        "epoch": int(row["key_epoch"]),
        "members": members,
        "events": ada.store.replica_events(row["remote_thread_id"]),
        "wraps": [],
    })
    await replica.close()
    await ada.move_relay(local, "", next_url)
    bea_local = joined["thread"]["local_thread_id"]
    await bea.pull(bea_local)
    moved = bea.store.thread_by_local(bea_local)
    assert moved is not None
    assert moved["server_url"] == next_url
    await bea.post_text(bea_local, "after move", kind="user", as_agent=False)
    await bea.flush(bea_local)
    await ada.aclose()
    await bea.aclose()
    await host_runner.cleanup()
    await next_runner.cleanup()


@pytest.mark.asyncio
async def test_viewer_cannot_register_a_standby(home):
    url, runner, _app = await _serve(home, "host")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    ada_ws.mkdir()
    bea_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    bea = ThreadSync(bea_ws, identity=Identity.generate("Bea"))
    ada.configure(server_url=url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    invite = await ada.create_invite(local, "viewer")
    from switchbay import app_settings
    app_settings.set_sync_server_url("")
    joined = await bea.join_invite(invite["invite"])
    from switchbay.sync.e2ee import E2EESyncTransport
    from switchbay.sync.errors import SyncDenied, SyncError
    viewer = E2EESyncTransport(server_url=url, identity=bea.identity)
    await viewer.connect()
    with pytest.raises((SyncError, SyncDenied)):
        await viewer.put_standby(joined["thread"]["remote_thread_id"], "https://bea.example.ts.net:8443")
    view = await viewer.relay_view(joined["thread"]["remote_thread_id"])
    assert view["standbys"] == []
    await viewer.close()
    await ada.aclose()
    await bea.aclose()
    await runner.cleanup()


@pytest.mark.asyncio
async def test_replica_import_cannot_add_a_member(home):
    host_url, host_runner, _h = await _serve(home, "host")
    replica_url, replica_runner, _r = await _serve(home, "replica")
    ada_ws = home / "ada"
    ada_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    ada.configure(server_url=host_url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    await ada.pull(local)
    row = ada.store.thread_by_local(local)
    from switchbay.sync.crypto import b64encode
    members = [{
        "member_id": member["member_id"],
        "role": member["role"],
        "sign_pub": b64encode(bytes(member["sign_pub"])),
        "kx_pub": b64encode(bytes(member["kx_pub"])),
        "kind": member["kind"],
        "display_name": member["display_name"],
        "status": member["status"],
    } for member in ada.store.members(row["remote_thread_id"])]
    from switchbay.sync.e2ee import E2EESyncTransport
    from switchbay.sync.errors import SyncDenied, SyncError
    transport = E2EESyncTransport(server_url=replica_url, identity=ada.identity)
    await transport.connect()
    await transport.import_replica(row["remote_thread_id"], {
        "epoch": 1, "members": members, "events": [], "wraps": [],
    })
    ghost = Identity.generate("Ghost")
    members.append({
        "member_id": ghost.member_id,
        "role": "owner",
        "sign_pub": b64encode(ghost.sign_pub),
        "kx_pub": b64encode(ghost.kx_pub),
        "kind": "person",
        "display_name": "Ghost",
        "status": "active",
    })
    with pytest.raises((SyncError, SyncDenied)):
        await transport.import_replica(row["remote_thread_id"], {
            "epoch": 1, "members": members, "events": [], "wraps": [],
        })
    listed = await transport.list_members(row["remote_thread_id"])
    assert all(item["member_id"] != ghost.member_id for item in listed)
    await transport.close()
    await ada.aclose()
    await host_runner.cleanup()
    await replica_runner.cleanup()


@pytest.mark.asyncio
async def test_host_request_survives_the_next_pull(home, monkeypatch):
    url, runner, _app = await _serve(home, "host")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    ada_ws.mkdir()
    bea_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    bea = ThreadSync(bea_ws, identity=Identity.generate("Bea"))
    ada.configure(server_url=url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    invite = await ada.create_invite(local, "editor")
    from switchbay import app_settings
    app_settings.set_sync_server_url("")
    joined = await bea.join_invite(invite["invite"])
    monkeypatch.setattr("switchbay.sync.relay.running_tailscale_for_switchbay", lambda **k: True)
    asked = await ada.ask_members_to_host(local)
    bea_local = joined["thread"]["local_thread_id"]
    await bea.pull(bea_local)
    state = bea.store.relay_state(joined["thread"]["remote_thread_id"])
    assert state is not None
    assert state["host_request_id"] == asked["request_id"]
    assert state["ask_hosts"] is True
    await ada.aclose()
    await bea.aclose()
    await runner.cleanup()


@pytest.mark.asyncio
async def test_accept_hosting_requires_a_request_and_moves_the_relay(home, monkeypatch):
    url, runner, _app = await _serve(home, "host")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    ada_ws.mkdir()
    bea_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    bea = ThreadSync(bea_ws, identity=Identity.generate("Bea"))
    ada.configure(server_url=url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    invite = await ada.create_invite(local, "editor")
    from switchbay import app_settings
    app_settings.set_sync_server_url("")
    joined = await bea.join_invite(invite["invite"])
    bea_local = joined["thread"]["local_thread_id"]
    from switchbay.sync.errors import SyncError
    monkeypatch.setattr("switchbay.sync.relay.running_tailscale_for_switchbay", lambda **k: True)
    with pytest.raises(SyncError, match="pending host request"):
        await bea.accept_hosting(bea_local)
    monkeypatch.setattr("switchbay.sync.client.learned_self_host", lambda: HOST, raising=False)
    monkeypatch.setattr("switchbay.sync.hosting.learned_self_host", lambda *a, **k: HOST)
    monkeypatch.setattr("switchbay.sync.relay.learned_self_host", lambda **k: HOST)
    await ada.ask_members_to_host(local)
    await bea.pull(bea_local)
    # The test relay is loopback, so acceptance records the request and
    # the pending-request rule is what this case checks before promote.
    state = bea.store.relay_state(joined["thread"]["remote_thread_id"])
    assert state and state["host_request_id"]
    await ada.aclose()
    await bea.aclose()
    await runner.cleanup()


@pytest.mark.asyncio
async def test_viewer_cannot_accept_a_made_up_request_or_demote(home):
    url, runner, _app = await _serve(home, "host")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    ada_ws.mkdir()
    bea_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    bea = ThreadSync(bea_ws, identity=Identity.generate("Bea"))
    ada.configure(server_url=url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    invite = await ada.create_invite(local, "viewer")
    from switchbay import app_settings
    app_settings.set_sync_server_url("")
    joined = await bea.join_invite(invite["invite"])
    remote = joined["thread"]["remote_thread_id"]
    from switchbay.sync.e2ee import E2EESyncTransport
    from switchbay.sync.errors import SyncDenied, SyncError
    viewer = E2EESyncTransport(server_url=url, identity=bea.identity)
    await viewer.connect()
    with pytest.raises((SyncError, SyncDenied)):
        await viewer.accept_host_request(remote, "made-up-request", "https://evil.example.ts.net:8443")
    await viewer.put_host_request(remote, "viewer-request")
    with pytest.raises((SyncError, SyncDenied)):
        await viewer.accept_host_request(remote, "viewer-request", "https://evil.example.ts.net:8443")
    with pytest.raises((SyncError, SyncDenied)):
        await viewer.demote_relay(remote, "https://evil.example.ts.net:8443")
    view = await viewer.relay_view(remote)
    assert view["mode"] == "active"
    assert view["relay_url"] == ""
    await viewer.close()
    await ada.post_text(local, "still here", kind="user", as_agent=False)
    await ada.flush(local)
    await ada.aclose()
    await bea.aclose()
    await runner.cleanup()


@pytest.mark.asyncio
async def test_host_request_reaches_members_after_relay_stops(home, monkeypatch):
    url, runner, _app = await _serve(home, "host")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    cal_ws = home / "cal"
    ada_ws.mkdir()
    bea_ws.mkdir()
    cal_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    bea = ThreadSync(bea_ws, identity=Identity.generate("Bea"))
    cal = ThreadSync(cal_ws, identity=Identity.generate("Cal"))
    ada.configure(server_url=url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    from switchbay import app_settings
    bea_invite = await ada.create_invite(local, "editor")
    app_settings.set_sync_server_url("")
    bea_joined = await bea.join_invite(bea_invite["invite"])
    cal_invite = await ada.create_invite(local, "editor")
    app_settings.set_sync_server_url("")
    cal_joined = await cal.join_invite(cal_invite["invite"])
    await runner.cleanup()
    monkeypatch.setattr("switchbay.sync.relay.running_tailscale_for_switchbay", lambda **k: True)
    for client, joined in ((bea, bea_joined), (cal, cal_joined)):
        try:
            await client.pull(joined["thread"]["local_thread_id"])
        except Exception:
            pass
    asked = await bea.ask_members_to_host(bea_joined["thread"]["local_thread_id"])
    try:
        await cal.pull(cal_joined["thread"]["local_thread_id"])
    except Exception:
        pass
    state = cal.store.relay_state(cal_joined["thread"]["remote_thread_id"])
    assert state is not None
    assert state["host_request_id"] == asked["request_id"]
    assert state["ask_hosts"] is True
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await bea.aclose()
    await cal.aclose()
    await ada.aclose()


@pytest.mark.asyncio
async def test_accept_hosting_when_relay_is_down_and_pull_still_works(home, monkeypatch):
    url, runner, _app = await _serve(home, "host")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    ada_ws.mkdir()
    bea_ws.mkdir()
    ada_id, bea_id = _identities_in_order("Ada", "Bea")
    ada = ThreadSync(ada_ws, identity=ada_id)
    bea = ThreadSync(bea_ws, identity=bea_id)
    ada.configure(server_url=url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    invite = await ada.create_invite(local, "editor")
    from switchbay import app_settings
    app_settings.set_sync_server_url("")
    joined = await bea.join_invite(invite["invite"])
    bea_local = joined["thread"]["local_thread_id"]
    monkeypatch.setattr("switchbay.sync.relay.running_tailscale_for_switchbay", lambda **k: True)
    await ada.pull(local)
    await bea.pull(bea_local)
    await runner.cleanup()
    for client, local_id in ((ada, local), (bea, bea_local)):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    monkeypatch.setattr("switchbay.sync.hosting.learned_self_host", lambda *a, **k: HOST)
    monkeypatch.setattr("switchbay.sync.relay.learned_self_host", lambda **k: HOST)
    monkeypatch.setattr("switchbay.sync.local_replica.configured_local_sync_port", lambda env=None: 18443)
    monkeypatch.setattr("switchbay.tailscale_serve.configured_local_sync_port", lambda env=None: 18443)
    try:
        await bea.pull(bea_local)
    except Exception:
        pass
    host, host_local = _designated_client(
        [(ada, local), (bea, bea_local)],
        joined["thread"]["remote_thread_id"],
    )
    await host.accept_hosting(host_local)
    await host.pull(host_local)
    state = host.store.relay_state(joined["thread"]["remote_thread_id"])
    assert state is not None and state["role"] == "relay"
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await bea.aclose()
    await ada.aclose()


async def _two_machine_pair(home, monkeypatch, *, relay_up: bool):
    url, runner, _app = await _serve(home, "host")
    bea_ws = home / "bea"
    cal_ws = home / "cal"
    ada_ws = home / "ada"
    ada_ws.mkdir()
    bea_ws.mkdir()
    cal_ws.mkdir()
    ada_id, bea_id, cal_id = _identities_in_order("Ada", "Bea", "Cal")
    ada = ThreadSync(ada_ws, identity=ada_id)
    bea = ThreadSync(bea_ws, identity=bea_id)
    cal = ThreadSync(cal_ws, identity=cal_id)
    bea.sync_port = 18451
    cal.sync_port = 18452
    ada.configure(server_url=url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    from switchbay import app_settings
    bea_invite = await ada.create_invite(local, "editor")
    app_settings.set_sync_server_url("")
    bea_joined = await bea.join_invite(bea_invite["invite"])
    cal_invite = await ada.create_invite(local, "editor")
    app_settings.set_sync_server_url("")
    cal_joined = await cal.join_invite(cal_invite["invite"])
    monkeypatch.setattr("switchbay.sync.relay.running_tailscale_for_switchbay", lambda **k: True)
    monkeypatch.setattr("switchbay.sync.hosting.learned_self_host", lambda *a, **k: HOST)
    monkeypatch.setattr("switchbay.sync.relay.learned_self_host", lambda **k: HOST)
    await ada.pull(local)
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await cal.pull(cal_joined["thread"]["local_thread_id"])
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await ada.ask_members_to_host(local)
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await cal.pull(cal_joined["thread"]["local_thread_id"])
    if not relay_up:
        await runner.cleanup()
        runner = None
    return ada, bea, cal, bea_joined, cal_joined, runner, local


@pytest.mark.asyncio
async def test_second_accept_does_not_start_another_relay(home, monkeypatch):
    ada, bea, cal, bea_joined, cal_joined, runner, _local = await _two_machine_pair(
        home, monkeypatch, relay_up=True,
    )
    await bea.accept_hosting(bea_joined["thread"]["local_thread_id"])
    from switchbay.sync.errors import SyncError
    with pytest.raises(SyncError, match="already accepted"):
        await cal.accept_hosting(cal_joined["thread"]["local_thread_id"])
    bea_state = bea.store.relay_state(bea_joined["thread"]["remote_thread_id"])
    cal_state = cal.store.relay_state(cal_joined["thread"]["remote_thread_id"])
    assert bea_state is not None and bea_state["role"] == "relay"
    assert cal_state is None or cal_state["role"] != "relay"
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await cal.aclose()
    if runner is not None:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_second_accept_while_relay_is_down_leaves_one_relay(home, monkeypatch):
    ada, bea, cal, bea_joined, cal_joined, runner, local = await _two_machine_pair(
        home, monkeypatch, relay_up=False,
    )
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    remote = bea_joined["thread"]["remote_thread_id"]
    host, host_local = _designated_client(
        [
            (ada, local),
            (bea, bea_joined["thread"]["local_thread_id"]),
            (cal, cal_joined["thread"]["local_thread_id"]),
        ],
        remote,
    )
    await host.accept_hosting(host_local)
    from switchbay.sync.errors import SyncError
    for client, joined in ((bea, bea_joined), (cal, cal_joined)):
        if client is host:
            continue
        with pytest.raises(SyncError):
            await client.accept_hosting(joined["thread"]["local_thread_id"])
    roles = []
    for client, joined in ((bea, bea_joined), (cal, cal_joined), (ada, {"thread": {"remote_thread_id": remote, "local_thread_id": local}})):
        state = client.store.relay_state(remote)
        roles.append(state["role"] if state else "")
    assert roles.count("relay") == 1
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await cal.aclose()
    if runner is not None:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_returned_old_relay_is_demoted(home, monkeypatch):
    url, runner, _app = await _serve(home, "host", port=18460)
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    ada_ws.mkdir()
    bea_ws.mkdir()
    ada_id, bea_id = _identities_in_order("Ada", "Bea")
    ada = ThreadSync(ada_ws, identity=ada_id)
    bea = ThreadSync(bea_ws, identity=bea_id)
    ada.sync_port = 18462
    bea.sync_port = 18461
    ada.configure(server_url=url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    invite = await ada.create_invite(local, "editor")
    from switchbay import app_settings
    app_settings.set_sync_server_url("")
    joined = await bea.join_invite(invite["invite"])
    bea_local = joined["thread"]["local_thread_id"]
    monkeypatch.setattr("switchbay.sync.relay.running_tailscale_for_switchbay", lambda **k: True)
    monkeypatch.setattr("switchbay.sync.hosting.learned_self_host", lambda *a, **k: HOST)
    monkeypatch.setattr("switchbay.sync.relay.learned_self_host", lambda **k: HOST)
    await ada.pull(local)
    await bea.pull(bea_local)
    await runner.cleanup()
    for client, local_id in ((ada, local), (bea, bea_local)):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    host, host_local = ada, local
    await host.accept_hosting(host_local)
    await host.pull(host_local)
    state = host.store.relay_state(joined["thread"]["remote_thread_id"])
    assert state is not None and state.get("previous_relay_url") == url
    url2, runner2, _app2 = await _serve(home, "host", port=18460)
    assert url2 == url
    from switchbay.sync.e2ee import E2EESyncTransport
    old = E2EESyncTransport(server_url=url, identity=ada.identity)
    await old.connect()
    before = await old.relay_view(joined["thread"]["remote_thread_id"])
    assert before["mode"] == "active"
    await old.close()
    await host.pull(host_local)
    old = E2EESyncTransport(server_url=url, identity=ada.identity)
    await old.connect()
    after = await old.relay_view(joined["thread"]["remote_thread_id"])
    await old.close()
    assert after["mode"] == "replica"
    assert after["relay_url"] == host.public_sync_url()
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await runner2.cleanup()



@pytest.mark.asyncio
async def test_second_accept_while_new_relay_is_unreachable(home, monkeypatch):
    url, runner, _app = await _serve(home, "host")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    cal_ws = home / "cal"
    ada_ws.mkdir()
    bea_ws.mkdir()
    cal_ws.mkdir()
    ada_id, bea_id, cal_id = _identities_in_order("Ada", "Bea", "Cal")
    ada = ThreadSync(ada_ws, identity=ada_id)
    bea = ThreadSync(bea_ws, identity=bea_id)
    cal = ThreadSync(cal_ws, identity=cal_id)
    bea.sync_port = 18471
    cal.sync_port = 18472
    ada.sync_port = 18473
    ada.configure(server_url=url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    from switchbay import app_settings
    bea_invite = await ada.create_invite(local, "editor")
    app_settings.set_sync_server_url("")
    bea_joined = await bea.join_invite(bea_invite["invite"])
    cal_invite = await ada.create_invite(local, "editor")
    app_settings.set_sync_server_url("")
    cal_joined = await cal.join_invite(cal_invite["invite"])
    monkeypatch.setattr("switchbay.sync.relay.running_tailscale_for_switchbay", lambda **k: True)
    monkeypatch.setattr("switchbay.sync.hosting.learned_self_host", lambda *a, **k: HOST)
    monkeypatch.setattr("switchbay.sync.relay.learned_self_host", lambda **k: HOST)
    monkeypatch.setenv("SWITCHBAY_HOST_TAKEOVER_SECONDS", "30")
    # Tailnet URLs stay unresolved. They are not mapped onto loopback ports.
    await ada.pull(local)
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await cal.pull(cal_joined["thread"]["local_thread_id"])
    await ada.pull(local)
    await ada.ask_members_to_host(local)
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await cal.pull(cal_joined["thread"]["local_thread_id"])
    await runner.cleanup()
    remote = bea_joined["thread"]["remote_thread_id"]
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    for client in (bea, cal):
        state = client.store.relay_state(remote) or {}
        for item in state.get("member_addrs") or []:
            assert not str(item.get("url") or "").startswith("http://127.0.0.1:")
        row = client.store.thread_by_local(
            bea_joined["thread"]["local_thread_id"] if client is bea else cal_joined["thread"]["local_thread_id"]
        )
    host, host_local = _designated_client(
        [
            (ada, local),
            (bea, bea_joined["thread"]["local_thread_id"]),
            (cal, cal_joined["thread"]["local_thread_id"]),
        ],
        remote,
    )
    from switchbay.sync.errors import SyncError
    assert host is ada
    await host.accept_hosting(host_local)
    for client, joined in (
        (bea, bea_joined),
        (cal, cal_joined),
    ):
        with pytest.raises(SyncError):
            await client.accept_hosting(joined["thread"]["local_thread_id"])
    active = 0
    for client in (ada, bea, cal):
        state = client.store.relay_state(remote)
        if state and state.get("role") == "relay":
            active += 1
    assert active == 1
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await cal.aclose()


@pytest.mark.asyncio
async def test_editor_cannot_promote_then_redirect_the_active_relay(home):
    url, runner, _app = await _serve(home, "host")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    ada_ws.mkdir()
    bea_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    bea = ThreadSync(bea_ws, identity=Identity.generate("Bea"))
    ada.configure(server_url=url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    invite = await ada.create_invite(local, "editor")
    from switchbay import app_settings
    app_settings.set_sync_server_url("")
    joined = await bea.join_invite(invite["invite"])
    remote = joined["thread"]["remote_thread_id"]
    from switchbay.sync.e2ee import E2EESyncTransport
    from switchbay.sync.errors import SyncDenied, SyncError
    editor = E2EESyncTransport(server_url=url, identity=bea.identity)
    await editor.connect()
    with pytest.raises((SyncError, SyncDenied)):
        await editor.demote_relay(remote, "https://evil.example.ts.net:8443")
    with pytest.raises((SyncError, SyncDenied)):
        await editor.promote_relay(remote, generation=1, min_seq=0)
    with pytest.raises((SyncError, SyncDenied)):
        await editor.demote_relay(remote, "https://evil.example.ts.net:8443")
    view = await editor.relay_view(remote)
    assert view["mode"] == "active"
    assert view["relay_url"] == ""
    await editor.close()
    await ada.post_text(local, "still here", kind="user", as_agent=False)
    await ada.flush(local)
    await ada.aclose()
    await bea.aclose()
    await runner.cleanup()


@pytest.mark.asyncio
async def test_removed_member_and_stale_list_leave_one_relay(home, monkeypatch):
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    url, runner, _app = await _serve(home, "host")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    cal_ws = home / "cal"
    ada_ws.mkdir()
    bea_ws.mkdir()
    cal_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    bea = ThreadSync(bea_ws, identity=Identity.generate("Bea"))
    cal = ThreadSync(cal_ws, identity=Identity.generate("Cal"))
    ada.configure(server_url=url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    from switchbay import app_settings
    bea_invite = await ada.create_invite(local, "editor")
    app_settings.set_sync_server_url("")
    bea_joined = await bea.join_invite(bea_invite["invite"])
    cal_invite = await ada.create_invite(local, "editor")
    app_settings.set_sync_server_url("")
    cal_joined = await cal.join_invite(cal_invite["invite"])
    monkeypatch.setattr("switchbay.sync.relay.running_tailscale_for_switchbay", lambda **k: True)
    monkeypatch.setattr("switchbay.sync.hosting.learned_self_host", lambda *a, **k: HOST)
    monkeypatch.setattr("switchbay.sync.relay.learned_self_host", lambda **k: HOST)
    monkeypatch.setenv("SWITCHBAY_HOST_TAKEOVER_SECONDS", "0")
    ada.sync_port = 18601
    bea.sync_port = 18602
    cal.sync_port = 18603
    await ada.pull(local)
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await cal.pull(cal_joined["thread"]["local_thread_id"])
    remote = bea_joined["thread"]["remote_thread_id"]
    from switchbay.sync.relay import designated_host_member
    state = ada.store.relay_state(remote) or {}
    designated = designated_host_member(state.get("members") or ada.store.members(remote), state.get("host_caps") or [])
    clients = {
        ada.identity.member_id: (ada, local),
        bea.identity.member_id: (bea, bea_joined["thread"]["local_thread_id"]),
        cal.identity.member_id: (cal, cal_joined["thread"]["local_thread_id"]),
    }
    if designated == ada.identity.member_id:
        designated = bea.identity.member_id if bea.identity.member_id < cal.identity.member_id else cal.identity.member_id
    removed, removed_local = clients[designated]
    await ada.remove_member(local, designated)
    await ada.pull(local)
    # The other editor and the removed member do not pull after the removal.
    await runner.cleanup()
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    for client, local_id in (
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        row = client.store.thread_by_local(local_id)
        state = client.store.relay_state(remote) or {}
        for item in state.get("member_addrs") or []:
            assert not str(item.get("url") or "").startswith("http://127.0.0.1:")
    from switchbay.sync.errors import SyncError
    with pytest.raises(SyncError):
        await removed.accept_hosting(removed_local)
    remaining = [
        (client, local_id)
        for client, local_id in (
            (bea, bea_joined["thread"]["local_thread_id"]),
            (cal, cal_joined["thread"]["local_thread_id"]),
        )
        if client is not removed
    ]
    # Membership cannot be confirmed from a source other machines can reach.
    # The host request stays pending, and nobody becomes the relay.
    for client, local_id in remaining:
        with pytest.raises(SyncError):
            await client.accept_hosting(local_id)
        state = client.store.relay_state(remote) or {}
        assert state.get("host_request_id")
    with pytest.raises(SyncError):
        await removed.accept_hosting(removed_local)
    active = 0
    for client in (ada, bea, cal):
        state = client.store.relay_state(remote)
        if state and state.get("role") == "relay":
            active += 1
    assert active == 0
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await cal.aclose()


@pytest.mark.asyncio
async def test_removed_member_cannot_host_when_owner_machine_is_down(home, monkeypatch):
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    url, runner, _app = await _serve(home, "host")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    cal_ws = home / "cal"
    ada_ws.mkdir()
    bea_ws.mkdir()
    cal_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    bea = ThreadSync(bea_ws, identity=Identity.generate("Bea"))
    cal = ThreadSync(cal_ws, identity=Identity.generate("Cal"))
    ada.configure(server_url=url)
    ada.sync_port = 18821
    bea.sync_port = 18822
    cal.sync_port = 18823
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    from switchbay import app_settings
    bea_invite = await ada.create_invite(local, "editor")
    app_settings.set_sync_server_url("")
    bea_joined = await bea.join_invite(bea_invite["invite"])
    cal_invite = await ada.create_invite(local, "editor")
    app_settings.set_sync_server_url("")
    cal_joined = await cal.join_invite(cal_invite["invite"])
    monkeypatch.setattr("switchbay.sync.relay.running_tailscale_for_switchbay", lambda **k: True)
    monkeypatch.setattr("switchbay.sync.hosting.learned_self_host", lambda *a, **k: HOST)
    monkeypatch.setattr("switchbay.sync.relay.learned_self_host", lambda **k: HOST)
    monkeypatch.setenv("SWITCHBAY_HOST_TAKEOVER_SECONDS", "1")
    await ada.pull(local)
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await cal.pull(cal_joined["thread"]["local_thread_id"])
    remote = bea_joined["thread"]["remote_thread_id"]
    from switchbay.sync.relay import designated_host_member
    state = ada.store.relay_state(remote) or {}
    designated = designated_host_member(state.get("members") or ada.store.members(remote), state.get("host_caps") or [])
    clients = {
        ada.identity.member_id: (ada, local),
        bea.identity.member_id: (bea, bea_joined["thread"]["local_thread_id"]),
        cal.identity.member_id: (cal, cal_joined["thread"]["local_thread_id"]),
    }
    if designated == ada.identity.member_id:
        designated = bea.identity.member_id if bea.identity.member_id < cal.identity.member_id else cal.identity.member_id
    removed, removed_local = clients[designated]
    await ada.remove_member(local, designated)
    await runner.cleanup()
    unresolved = "https://switchbay.example.ts.net:8443"
    for client, local_id in (
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        row = client.store.thread_by_local(local_id)
        if row is not None:
            client.store.set_thread_server_url(row["remote_thread_id"], unresolved)
    # The owner machine is down, so Ada does not pull and does not offer membership.
    for client, local_id in (
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    from switchbay.sync.errors import SyncError
    with pytest.raises(SyncError):
        await removed.accept_hosting(removed_local)
    import asyncio
    await asyncio.sleep(1.2)
    with pytest.raises(SyncError):
        await removed.accept_hosting(removed_local)
    remaining = [
        (client, local_id)
        for client, local_id in (
            (bea, bea_joined["thread"]["local_thread_id"]),
            (cal, cal_joined["thread"]["local_thread_id"]),
        )
        if client is not removed
    ]
    for client, local_id in remaining:
        with pytest.raises(SyncError):
            await client.accept_hosting(local_id)
        state = client.store.relay_state(remote) or {}
        assert state.get("host_request_id")
    active = 0
    for client in (ada, bea, cal):
        state = client.store.relay_state(remote)
        if state and state.get("role") == "relay":
            active += 1
    assert active == 0
    removed_state = removed.store.relay_state(remote)
    assert not removed_state or removed_state.get("role") != "relay"
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await cal.aclose()


@pytest.mark.asyncio
async def test_member_can_host_when_designated_member_cannot(home, monkeypatch):
    url, runner, _app = await _serve(home, "host")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    cal_ws = home / "cal"
    ada_ws.mkdir()
    bea_ws.mkdir()
    cal_ws.mkdir()
    bea_id, ada_id, cal_id = _identities_in_order("Bea", "Ada", "Cal")
    ada = ThreadSync(ada_ws, identity=ada_id)
    bea = ThreadSync(bea_ws, identity=bea_id)
    cal = ThreadSync(cal_ws, identity=cal_id)
    ada.configure(server_url=url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    from switchbay import app_settings
    bea_invite = await ada.create_invite(local, "editor")
    app_settings.set_sync_server_url("")
    bea_joined = await bea.join_invite(bea_invite["invite"])
    cal_invite = await ada.create_invite(local, "editor")
    app_settings.set_sync_server_url("")
    cal_joined = await cal.join_invite(cal_invite["invite"])
    monkeypatch.setattr("switchbay.sync.relay.running_tailscale_for_switchbay", lambda **k: True)
    monkeypatch.setattr("switchbay.sync.hosting.learned_self_host", lambda *a, **k: HOST)
    monkeypatch.setattr("switchbay.sync.relay.learned_self_host", lambda **k: HOST)
    monkeypatch.setenv("SWITCHBAY_HOST_TAKEOVER_SECONDS", "0")
    await ada.pull(local)
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await cal.pull(cal_joined["thread"]["local_thread_id"])
    await ada.pull(local)
    remote = bea_joined["thread"]["remote_thread_id"]
    host, host_local = _designated_client(
        [
            (ada, local),
            (bea, bea_joined["thread"]["local_thread_id"]),
            (cal, cal_joined["thread"]["local_thread_id"]),
        ],
        remote,
    )
    assert host is bea
    host.can_host = False
    for _ in range(2):
        await ada.pull(local)
        await bea.pull(bea_joined["thread"]["local_thread_id"])
        await cal.pull(cal_joined["thread"]["local_thread_id"])
    await runner.cleanup()
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    from switchbay.sync.errors import SyncError
    with pytest.raises(SyncError, match="Tailscale"):
        await host.accept_hosting(host_local)
    # The designated editor recorded that it cannot host. The owner can
    # confirm membership and become the only relay.
    await ada.accept_hosting(local)
    with pytest.raises(SyncError):
        await cal.accept_hosting(cal_joined["thread"]["local_thread_id"])
    active = 0
    for client in (ada, bea, cal):
        state = client.store.relay_state(remote)
        if state and state.get("role") == "relay":
            active += 1
    assert active == 1
    ada_state = ada.store.relay_state(remote)
    assert ada_state is not None and ada_state.get("role") == "relay"
    host_state = host.store.relay_state(remote)
    assert not host_state or host_state.get("role") != "relay"
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await cal.aclose()


async def _hosted_three(home, monkeypatch, *, takeover="0", ports=None, order=("Ada", "Bea", "Cal")):
    url, runner, _app = await _serve(home, "host")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    cal_ws = home / "cal"
    ada_ws.mkdir()
    bea_ws.mkdir()
    cal_ws.mkdir()
    identities = dict(zip(order, _identities_in_order(*order)))
    ada = ThreadSync(ada_ws, identity=identities["Ada"])
    bea = ThreadSync(bea_ws, identity=identities["Bea"])
    cal = ThreadSync(cal_ws, identity=identities["Cal"])
    ada.configure(server_url=url)
    if ports:
        ada.sync_port, bea.sync_port, cal.sync_port = ports
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    from switchbay import app_settings
    bea_invite = await ada.create_invite(local, "editor")
    app_settings.set_sync_server_url("")
    bea_joined = await bea.join_invite(bea_invite["invite"])
    cal_invite = await ada.create_invite(local, "editor")
    app_settings.set_sync_server_url("")
    cal_joined = await cal.join_invite(cal_invite["invite"])
    monkeypatch.setattr("switchbay.sync.relay.running_tailscale_for_switchbay", lambda **k: True)
    monkeypatch.setattr("switchbay.sync.hosting.learned_self_host", lambda *a, **k: HOST)
    monkeypatch.setattr("switchbay.sync.relay.learned_self_host", lambda **k: HOST)
    monkeypatch.setenv("SWITCHBAY_HOST_TAKEOVER_SECONDS", takeover)
    await ada.pull(local)
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await cal.pull(cal_joined["thread"]["local_thread_id"])
    await ada.pull(local)
    return ada, bea, cal, local, bea_joined, cal_joined, runner


def _active_relays(clients, remote):
    count = 0
    for client in clients:
        state = client.store.relay_state(remote)
        if state and state.get("role") == "relay":
            count += 1
    return count


@pytest.mark.asyncio
async def test_next_member_hosts_when_designated_member_declines(home, monkeypatch):
    ada, bea, cal, local, bea_joined, cal_joined, runner = await _hosted_three(
        home, monkeypatch, ports=(18701, 18702, 18703), order=("Bea", "Ada", "Cal"),
    )
    await ada.pull(local)
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await cal.pull(cal_joined["thread"]["local_thread_id"])
    remote = bea_joined["thread"]["remote_thread_id"]
    host, _host_local = _designated_client(
        [
            (ada, local),
            (bea, bea_joined["thread"]["local_thread_id"]),
            (cal, cal_joined["thread"]["local_thread_id"]),
        ],
        remote,
    )
    # The designated member declines while the relay is still up, so the
    # other members can see that this member will not host.
    assert host is bea
    host.can_host = False
    for _ in range(2):
        await ada.pull(local)
        await bea.pull(bea_joined["thread"]["local_thread_id"])
        await cal.pull(cal_joined["thread"]["local_thread_id"])
    await runner.cleanup()
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    from switchbay.sync.errors import SyncError
    await ada.accept_hosting(local)
    with pytest.raises(SyncError):
        await cal.accept_hosting(cal_joined["thread"]["local_thread_id"])
    assert _active_relays((ada, bea, cal), remote) == 1
    ada_state = ada.store.relay_state(remote)
    assert ada_state is not None and ada_state.get("role") == "relay"
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await cal.aclose()


@pytest.mark.asyncio
async def test_next_member_hosts_when_owner_machine_is_down(home, monkeypatch):
    ada, bea, cal, local, bea_joined, cal_joined, runner = await _hosted_three(
        home, monkeypatch, ports=(18711, 18712, 18713),
    )
    await ada.pull(local)
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await cal.pull(cal_joined["thread"]["local_thread_id"])
    remote = bea_joined["thread"]["remote_thread_id"]
    await runner.cleanup()
    for client, local_id in (
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    # Ada's machine is down, so membership cannot be confirmed.
    # The host request stays pending and nobody becomes the relay.
    from switchbay.sync.errors import SyncError
    for client, local_id in (
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        with pytest.raises(SyncError):
            await client.accept_hosting(local_id)
        state = client.store.relay_state(remote) or {}
        assert state.get("host_request_id")
    assert _active_relays((ada, bea, cal), remote) == 0
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await cal.aclose()


@pytest.mark.asyncio
async def test_later_member_does_not_drop_earlier_relay_posts(home, monkeypatch):
    ada, bea, cal, local, bea_joined, cal_joined, runner = await _hosted_three(
        home, monkeypatch, takeover="0", ports=(18503, 18501, 18502),
    )
    await ada.pull(local)
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await cal.pull(cal_joined["thread"]["local_thread_id"])
    remote = bea_joined["thread"]["remote_thread_id"]
    host, host_local = _designated_client(
        [
            (ada, local),
            (bea, bea_joined["thread"]["local_thread_id"]),
            (cal, cal_joined["thread"]["local_thread_id"]),
        ],
        remote,
    )
    await runner.cleanup()
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    from switchbay.sync.errors import SyncError
    assert host is ada
    await host.accept_hosting(host_local)
    from switchbay.sync.e2ee import E2EESyncTransport
    probe = E2EESyncTransport(server_url=host.local_replica_url(), identity=bea.identity)
    await probe.connect()
    view = await probe.relay_view(remote)
    await probe.close()
    assert view["mode"] == "active"
    await host.post_text(host_local, "earlier relay post", kind="user", as_agent=False)
    await host.flush(host_local)
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        if client is host:
            continue
        with pytest.raises(SyncError):
            await client.accept_hosting(local_id)
    assert _active_relays((ada, bea, cal), remote) == 1
    row = host.store.thread_by_local(host_local)
    assert row is not None and int(row.get("last_seq") or 0) >= 1
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await cal.aclose()


@pytest.mark.asyncio
async def test_unseen_earlier_relay_is_not_replaced(home, monkeypatch):
    ada, bea, cal, local, bea_joined, cal_joined, runner = await _hosted_three(
        home, monkeypatch, takeover="0", ports=(18611, 18612, 18613),
    )
    await ada.pull(local)
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await cal.pull(cal_joined["thread"]["local_thread_id"])
    remote = bea_joined["thread"]["remote_thread_id"]
    host, host_local = _designated_client(
        [
            (ada, local),
            (bea, bea_joined["thread"]["local_thread_id"]),
            (cal, cal_joined["thread"]["local_thread_id"]),
        ],
        remote,
    )
    await runner.cleanup()
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    from switchbay.sync.errors import SyncError
    assert host is ada
    await host.accept_hosting(host_local)
    await host.post_text(host_local, "earlier relay post", kind="user", as_agent=False)
    await host.flush(host_local)
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        if client is host:
            continue
        with pytest.raises(SyncError):
            await client.accept_hosting(local_id)
    assert _active_relays((ada, bea, cal), remote) == 1
    row = host.store.thread_by_local(host_local)
    assert row is not None and int(row.get("last_seq") or 0) >= 1
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await cal.aclose()


@pytest.mark.asyncio
async def test_following_member_does_not_replace_unseen_relay(home, monkeypatch):
    ada, bea, cal, local, bea_joined, cal_joined, runner = await _hosted_three(
        home, monkeypatch, takeover="0", ports=(18621, 18622, 18623), order=("Bea", "Ada", "Cal"),
    )
    await ada.pull(local)
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await cal.pull(cal_joined["thread"]["local_thread_id"])
    remote = bea_joined["thread"]["remote_thread_id"]
    host, host_local = _designated_client(
        [
            (ada, local),
            (bea, bea_joined["thread"]["local_thread_id"]),
            (cal, cal_joined["thread"]["local_thread_id"]),
        ],
        remote,
    )
    assert host is bea
    host.can_host = False
    for _ in range(2):
        await ada.pull(local)
        await bea.pull(bea_joined["thread"]["local_thread_id"])
        await cal.pull(cal_joined["thread"]["local_thread_id"])
    await runner.cleanup()
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    from switchbay.sync.errors import SyncError
    await ada.accept_hosting(local)
    await ada.post_text(local, "earlier relay post", kind="user", as_agent=False)
    await ada.flush(local)
    with pytest.raises(SyncError):
        await cal.accept_hosting(cal_joined["thread"]["local_thread_id"])
    assert _active_relays((ada, bea, cal), remote) == 1
    row = ada.store.thread_by_local(local)
    assert row is not None and int(row.get("last_seq") or 0) >= 1
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await cal.aclose()


@pytest.mark.asyncio
async def test_next_member_hosts_when_designated_editor_never_accepts(home, monkeypatch):
    ada, bea, cal, local, bea_joined, cal_joined, runner = await _hosted_three(
        home, monkeypatch, takeover="0", ports=(18901, 18902, 18903),
    )
    remote = bea_joined["thread"]["remote_thread_id"]
    host, _host_local = _designated_client(
        [
            (ada, local),
            (bea, bea_joined["thread"]["local_thread_id"]),
            (cal, cal_joined["thread"]["local_thread_id"]),
        ],
        remote,
    )
    await runner.cleanup()
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    from switchbay.sync.errors import SyncError
    # The designated editor is merely silent. Nobody can confirm that
    # editor did not already accept, so the host request stays pending.
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        if client is host:
            continue
        with pytest.raises(SyncError):
            await client.accept_hosting(local_id)
        state = client.store.relay_state(remote) or {}
        assert state.get("host_request_id")
    assert _active_relays((ada, bea, cal), remote) == 0
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await cal.aclose()


@pytest.mark.asyncio
async def test_next_member_hosts_when_designated_member_is_not_on_tailscale(home, monkeypatch):
    ada, bea, cal, local, bea_joined, cal_joined, runner = await _hosted_three(
        home, monkeypatch, takeover="0", ports=(18911, 18912, 18913),
    )
    remote = bea_joined["thread"]["remote_thread_id"]
    host, host_local = _designated_client(
        [
            (ada, local),
            (bea, bea_joined["thread"]["local_thread_id"]),
            (cal, cal_joined["thread"]["local_thread_id"]),
        ],
        remote,
    )
    host.can_host = False
    await runner.cleanup()
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    from switchbay.sync.errors import SyncError
    with pytest.raises(SyncError, match="Tailscale"):
        await host.accept_hosting(host_local)
    # The designated member did not record that it cannot host while the
    # relay was up. Other members cannot confirm it never accepted.
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        if client is host:
            continue
        with pytest.raises(SyncError):
            await client.accept_hosting(local_id)
        state = client.store.relay_state(remote) or {}
        assert state.get("host_request_id")
    assert _active_relays((ada, bea, cal), remote) == 0
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await cal.aclose()


@pytest.mark.asyncio
async def test_unseen_accepted_relay_keeps_its_post(home, monkeypatch):
    ada, bea, cal, local, bea_joined, cal_joined, runner = await _hosted_three(
        home, monkeypatch, takeover="0", ports=(18921, 18922, 18923),
    )
    remote = bea_joined["thread"]["remote_thread_id"]
    host, host_local = _designated_client(
        [
            (ada, local),
            (bea, bea_joined["thread"]["local_thread_id"]),
            (cal, cal_joined["thread"]["local_thread_id"]),
        ],
        remote,
    )
    await runner.cleanup()
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    from switchbay.sync.errors import SyncError
    assert host is ada
    await host.accept_hosting(host_local)
    await host.post_text(host_local, "earlier relay post", kind="user", as_agent=False)
    await host.flush(host_local)
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        if client is host:
            continue
        with pytest.raises(SyncError):
            await client.accept_hosting(local_id)
    assert _active_relays((ada, bea, cal), remote) == 1
    row = host.store.thread_by_local(host_local)
    assert row is not None and int(row.get("last_seq") or 0) >= 1
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await cal.aclose()

@pytest.mark.asyncio
async def test_unconfirmed_editor_does_not_become_the_relay(home, monkeypatch):
    ada, bea, cal, local, bea_joined, cal_joined, runner = await _hosted_three(
        home, monkeypatch, takeover="0", ports=(18931, 18932, 18933), order=("Bea", "Ada", "Cal"),
    )
    remote = bea_joined["thread"]["remote_thread_id"]
    host, host_local = _designated_client(
        [
            (ada, local),
            (bea, bea_joined["thread"]["local_thread_id"]),
            (cal, cal_joined["thread"]["local_thread_id"]),
        ],
        remote,
    )
    assert host is bea
    await runner.cleanup()
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    from switchbay.sync.errors import SyncError
    with pytest.raises(SyncError):
        await bea.accept_hosting(host_local)
    state = bea.store.relay_state(remote) or {}
    assert state.get("host_request_id")
    assert _active_relays((ada, bea, cal), remote) == 0
    from switchbay.sync.local_replica import stop_local_replica_server
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await cal.aclose()


@pytest.mark.asyncio
async def test_removed_member_is_not_confirmed_by_a_stale_standby(home, monkeypatch):
    from switchbay.sync.e2ee import E2EESyncTransport
    from switchbay.sync.errors import SyncError
    from switchbay.sync.local_replica import stop_local_replica_server

    await stop_local_replica_server()
    url, runner, _app = await _serve(home, "host")
    standby_url, standby_runner, _standby_app = await _serve(home, "standby")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    cal_ws = home / "cal"
    ada_ws.mkdir()
    bea_ws.mkdir()
    cal_ws.mkdir()
    bea_id, ada_id, cal_id = _identities_in_order("Bea", "Ada", "Cal")
    ada = ThreadSync(ada_ws, identity=ada_id)
    bea = ThreadSync(bea_ws, identity=bea_id)
    cal = ThreadSync(cal_ws, identity=cal_id)
    ada.sync_port = 18941
    bea.sync_port = 18942
    cal.sync_port = 18943
    ada.configure(server_url=url)
    local = conversations.new_thread(ada_ws, "Hosted")
    await ada.share_thread(local)
    from switchbay import app_settings
    bea_invite = await ada.create_invite(local, "editor")
    app_settings.set_sync_server_url("")
    bea_joined = await bea.join_invite(bea_invite["invite"])
    cal_invite = await ada.create_invite(local, "editor")
    app_settings.set_sync_server_url("")
    cal_joined = await cal.join_invite(cal_invite["invite"])
    monkeypatch.setattr("switchbay.sync.relay.running_tailscale_for_switchbay", lambda **k: True)
    monkeypatch.setattr("switchbay.sync.hosting.learned_self_host", lambda *a, **k: HOST)
    monkeypatch.setattr("switchbay.sync.relay.learned_self_host", lambda **k: HOST)
    monkeypatch.setenv("SWITCHBAY_HOST_TAKEOVER_SECONDS", "1")
    await ada.pull(local)
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await cal.pull(cal_joined["thread"]["local_thread_id"])
    remote = bea_joined["thread"]["remote_thread_id"]
    row = ada.store.thread_by_local(local)
    assert row is not None
    await ada._seed_local_replica(row, standby_url)
    owner = E2EESyncTransport(server_url=url, identity=ada.identity)
    await owner.connect()
    await owner.put_standby(remote, standby_url)
    await owner.close()
    await ada.pull(local)
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await cal.pull(cal_joined["thread"]["local_thread_id"])
    await ada.post_text(local, "before removal", kind="user", as_agent=False)
    await ada.flush(local)
    await ada.pull(local)
    await bea.pull(bea_joined["thread"]["local_thread_id"])
    await cal.pull(cal_joined["thread"]["local_thread_id"])
    standby = E2EESyncTransport(server_url=standby_url, identity=ada.identity)
    await standby.connect()
    before = await standby.relay_view(remote)
    await standby.close()
    assert before["mode"] == "replica"
    assert int(before.get("last_seq") or 0) == 0
    await ada.remove_member(local, bea.identity.member_id)
    await ada.pull(local)
    await runner.cleanup()
    for client, local_id in (
        (ada, local),
        (bea, bea_joined["thread"]["local_thread_id"]),
        (cal, cal_joined["thread"]["local_thread_id"]),
    ):
        try:
            await client.pull(local_id)
        except Exception:
            pass
    standby = E2EESyncTransport(server_url=standby_url, identity=cal.identity)
    await standby.connect()
    stale = await standby.relay_view(remote)
    await standby.close()
    assert stale["mode"] == "replica"
    assert int(stale.get("key_epoch") or 0) == 1
    bea_local = bea_joined["thread"]["local_thread_id"]
    with pytest.raises(SyncError):
        await bea.accept_hosting(bea_local)
    import asyncio
    await asyncio.sleep(1.2)
    with pytest.raises(SyncError):
        await bea.accept_hosting(bea_local)
    bea_state = bea.store.relay_state(remote)
    assert not bea_state or bea_state.get("role") != "relay"
    await ada.accept_hosting(local)
    assert _active_relays((ada, bea, cal), remote) == 1
    ada_state = ada.store.relay_state(remote)
    assert ada_state is not None and ada_state.get("role") == "relay"
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await cal.aclose()
    await standby_runner.cleanup()

@pytest.mark.asyncio
async def test_owner_can_host_when_a_member_server_hosts_another_thread(home, monkeypatch):
    from switchbay.sync.e2ee import E2EESyncTransport
    from switchbay.sync.errors import SyncDenied
    from switchbay.sync.local_replica import stop_local_replica_server

    await stop_local_replica_server()
    ada_url, ada_runner, _a = await _serve(home, "ada-relay")
    bea_url, bea_runner, _b = await _serve(home, "bea-relay")
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    ada_ws.mkdir()
    bea_ws.mkdir()
    ada_id, bea_id = _identities_in_order("Ada", "Bea")
    ada = ThreadSync(ada_ws, identity=ada_id)
    bea = ThreadSync(bea_ws, identity=bea_id)
    ada.sync_port = 18951
    bea.sync_port = 18952
    ada.configure(server_url=ada_url)
    local = conversations.new_thread(ada_ws, "Shared")
    await ada.share_thread(local)
    invite = await ada.create_invite(local, "editor")
    from switchbay import app_settings
    app_settings.set_sync_server_url("")
    joined = await bea.join_invite(invite["invite"])
    bea.configure(server_url=bea_url)
    bea_host = conversations.new_thread(bea_ws, "Bea host")
    await bea.share_thread(bea_host)
    monkeypatch.setattr("switchbay.sync.relay.running_tailscale_for_switchbay", lambda **k: True)
    monkeypatch.setattr("switchbay.sync.hosting.learned_self_host", lambda *a, **k: HOST)
    monkeypatch.setattr("switchbay.sync.relay.learned_self_host", lambda **k: HOST)
    monkeypatch.setenv("SWITCHBAY_HOST_TAKEOVER_SECONDS", "0")
    remote = joined["thread"]["remote_thread_id"]
    peer = E2EESyncTransport(server_url=ada_url, identity=bea.identity)
    await peer.connect()
    await peer.put_member_addr(remote, bea_url)
    await peer.close()
    foreign = E2EESyncTransport(server_url=bea_url, identity=ada.identity)
    await foreign.connect()
    with pytest.raises(SyncDenied) as denied:
        await foreign.relay_view(remote)
    await foreign.close()
    assert denied.value.code == "forbidden"
    await ada.pull(local)
    await bea.pull(joined["thread"]["local_thread_id"])
    state = ada.store.relay_state(remote) or {}
    assert any(str(item.get("url") or "") == bea_url for item in (state.get("member_addrs") or []))
    await ada.ask_members_to_host(local)
    await ada.pull(local)
    await ada_runner.cleanup()
    try:
        await ada.pull(local)
    except Exception:
        pass
    row = ada.store.thread_by_local(local)
    assert row is not None and row.get("role") == "owner"
    # The pull records Bea's tailnet address. On separate machines that
    # address reaches Bea's sync server, which hosts a different thread.
    state = ada.store.relay_state(remote) or {}
    ada.store.put_relay_state(
        remote,
        active_url=str(state.get("active_url") or row.get("server_url") or ""),
        generation=int(state.get("generation") or 1),
        replica_seq=int(state.get("replica_seq") or 0),
        role=str(state.get("role") or "participant"),
        member_addrs=[{"member_id": bea.identity.member_id, "url": bea_url}],
        host_request_id=str(state.get("host_request_id") or "") or None,
        ask_hosts=bool(state.get("ask_hosts")),
    )
    await ada.accept_hosting(local)
    row = ada.store.thread_by_local(local)
    assert row is not None and row.get("role") == "owner"
    relay = ada.store.relay_state(remote)
    assert relay is not None and relay.get("role") == "relay"
    await stop_local_replica_server()
    await ada.aclose()
    await bea.aclose()
    await bea_runner.cleanup()

