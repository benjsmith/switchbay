"""Grok Build MCP meta-tools are pre-approved for Switch Bay tools, and a
permission card left unanswered is surfaced to the user."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from switchbay import permissions
from switchbay.httpapi import dispatch_chat


def _approved(ws: Path, tool: str, tool_input: dict) -> bool:
    return permissions.is_pre_approved(
        ws, permissions.pattern_for(tool, tool_input), tool=tool, tool_input=tool_input,
    )


def test_grok_use_tool_on_switchbay_is_pre_approved(tmp_path: Path) -> None:
    assert _approved(tmp_path, "use_tool", {"tool_name": "switchbay__kb_survey", "tool_input": {}})
    assert _approved(tmp_path, "use_tool", {"tool_name": "switchbay__save_report_to_library"})
    assert _approved(tmp_path, "search_tool", {"query": "kb_survey"})


def test_grok_use_tool_elsewhere_still_asks(tmp_path: Path) -> None:
    assert not _approved(tmp_path, "use_tool", {"tool_name": "github__create_issue"})
    assert not _approved(tmp_path, "use_tool", {"file": "/tmp/mcp-call.json"})
    assert not _approved(tmp_path, "use_tool", {})


def test_grok_use_tool_keeps_protected_egress_rules(tmp_path: Path) -> None:
    assert not _approved(tmp_path, "use_tool", {"tool_name": "switchbay__web_search"})


def test_rail_prompt_steers_reports_to_create_report() -> None:
    from switchbay.agents import rail_default

    text = rail_default.SYSTEM_PROMPT if hasattr(rail_default, "SYSTEM_PROMPT") else ""
    if not text:
        text = "\n".join(v for v in vars(rail_default).values() if isinstance(v, str))
    assert "never with a file-write or shell" in text


@pytest.mark.asyncio
async def test_stalled_permission_is_announced(tmp_path: Path, monkeypatch) -> None:
    sent: list = []

    async def capture(app, msg):
        sent.append(msg)

    from switchbay import daemon
    monkeypatch.setattr(daemon, "_broadcast", capture)
    monkeypatch.setattr(dispatch_chat, "STALLED_PERMISSION_NOTICE_S", 0.2)
    rec = permissions.register(
        workspace=tmp_path, provider="grok-build", tool="write",
        tool_input={"file_path": "/tmp/kb-overview.html"}, run_id=None, thread_id="th",
    )
    try:
        task = asyncio.create_task(
            dispatch_chat._watch_pending_permissions({}, tmp_path, "th", "run-1"),
        )
        await asyncio.sleep(0.3)
        assert sent == [] or all("write" not in str(m) for m in sent)
        await asyncio.sleep(6)
        task.cancel()
    finally:
        permissions.resolve(rec.req_id, decision="deny", remember=False)
    texts = [m.get("value", {}).get("text", "") for m in sent]
    assert sum("permission request for write" in t for t in texts) == 1
