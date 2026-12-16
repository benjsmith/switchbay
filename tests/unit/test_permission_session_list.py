"""Session allows show up in the permissions listing and can be revoked."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from switchbay import daemon, permissions


def _grant_session(workspace: Path, pattern: str) -> None:
    rec = permissions.register(
        workspace=workspace,
        provider="claude-code",
        tool="Read",
        tool_input={"file_path": "notes.md"},
        run_id="run-1",
    )
    permissions.resolve(
        rec.req_id, decision="approve", remember=False,
        session=True, pattern=pattern,
    )


class _Req:
    def __init__(self, workspace: Path, query: dict[str, str] | None = None):
        self.app = {"workspace": workspace}
        self.query = query or {}


@pytest.mark.asyncio
async def test_session_allow_is_listed_then_revoked(tmp_path: Path):
    _grant_session(tmp_path, "Read(*)")
    assert permissions.list_allowed(tmp_path) == []

    listed = await daemon.handle_permission_allow_list(_Req(tmp_path))  # type: ignore[arg-type]
    body = json.loads(listed.body)
    assert body["patterns"] == []
    assert body["session"] == ["Read(*)"]

    dropped = await daemon.handle_permission_allow_delete(_Req(  # type: ignore[arg-type]
        tmp_path, {"pattern": "Read(*)", "scope": "session"},
    ))
    assert dropped.status == 200
    assert permissions.list_allowed(tmp_path) == []

    again = await daemon.handle_permission_allow_list(_Req(tmp_path))  # type: ignore[arg-type]
    assert json.loads(again.body)["session"] == []


@pytest.mark.asyncio
async def test_revoking_a_remembered_pattern_leaves_the_session_allow(tmp_path: Path):
    permissions.add_pattern(tmp_path, "Bash(ls*)")
    _grant_session(tmp_path, "Read(*)")
    await daemon.handle_permission_allow_delete(_Req(  # type: ignore[arg-type]
        tmp_path, {"pattern": "Bash(ls*)"},
    ))
    body = json.loads((await daemon.handle_permission_allow_list(_Req(tmp_path))).body)  # type: ignore[arg-type]
    assert body["patterns"] == []
    assert body["session"] == ["Read(*)"]
    permissions.revoke_session(tmp_path, "Read(*)")
