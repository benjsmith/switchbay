"""Archive, list, and revive threads for `/thread-history`."""

from __future__ import annotations

import json
import time

import pytest
from aiohttp import web

from switchbay import conversations
from switchbay.sync.client import ThreadSync
from switchbay.sync.crypto import Identity
from switchbay.sync.group import is_group_thread
from switchbay.syncserver.app import build_app
from switchbay.syncserver.auth import ServerConfig
from switchbay.thread_history import parse_thread_history_args
from switchbay import admin_policy


@pytest.fixture
def workspace(monkeypatch, tmp_path):
    monkeypatch.setenv("SWITCHBAY_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


def _thread(workspace, title: str, text: str) -> str:
    tid = conversations.new_thread(workspace, title)
    conversations.append_event(workspace, tid, "user", text)
    return tid


def test_archive_keeps_the_thread_in_conversations_db(workspace):
    tid = _thread(workspace, "Planning", "kickoff notes for the workshop")
    assert conversations.archive_thread(workspace, tid) is True
    assert conversations.thread_is_archived(workspace, tid) is True
    live = conversations.list_threads(workspace)
    assert all(row["thread_id"] != tid for row in live)
    archived = conversations.list_archived_threads(workspace)
    assert archived[0]["thread_id"] == tid
    assert conversations.thread_kind(workspace, tid) == "structured-agent"


def test_history_list_indexes_short_id_name_and_description(workspace):
    first = _thread(workspace, "Alpha", "first thread")
    second = _thread(workspace, "Beta", "second thread")
    conversations.archive_thread(workspace, first)
    time.sleep(0.01)
    conversations.archive_thread(workspace, second)
    rows = conversations.list_archived_threads(workspace)
    assert [row["index"] for row in rows] == [1, 2]
    assert rows[0]["thread_id"] == second
    assert rows[0]["short_id"] == second[:8]
    assert rows[0]["title"] == "Beta"
    assert rows[0]["description"] == "second thread"


def test_history_description_truncates_near_150_characters(workspace):
    long = "word " * 80
    tid = _thread(workspace, "Long", long)
    conversations.archive_thread(workspace, tid)
    desc = conversations.list_archived_threads(workspace)[0]["description"]
    assert len(desc) <= 150
    assert desc.endswith("…")
    clipped = conversations.clip_history_description("x" * 200)
    assert len(clipped) == 150
    assert clipped.endswith("…")


def test_revive_by_index_id_prefix_and_name(workspace):
    alpha = _thread(workspace, "Project Alpha Design Workshop", "alpha notes")
    beta = _thread(workspace, "Beta notes", "beta notes")
    conversations.archive_thread(workspace, alpha)
    time.sleep(0.01)
    conversations.archive_thread(workspace, beta)
    listed = conversations.list_archived_threads(workspace)
    listed_ids = [row["thread_id"] for row in listed]

    by_index = conversations.resolve_archived_target(
        workspace, "2", listed_ids=listed_ids,
    )
    assert by_index["thread_id"] == listed_ids[1]

    by_prefix = conversations.resolve_archived_target(workspace, alpha[:7])
    assert by_prefix["thread_id"] == alpha

    by_name = conversations.resolve_archived_target(
        workspace, '"project alpha design workshop"',
    )
    assert by_name["thread_id"] == alpha

    conversations.revive_thread(workspace, alpha)
    assert conversations.thread_is_archived(workspace, alpha) is False
    live_ids = {row["thread_id"] for row in conversations.list_threads(workspace)}
    assert alpha in live_ids


def test_revive_by_all_digit_id_prefix(workspace, monkeypatch):
    digit_id = "5399459" + "a" * 25
    other_id = "b" * 32
    ids = iter((digit_id, other_id))

    class _FixedUUID:
        def __init__(self, hex_id: str) -> None:
            self.hex = hex_id

    monkeypatch.setattr(
        conversations.uuid, "uuid4", lambda: _FixedUUID(next(ids)),
    )
    alpha = _thread(workspace, "Digit prefix", "digit notes")
    beta = _thread(workspace, "Other thread", "other notes")
    assert alpha == digit_id
    assert beta == other_id
    conversations.archive_thread(workspace, alpha)
    time.sleep(0.01)
    conversations.archive_thread(workspace, beta)
    listed = conversations.list_archived_threads(workspace)
    listed_ids = [row["thread_id"] for row in listed]

    by_index = conversations.resolve_archived_target(
        workspace, "1", listed_ids=listed_ids,
    )
    assert by_index["thread_id"] == listed_ids[0]

    by_prefix = conversations.resolve_archived_target(workspace, "5399459")
    assert by_prefix["thread_id"] == digit_id

    with pytest.raises(ValueError, match="no archived thread"):
        conversations.resolve_archived_target(workspace, "6925531")


def test_parse_thread_history_args():
    assert parse_thread_history_args("") == {"action": "list", "target": ""}
    assert parse_thread_history_args("list") == {"action": "list", "target": ""}
    assert parse_thread_history_args("revive 5") == {"action": "revive", "target": "5"}
    assert parse_thread_history_args('revive "project alpha"') == {
        "action": "revive", "target": '"project alpha"',
    }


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


async def test_reviving_a_shared_thread_resumes_sync(home):
    url, runner = await _serve(home)
    ada_ws = home / "ada"
    bea_ws = home / "bea"
    ada_ws.mkdir()
    bea_ws.mkdir()
    ada = ThreadSync(ada_ws, identity=Identity.generate("Ada"))
    bea = ThreadSync(bea_ws, identity=Identity.generate("Bea"))
    try:
        tid = conversations.new_thread(ada.workspace, "Group room")
        conversations.append_event(ada.workspace, tid, "user", "hello group")
        await ada.share_thread(tid, server_url=url)
        invite = await ada.create_invite(tid, "editor")
        joined = await bea.join_invite(invite["invite"])
        bea_tid = joined["thread"]["local_thread_id"]
        await ada.pull(tid)
        await bea.pull(bea_tid)
        conversations.archive_thread(ada.workspace, tid)
        assert conversations.thread_is_archived(ada.workspace, tid)
        await bea.post_text(bea_tid, "while you were away")
        skipped = await ada.flush_all()
        assert skipped == []
        conversations.revive_thread(ada.workspace, tid)
        assert conversations.thread_is_archived(ada.workspace, tid) is False
        assert is_group_thread(ada.workspace, tid)
        applied = await ada.pull(tid)
        texts = [str(row.get("summary") or row.get("text") or "") for row in applied]
        assert any("while you were away" in text for text in texts)
        live_ids = {row["thread_id"] for row in conversations.list_threads(ada.workspace)}
        assert tid in live_ids
    finally:
        await ada.aclose()
        await bea.aclose()
        await runner.cleanup()
