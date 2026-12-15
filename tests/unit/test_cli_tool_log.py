"""The tools Claude Code and Codex run themselves are logged through
hooks (cli_tool_hook), and a retry is told about them."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from switchbay import cli_tool_hook, conversations, tool_calls
from switchbay.llmgateway import base, claude_code_settings, cli_record

from .test_subscription_launchers import KIND, _drain, _req, cli  # noqa: F401  (fixture)

ENV = tool_calls.record_env("run-1", "att-1", "th-1")


def _event(hook: str, name: str = "Bash", tid: str = "t1", **kw) -> dict:
    return {"hook_event_name": hook, "tool_name": name, "tool_use_id": tid,
            "tool_input": {"command": "echo hi"}, **kw}


def test_nothing_is_logged_outside_a_run():
    assert cli_tool_hook.row_for("claude-code", _event("PostToolUse"), {}) is None
    partial = {tool_calls.RUN_ENV: "run-1"}
    assert cli_tool_hook.row_for("claude-code", _event("PostToolUse"), partial) is None


@pytest.mark.parametrize("hook", ["SessionStart", "Stop", "UserPromptSubmit", ""])
def test_only_tool_events_are_logged(hook):
    assert cli_tool_hook.row_for("openai-codex", _event(hook), ENV) is None
    assert cli_tool_hook.row_for("openai-codex", {"hook_event_name": "PreToolUse"}, ENV) is None


@pytest.mark.parametrize("name,logged", [
    ("mcp__switchbay__recall_rail", False),
    ("mcp__switchbay_1a2b3c4d__recall_rail", False),
    ("mcp__filesystem__read_file", True),
    ("Bash", True),
    ("apply_patch", True),
])
def test_switchbay_bridge_tools_are_left_to_the_bridge(name, logged):
    row = cli_tool_hook.row_for("claude-code", _event("PostToolUse", name), ENV)
    assert (row is not None) is logged


def test_pre_tool_use_row_records_the_call_before_it_runs():
    row = cli_tool_hook.row_for("openai-codex", _event("PreToolUse"), ENV)
    assert row["kind"] == cli_tool_hook.CALLED
    assert (row["thread"], row["run"], row["ref"]) == ("th-1", "run-1", "t1")
    p = row["payload"]
    assert p["name"] == "Bash" and p["tool_use_id"] == "t1" and p["attempt"] == "att-1"
    assert p["input"] == {"command": "echo hi"} and p["provider"] == "openai-codex"
    assert "failed" not in p


@pytest.mark.parametrize("provider,hook,response,failed", [
    # Claude Code runs PostToolUse for a success and PostToolUseFailure for a failure.
    ("claude-code", "PostToolUse", {"stdout": "hi"}, False),
    ("claude-code", "PostToolUseFailure", None, True),
    ("claude-code", "PostToolUse", {"is_error": True}, True),
    # Codex runs PostToolUse for non-zero exits too: only a reported code says.
    ("openai-codex", "PostToolUse", "hi\n", None),
    ("openai-codex", "PostToolUse", {"exit_code": 2}, True),
    ("openai-codex", "PostToolUse", {"exit_code": 0}, False),
])
def test_post_tool_use_row_records_the_outcome(provider, hook, response, failed):
    extra = {"error": "Exit code 3"} if hook == "PostToolUseFailure" else {"tool_response": response}
    row = cli_tool_hook.row_for(provider, _event(hook, **extra), ENV)
    assert row["kind"] == cli_tool_hook.RESULT
    assert row["payload"]["failed"] is failed
    if hook == "PostToolUseFailure":
        assert row["payload"]["output"] == "Exit code 3"


def test_long_inputs_and_outputs_are_cut():
    big = "x" * 5000
    ev = _event("PostToolUse", tool_response=big)
    ev["tool_input"] = {"command": big, "nested": [big]}
    p = cli_tool_hook.row_for("claude-code", ev, ENV)["payload"]
    assert len(p["input"]["command"]) < 1100 and "5000 chars" in p["input"]["command"]
    assert "5000 chars" in p["input"]["nested"][0]
    assert len(p["output"]) < 700 and "5000 chars" in p["output"]


def test_main_writes_the_row_and_never_raises(tmp_path: Path):
    cli_tool_hook.main("claude-code", str(tmp_path), json.dumps(_event("PostToolUse")), ENV)
    rows = conversations.run_cli_tool_rows(tmp_path, "run-1")
    assert [r["kind"] for r in rows] == [cli_tool_hook.RESULT]
    assert rows[0]["ref_id"] == "t1" and rows[0]["payload"]["hide_from_rail"] is True
    # None of these may raise: a hook must not break the tool call.
    for junk in ("", "not json", "[]", "null", '{"hook_event_name": 3}'):
        cli_tool_hook.main("claude-code", str(tmp_path), junk, ENV)
    cli_tool_hook.main("claude-code", str(tmp_path / "missing" / "dir"), json.dumps(_event("PostToolUse")), ENV)
    assert len(conversations.run_cli_tool_rows(tmp_path, "run-1")) == 1


def _run_script(ws: Path, provider: str, stdin: str, env: dict) -> subprocess.CompletedProcess:
    script = claude_code_settings.write_tool_hook(ws)
    return subprocess.run(
        [sys.executable, str(script), claude_code_settings._mcp_pythonpath(), str(ws), provider],
        input=stdin, capture_output=True, text=True, timeout=60,
        env={**os.environ, **env},
    )


def test_generated_script_logs_from_a_foreign_process(tmp_path: Path):
    done = _run_script(tmp_path, "claude-code", json.dumps(_event("PostToolUse")), ENV)
    assert done.returncode == 0 and done.stdout == ""
    assert len(conversations.run_cli_tool_rows(tmp_path, "run-1")) == 1


def test_generated_script_exits_zero_on_any_failure(tmp_path: Path):
    assert _run_script(tmp_path, "claude-code", "garbage", ENV).returncode == 0
    assert _run_script(tmp_path, "claude-code", json.dumps(_event("PostToolUse")), {}).returncode == 0
    assert conversations.run_cli_tool_rows(tmp_path, "run-1") == []


def _log(ws: Path, attempt: str, provider: str, calls: list[tuple]) -> None:
    env = tool_calls.record_env("run-1", attempt, "th-1")
    for tid, name, cmd, hook in calls:
        pre = {"hook_event_name": "PreToolUse", "tool_name": name, "tool_use_id": tid,
               "tool_input": {"command": cmd}}
        cli_tool_hook.main(provider, str(ws), json.dumps(pre), env)
        if hook:
            post = {**pre, "hook_event_name": hook}
            if hook == "PostToolUseFailure":
                post["error"] = "boom"
            else:
                post["tool_response"] = {"stdout": "ok"}
            cli_tool_hook.main(provider, str(ws), json.dumps(post), env)


def test_earlier_calls_pair_results_and_leave_out_the_current_attempt(tmp_path: Path):
    _log(tmp_path, "att-1", "claude-code", [
        ("a", "Bash", "make", "PostToolUse"),
        ("b", "Bash", "deploy", "PostToolUseFailure"),
        ("c", "Bash", "slow", None),
    ])
    _log(tmp_path, "att-2", "claude-code", [("d", "Bash", "mine", "PostToolUse")])
    got = cli_tool_hook.earlier_calls(tmp_path, "run-1", "att-2")
    assert [(c["input"]["command"], c["outcome"]) for c in got] == [
        ("make", "done"), ("deploy", "failed"), ("slow", None)]


def test_retry_note_lists_the_earlier_calls_without_promising_to_skip_them():
    launches = [{"provider": "claude-code", "command": ["claude", "-p", "<prompt>"], "at": 0, "end": None}]
    calls = [
        {"name": "Bash", "input": {"command": "make  build"}, "outcome": "done"},
        {"name": "Bash", "input": {"command": "deploy"}, "outcome": "failed"},
        {"name": "Edit", "input": {"file_path": "/w/a.md", "old_string": "x"}, "outcome": None},
        {"name": "Bash", "input": {"command": "ls"}, "outcome": "returned"},
    ]
    text = cli_record.retry_note("claude-code", launches, calls)
    assert "- Bash make build — done" in text
    assert "- Bash deploy — failed" in text
    assert "- Edit /w/a.md — no result logged: cut off or not seen" in text
    assert "- Bash ls — returned (outcome not reported)" in text
    assert "not skipped if you make them again" in text
    assert "web searches the agent ran itself are not in it" in text
    assert "was not recorded" not in text


def test_retry_note_caps_the_list_and_says_when_nothing_was_logged():
    launches = [{"provider": "openai-codex", "command": ["codex"], "at": 0, "end": None}]
    calls = [{"name": "Bash", "input": {"command": f"step {i}"}, "outcome": "done"} for i in range(30)]
    text = cli_record.retry_note("openai-codex", launches, calls)
    assert "(10 earlier calls not shown)" in text
    assert "step 9 " not in text and "step 10 " in text and "step 29 " in text
    assert "No calls of their own tools were logged." in cli_record.retry_note("openai-codex", launches, [])


@pytest.mark.parametrize("provider", ["grok-build", "muse-code"])
def test_retry_note_for_the_other_clis_still_says_their_tools_are_not_recorded(provider):
    launches = [{"provider": provider, "command": ["x"], "at": 0, "end": None}]
    text = cli_record.retry_note(provider, launches, [{"name": "Bash", "input": {}, "outcome": "done"}])
    assert "was not recorded" in text and "- Bash" not in text


def test_hooked_providers_are_the_ones_with_a_hook_script():
    assert cli_record.HOOK_LOGGED == {"claude-code", "openai-codex"}
    assert cli_record.HOOK_LOGGED <= cli_record.BRIDGED


@pytest.mark.asyncio
@pytest.mark.parametrize("provider,outcome", [
    ("claude-code", "done"),
    ("openai-codex", "returned (outcome not reported)"),
])
async def test_a_retry_launch_is_told_what_the_earlier_launch_ran(cli, monkeypatch, provider, outcome):
    ws, calls = cli
    monkeypatch.setenv("FAKE_KIND", KIND[provider])
    inv = cli_record.Invocation(provider, ws, "run-1", "att-1", "th-1")
    await inv.started([provider, "-p", "x"], prompt="x")
    _log(ws, "att-1", provider, [("a", "Bash", "make-the-thing", "PostToolUse")])
    await _drain(provider, _req(ws, attempt="att-2"))
    sent = "\n".join(calls()[-1]["argv"])
    assert f"Bash make-the-thing — {outcome}" in sent
