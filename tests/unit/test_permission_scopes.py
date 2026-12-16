"""Turn, thread, and workspace grants can be promoted, demoted, and rescinded."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from switchbay import daemon, permissions


class _Req:
    def __init__(self, workspace: Path, body: dict | None = None, app: dict | None = None):
        self.app = {"workspace": workspace, "runs": {}}
        if app:
            self.app.update(app)
        self.query: dict[str, str] = {}
        self._body = body or {}

    async def json(self):
        return self._body


def _remember(workspace: Path, pattern: str) -> None:
    permissions.add_pattern(workspace, pattern)


@pytest.mark.asyncio
async def test_sections_list_remembered_and_session(tmp_path: Path):
    _remember(tmp_path, "Bash(ls*)")
    rec = permissions.register(
        workspace=tmp_path, provider="claude-code", tool="Read",
        tool_input={"file_path": "notes.md"}, run_id="run-1",
    )
    permissions.resolve(
        rec.req_id, decision="approve", remember=False,
        session=True, pattern="Read(*)",
    )
    listed = await daemon.handle_permission_allow_list(_Req(tmp_path))  # type: ignore[arg-type]
    body = json.loads(listed.body)
    assert body["patterns"] == ["Bash(ls*)"]
    assert body["session"] == ["Read(*)"]
    assert body["turn"] == []
    assert body["thread"] == []
    workspace = {(row["pattern"], row["session"]) for row in body["workspace"]}
    assert workspace == {("Bash(ls*)", False), ("Read(*)", True)}


@pytest.mark.asyncio
async def test_promote_demote_and_rescind(tmp_path: Path):
    _remember(tmp_path, "Bash(ls*)")
    app = {"thread_id": "thread-a", "runs": {
        "run-9": {"thread_id": "thread-a", "run_id": "run-9", "status": "running"},
    }}

    demoted = await daemon.handle_permission_scope(_Req(  # type: ignore[arg-type]
        tmp_path,
        {"pattern": "Bash(ls*)", "scope": "workspace", "action": "demote"},
        app,
    ))
    assert demoted.status == 200
    body = json.loads(demoted.body)
    assert body["workspace"] == []
    assert body["thread"] == [{"pattern": "Bash(ls*)", "session": False}]
    assert permissions.list_allowed(tmp_path) == []
    assert permissions.is_pre_approved(
        tmp_path, "Bash(ls*)", thread_id="thread-a",
    )
    assert not permissions.is_pre_approved(
        tmp_path, "Bash(ls*)", thread_id="thread-b",
    )

    narrower = await daemon.handle_permission_scope(_Req(  # type: ignore[arg-type]
        tmp_path,
        {"pattern": "Bash(ls*)", "scope": "thread", "action": "demote", "thread_id": "thread-a"},
        app,
    ))
    body = json.loads(narrower.body)
    assert body["thread"] == []
    assert body["turn"] == [{"pattern": "Bash(ls*)", "session": False}]
    assert permissions.is_pre_approved(
        tmp_path, "Bash(ls*)", thread_id="thread-a", run_id="run-9",
    )

    wider = await daemon.handle_permission_scope(_Req(  # type: ignore[arg-type]
        tmp_path,
        {"pattern": "Bash(ls*)", "scope": "turn", "action": "promote", "thread_id": "thread-a"},
        app,
    ))
    body = json.loads(wider.body)
    assert body["turn"] == []
    assert body["thread"] == [{"pattern": "Bash(ls*)", "session": False}]

    kept = await daemon.handle_permission_scope(_Req(  # type: ignore[arg-type]
        tmp_path,
        {"pattern": "Bash(ls*)", "scope": "thread", "action": "promote", "thread_id": "thread-a"},
        app,
    ))
    body = json.loads(kept.body)
    assert body["thread"] == []
    assert ("Bash(ls*)", False) in {
        (row["pattern"], row["session"]) for row in body["workspace"]
    }
    assert permissions.is_pre_approved(tmp_path, "Bash(ls*)", thread_id="thread-b")

    gone = await daemon.handle_permission_scope(_Req(  # type: ignore[arg-type]
        tmp_path,
        {"pattern": "Bash(ls*)", "scope": "workspace", "action": "rescind"},
        app,
    ))
    body = json.loads(gone.body)
    assert body["workspace"] == []
    assert not permissions.is_pre_approved(tmp_path, "Bash(ls*)")


@pytest.mark.asyncio
async def test_promoting_a_session_grant_keeps_it_after_restart_would(tmp_path: Path):
    rec = permissions.register(
        workspace=tmp_path, provider="claude-code", tool="Read",
        tool_input={"file_path": "notes.md"}, run_id="run-1", thread_id="thread-a",
    )
    permissions.resolve(
        rec.req_id, decision="approve", remember=False,
        session=True, pattern="Read(*)",
    )
    promoted = await daemon.handle_permission_scope(_Req(  # type: ignore[arg-type]
        tmp_path,
        {
            "pattern": "Read(*)", "scope": "workspace", "action": "promote",
            "session": True, "thread_id": "thread-a",
        },
        {"thread_id": "thread-a"},
    ))
    body = json.loads(promoted.body)
    assert body["session"] == []
    assert permissions.list_allowed(tmp_path) == ["Read(*)"]
    assert ("Read(*)", False) in {
        (row["pattern"], row["session"]) for row in body["workspace"]
    }


@pytest.mark.asyncio
async def test_codex_sentinel_is_not_a_scope_row(tmp_path: Path):
    permissions.add_pattern(tmp_path, "_codex:full-access")
    listed = json.loads((await daemon.handle_permission_allow_list(  # type: ignore[arg-type]
        _Req(tmp_path),
    )).body)
    assert listed["patterns"] == ["_codex:full-access"]
    assert listed["workspace"] == []
    refused = await daemon.handle_permission_scope(_Req(  # type: ignore[arg-type]
        tmp_path,
        {"pattern": "_codex:full-access", "scope": "workspace", "action": "demote",
         "thread_id": "thread-a"},
        {"thread_id": "thread-a"},
    ))
    assert refused.status == 400
    assert permissions.list_allowed(tmp_path) == ["_codex:full-access"]


def test_a_turn_grant_ends_when_the_next_run_asks(tmp_path: Path):
    permissions._add_turn_grant(tmp_path, "thread-a", "Bash(ls*)", "run-9")
    assert permissions.is_pre_approved(
        tmp_path, "Bash(ls*)", thread_id="thread-a", run_id="run-9",
    )
    assert not permissions.is_pre_approved(
        tmp_path, "Bash(ls*)", thread_id="thread-a", run_id="run-next",
    )
    assert permissions.list_turn_grants(tmp_path, "thread-a", None) == []
