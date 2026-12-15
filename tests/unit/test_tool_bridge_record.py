"""Tool-call record in the tool bridges: the MCP server (CLI agents such
as Grok Build) and Pi's tool server. Real processes, real tools."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from switchbay import conversations, tool_calls, tools

SRC = str(Path(tool_calls.__file__).resolve().parents[1])


def _env(run_id: str | None, attempt: str | None, thread: str | None, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("CSWY_")}
    env["PYTHONPATH"] = SRC
    env.update(tool_calls.record_env(run_id, attempt, thread))
    env.update(extra)
    return env


def _append_argv(path: Path) -> list[str]:
    return [sys.executable, "-c", f"open({str(path)!r}, 'a').write('CALL\\n')"]


def _calls(path: Path) -> int:
    return path.read_text(encoding="utf-8").splitlines().count("CALL") if path.is_file() else 0


def test_record_env_needs_all_three_parts():
    assert tool_calls.record_env("run-1", "att-1", None) == {}
    assert tool_calls.record_env(None, "att-1", "th") == {}
    assert tool_calls.record_env("run-1", "att-1", "th") == {
        "CSWY_RUN_ID": "run-1", "CSWY_ATTEMPT_ID": "att-1", "CSWY_RECORD_THREAD": "th",
    }


def test_bridge_record_from_env_is_none_without_a_run(tmp_path: Path):
    assert tool_calls.BridgeRecord.from_env(tmp_path, {}) is None
    assert tool_calls.BridgeRecord.from_env(tmp_path, {"CSWY_RUN_ID": "r"}) is None


def test_bridge_record_runs_once_across_attempts(tmp_path: Path):
    ran: list[int] = []
    first = tool_calls.BridgeRecord(tmp_path, "run-1", "att-a", "th")
    out, taken = first.call("t", {"x": 1}, lambda: ran.append(1) or {"ok": True, "n": 1})
    assert taken is None and out == {"ok": True, "n": 1}
    # Same attempt: a deliberate repeat runs.
    first.call("t", {"x": 1}, lambda: ran.append(2) or {"ok": True, "n": 2})
    assert ran == [1, 2]
    retry = tool_calls.BridgeRecord(tmp_path, "run-1", "att-b", "th")
    out, taken = retry.call("t", {"x": 1}, lambda: ran.append(3) or {"ok": True})
    assert out is None and taken is not None
    assert taken["result"]["output"] == {"ok": True, "n": 1}
    out, taken = retry.call("t", {"x": 1}, lambda: ran.append(4) or {"ok": True})
    assert taken is not None  # the second earlier call is also matched
    out, taken = retry.call("t", {"x": 1}, lambda: ran.append(5) or {"ok": True})
    assert taken is None  # a third identical call runs
    assert ran == [1, 2, 5]
    rows = conversations.run_tool_rows(tmp_path, "run-1")
    assert [r["kind"] for r in rows].count(tool_calls.CALLED) == 3
    assert [r["kind"] for r in rows].count("tool_result") == 3


def test_bridge_record_writes_a_result_row_when_the_tool_raises(tmp_path: Path):
    rec = tool_calls.BridgeRecord(tmp_path, "run-2", "att-a", "th")

    def boom():
        raise RuntimeError("tool bug")

    with pytest.raises(RuntimeError):
        rec.call("t", {}, boom)
    results = [r for r in conversations.run_tool_rows(tmp_path, "run-2") if r["kind"] == "tool_result"]
    assert results[0]["payload"]["ok"] is False
    assert "tool bug" in results[0]["payload"]["error"]


# ── Pi tool server ──────────────────────────────────────────────────


def _pi(workspace: Path, env: dict[str, str], requests: list[dict]) -> list[dict]:
    proc = subprocess.run(
        [sys.executable, "-m", "switchbay.pi_tool_server", "--workspace", str(workspace)],
        input="".join(json.dumps(r) + "\n" for r in requests),
        capture_output=True, text=True, env={**env, "SWITCHBAY_PACKAGE_TOOLS": ""}, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    return [json.loads(x) for x in proc.stdout.splitlines()]


def test_pi_tool_server_skips_a_call_an_earlier_attempt_made(tmp_path: Path):
    log = tmp_path / "calls.log"
    call = {"id": "1", "tool": "run_command", "input": {"argv": _append_argv(log)}}
    first = _pi(tmp_path, _env("run-pi", "att-1", "th"), [call])
    assert first[0]["outcome"] == "ok", first
    retry = _pi(tmp_path, _env("run-pi", "att-2", "th"), [call])
    assert retry[0]["outcome"] == "skipped"
    assert "not run again" in retry[0]["result"]["text"]
    assert _calls(log) == 1


def test_pi_tool_server_without_a_run_records_nothing(tmp_path: Path):
    log = tmp_path / "calls.log"
    call = {"id": "1", "tool": "run_command", "input": {"argv": _append_argv(log)}}
    _pi(tmp_path, _env(None, None, None), [call])
    _pi(tmp_path, _env(None, None, None), [call])
    assert _calls(log) == 2


# ── MCP server (Grok Build, Claude Code, Codex) ─────────────────────


def _mcp(workspace: Path, env: dict[str, str], argv: list[str]) -> dict:
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "run_command", "arguments": {"argv": argv}}},
    ]
    proc = subprocess.run(
        [sys.executable, "-m", "switchbay.mcp_server"],
        input="".join(json.dumps(m) + "\n" for m in msgs),
        capture_output=True, text=True, timeout=120,
        env={**env, "CSWY_WORKSPACE": str(workspace), "CSWY_ALLOWED_TOOLS": "run_command"},
    )
    replies = [json.loads(x) for x in proc.stdout.splitlines() if x.strip()]
    return next(r for r in replies if r.get("id") == 2)


def test_mcp_server_skips_a_call_an_earlier_attempt_made(tmp_path: Path):
    log = tmp_path / "calls.log"
    first = _mcp(tmp_path, _env("run-mcp", "att-1", "th"), _append_argv(log))
    assert first["result"]["isError"] is False
    retry = _mcp(tmp_path, _env("run-mcp", "att-2", "th"), _append_argv(log))
    text = retry["result"]["content"][0]["text"]
    assert "not run again" in text
    assert _calls(log) == 1
    called = [r for r in conversations.run_tool_rows(tmp_path, "run-mcp") if r["kind"] == tool_calls.CALLED]
    assert len(called) == 1


def test_mcp_server_same_attempt_runs_again(tmp_path: Path):
    log = tmp_path / "calls.log"
    _mcp(tmp_path, _env("run-mcp2", "att-1", "th"), _append_argv(log))
    _mcp(tmp_path, _env("run-mcp2", "att-1", "th"), _append_argv(log))
    assert _calls(log) == 2


def test_mcp_server_outside_a_run_records_nothing(tmp_path: Path):
    log = tmp_path / "calls.log"
    _mcp(tmp_path, _env(None, None, None), _append_argv(log))
    _mcp(tmp_path, _env(None, None, None), _append_argv(log))
    assert _calls(log) == 2
    assert conversations.run_tool_rows(tmp_path, "run-mcp") == []


def test_codex_mcp_table_carries_the_record(tmp_path: Path):
    import tomllib
    from switchbay.llmgateway import openai_codex
    lines = openai_codex.mcp_servers_toml(
        tmp_path, record_env=tool_calls.record_env("run-c", "att-c", "th"),
    )
    env = tomllib.loads("\n".join(lines))["mcp_servers"]["switchbay"]["env"]
    assert env["CSWY_RUN_ID"] == "run-c"
    assert env["CSWY_ATTEMPT_ID"] == "att-c"
    assert env["CSWY_RECORD_THREAD"] == "th"


def test_agent_prompts_tell_the_agent_to_log_headless_runs():
    from switchbay.agents import orchestration, rail_default
    rail = rail_default.SYSTEM_PROMPT
    assert "Retries and other agents' work:" in rail
    assert "append_workspace_log" in rail and "claude -p" in rail
    assert "check its effect" in rail
    execute = orchestration.EXECUTE_SYSTEM
    assert "headless" in execute and "append_workspace_log" in execute
