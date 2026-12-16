"""One daemon run id is the turn, for Settings, the Claude hook, and tool processes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from switchbay import daemon, permissions, thread_modes, web_policy
from switchbay.kernel.harness import NodeRequest
from switchbay.kernel.harness_pi import spawn_env
from switchbay.llmgateway import claude_code_settings


def test_hook_sends_the_daemon_run_id_as_the_turn(tmp_path: Path):
    body = claude_code_settings._PERMISSION_HOOK_BODY
    assert '"run_id": session' in body
    assert 'os.environ.get("CSWY_TURN_ID")' in body
    assert 'os.environ.get("CSWY_RUN_ID")' in body
    assert '"turn_id"' in body
    written = claude_code_settings.write_permission_hook(tmp_path)
    assert '"turn_id"' in written.read_text(encoding="utf-8")


def test_listing_a_turn_grant_does_not_delete_it(tmp_path: Path):
    permissions._add_turn_grant(tmp_path, "thread-a", "Bash(ls*)", "run-9")
    assert permissions.list_turn_grants(tmp_path, "thread-a") == ["Bash(ls*)"]
    assert permissions.is_pre_approved(
        tmp_path, "Bash(ls*)", thread_id="thread-a", run_id=None,
    ) is False
    assert permissions.list_turn_grants(tmp_path, "thread-a") == ["Bash(ls*)"]


def test_claude_session_id_does_not_consume_the_turn(tmp_path: Path):
    """A demote during run-9 stays approved for run-9 and is not deleted
    by a check that only knows the Claude session id."""
    permissions._add_turn_grant(tmp_path, "thread-a", "Bash(ls*)", "run-9")
    assert permissions.is_pre_approved(
        tmp_path, "Bash(ls*)", thread_id="thread-a", run_id="run-9",
    )
    assert permissions.list_turn_grants(tmp_path, "thread-a") == ["Bash(ls*)"]
    # No turn id: not approved, grant remains.
    assert permissions.is_pre_approved(
        tmp_path, "Bash(ls*)", thread_id="thread-a", run_id=None,
    ) is False
    assert permissions.list_turn_grants(tmp_path, "thread-a") == ["Bash(ls*)"]


def test_idle_demote_applies_to_the_next_daemon_run_only(tmp_path: Path):
    permissions._add_turn_grant(tmp_path, "thread-a", "Bash(ls*)", None)
    assert permissions.is_pre_approved(
        tmp_path, "Bash(ls*)", thread_id="thread-a", run_id=None,
    ) is False
    assert permissions.list_turn_grants(tmp_path, "thread-a") == ["Bash(ls*)"]
    assert permissions.is_pre_approved(
        tmp_path, "Bash(ls*)", thread_id="thread-a", run_id="run-1",
    )
    assert permissions.is_pre_approved(
        tmp_path, "Bash(ls*)", thread_id="thread-a", run_id="run-1",
    )
    assert permissions.is_pre_approved(
        tmp_path, "Bash(ls*)", thread_id="thread-a", run_id="run-2",
    ) is False
    assert permissions.list_turn_grants(tmp_path, "thread-a") == []


def test_two_nodes_share_the_parent_turn(tmp_path: Path):
    """n1 and n2 are one user turn. Their ids are not the turn id."""
    parent = "run-abc12345"
    permissions._add_turn_grant(tmp_path, "thread-a", "Bash(ls*)", None)
    permissions.note_run_started(tmp_path, "thread-a", parent)
    for node in (f"{parent}-n1", f"{parent}-n2"):
        assert permissions.is_pre_approved(
            tmp_path, "Bash(ls*)", thread_id="thread-a", run_id=parent,
        ), node
        assert permissions.list_turn_grants(tmp_path, "thread-a") == ["Bash(ls*)"]
    # A node id is a different turn and must not be what the hook sends.
    # Sending it would end the grant; the spawn exports the parent instead.
    assert permissions.is_pre_approved(
        tmp_path, "Bash(ls*)", thread_id="thread-a", run_id=f"{parent}-n1",
    ) is False
    assert permissions.list_turn_grants(tmp_path, "thread-a") == []


def test_active_run_id_is_the_parent(tmp_path: Path):
    from switchbay.httpapi.permissions import _active_run_id
    app = {
        "runs": {
            "child": {
                "thread_id": "thread-a",
                "run_id": "run-abc12345-n1",
                "parent_run_id": "run-abc12345",
                "status": "running",
            },
            "parent": {
                "thread_id": "thread-a",
                "run_id": "run-abc12345",
                "status": "running",
            },
        },
    }
    assert _active_run_id(app, "thread-a") == "run-abc12345"  # type: ignore[arg-type]
    del tmp_path


def test_idle_grant_binds_when_the_next_run_starts(tmp_path: Path):
    permissions._add_turn_grant(tmp_path, "thread-a", "Bash(ls*)", None)
    permissions.note_run_started(tmp_path, "thread-a", "run-quiet")
    assert permissions.is_pre_approved(
        tmp_path, "Bash(ls*)", thread_id="thread-a", run_id="run-quiet",
    )
    permissions.end_turn(tmp_path, "thread-a", "run-quiet")
    assert permissions.list_turn_grants(tmp_path, "thread-a") == []
    assert permissions.is_pre_approved(
        tmp_path, "Bash(ls*)", thread_id="thread-a", run_id="run-later",
    ) is False


def test_pi_spawn_drops_an_inherited_turn_id(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CSWY_TURN_ID", "from-outside")
    env = spawn_env(NodeRequest(
        package_id="curator",
        system="",
        user="",
        tools=[],
        provider_id="anthropic",
        model="claude",
        workspace=tmp_path,
    ))
    assert "CSWY_TURN_ID" not in env


def test_pi_env_exports_the_parent_turn(tmp_path: Path):
    env = spawn_env(NodeRequest(
        package_id="curator",
        system="",
        user="",
        tools=[],
        provider_id="anthropic",
        model="claude",
        workspace=tmp_path,
        run_id="run-abc12345-n1",
        attempt_id="a1",
        thread_id="thread-a",
        turn_id="run-abc12345",
    ))
    assert env["CSWY_RUN_ID"] == "run-abc12345-n1"
    assert env["CSWY_TURN_ID"] == "run-abc12345"


def test_ending_the_run_drops_its_turn_grant(tmp_path: Path):
    permissions._add_turn_grant(tmp_path, "thread-a", "Bash(ls*)", "run-9")
    permissions.end_turn(tmp_path, "thread-a", "run-8")
    assert permissions.list_turn_grants(tmp_path, "thread-a") == ["Bash(ls*)"]
    permissions.end_turn(tmp_path, "thread-a", "run-9")
    assert permissions.list_turn_grants(tmp_path, "thread-a") == []


@pytest.mark.asyncio
async def test_permission_request_uses_turn_id_not_the_cli_session(tmp_path: Path):
    permissions._add_turn_grant(tmp_path, "thread-a", "Bash(ls*)", "run-9")

    class Req:
        app = {"workspace": tmp_path}

        async def json(self):
            return {
                "provider": "claude-code",
                "tool": "Bash",
                "input": {"command": "ls"},
                "run_id": "claude-session",
                "turn_id": "run-9",
                "origin_thread": "thread-a",
            }

    resp = await daemon.handle_permission_request(Req())  # type: ignore[arg-type]
    body = json.loads(resp.body)
    assert body["decision"] == "approve"
    assert body.get("cached") is True
    assert permissions.list_turn_grants(tmp_path, "thread-a") == ["Bash(ls*)"]


def test_registry_and_mcp_post_the_daemon_run_id(tmp_path: Path, monkeypatch):
    captured: dict[str, dict] = {}

    class Resp:
        def read(self):
            return b'{"decision":"deny","reason":"no"}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def urlopen(req, timeout=None):
        captured["body"] = json.loads(req.data.decode())
        return Resp()

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    monkeypatch.setenv("CSWY_RUN_ID", "run-abc12345-n1")
    monkeypatch.setenv("CSWY_TURN_ID", "run-abc12345")
    monkeypatch.setenv("CSWY_THREAD_ID", "thread-a")
    permissions.request_protected_sync(tmp_path, "Bash", {"command": "ls"})
    assert captured["body"]["turn_id"] == "run-abc12345"
    assert captured["body"]["origin_thread"] == "thread-a"

    from switchbay import mcp_server
    mcp_server._request_web_approval(tmp_path, "research_search", {"query": "x"})
    assert captured["body"]["turn_id"] == "run-abc12345"
    assert captured["body"]["origin_thread"] == "thread-a"


def test_tool_process_web_switch_follows_cswy_thread_id(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    from switchbay import admin_policy
    admin_policy.reset_cache()
    web_policy.save(tmp_path, enabled=False)
    thread_modes.put(tmp_path, "thread-a", {
        "web": True, "browser": False, "computer": False,
    }, update_last=False)
    monkeypatch.delenv("CSWY_THREAD_ID", raising=False)
    assert permissions.web_egress_block_reason(
        tmp_path, "research_search", {"query": "x"},
    ) == "web egress is off for this workspace"
    monkeypatch.setenv("CSWY_THREAD_ID", "thread-a")
    assert permissions.web_egress_block_reason(
        tmp_path, "research_search", {"query": "x"},
    ) is None
    admin_policy.reset_cache()


def test_mcp_spec_and_pi_env_carry_the_thread_and_run(tmp_path: Path):
    spec = claude_code_settings.mcp_server_spec(tmp_path, record_env={
        "CSWY_RUN_ID": "run-9",
        "CSWY_ATTEMPT_ID": "a1",
        "CSWY_RECORD_THREAD": "thread-a",
    })
    assert spec["env"]["CSWY_THREAD_ID"] == "thread-a"
    assert spec["env"]["CSWY_RUN_ID"] == "run-9"
    env = spawn_env(NodeRequest(
        package_id="curator",
        system="",
        user="",
        tools=[],
        provider_id="anthropic",
        model="claude",
        workspace=tmp_path,
        run_id="run-9",
        attempt_id="a1",
        thread_id="thread-a",
    ))
    assert env["CSWY_THREAD_ID"] == "thread-a"
    assert env["CSWY_RUN_ID"] == "run-9"


def test_stamp_failure_stores_the_thread_off(tmp_path: Path, monkeypatch):
    def boom(_workspace: Path):
        raise OSError("unreadable")

    monkeypatch.setattr(thread_modes, "workspace_baseline", boom)
    stored = thread_modes.stamp_new_thread(tmp_path, "thread-a")
    assert stored == {"web": False, "browser": False, "computer": False}
    assert thread_modes.get(tmp_path, "thread-a")["web"] is False


def test_purged_threads_drop_their_permission_rows(tmp_path: Path):
    from switchbay import conversations
    tid = conversations.new_thread(tmp_path, "gone")
    permissions._add_thread_grant(tmp_path, tid, "Bash(ls*)")
    thread_modes.put(tmp_path, tid, {
        "web": True, "browser": False, "computer": False,
    }, update_last=True)
    conversations.purge_threads(tmp_path, [tid])
    assert permissions.list_thread_grants(tmp_path, tid) == []
    assert thread_modes.get(tmp_path, tid) is None
    # The last-set triple remains for the next new thread.
    assert thread_modes._load(tmp_path)["last"]["web"] is True
