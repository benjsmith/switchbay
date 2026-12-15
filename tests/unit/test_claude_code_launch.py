"""Claude Code: permission hook dialect, allowlist, denied tools, defaults,
spawn environment."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from switchbay.llmgateway import base, claude_code, claude_code_settings as ccs

from .test_permission_deny_reason import _serve
from .test_subscription_launchers import KIND, _drain, _req, cli  # noqa: F401  (fixture)

CLAUDE = {"tool_name": "Bash", "tool_input": {"command": "ls"}, "session_id": "s", "cwd": "/w"}
GROK = {"toolName": "run_terminal_command", "toolInput": {"command": "ls"}, "sessionId": "s"}


def _hook(tmp_path, payload, reply=None, port=1):
    script = tmp_path / "hook.py"
    script.write_text(ccs._PERMISSION_HOOK_BODY, encoding="utf-8")
    srv = _serve(reply) if reply is not None else None
    try:
        return subprocess.run(
            [sys.executable, str(script), str(srv.server_address[1] if srv else port)],
            input=json.dumps(payload), capture_output=True, text=True, timeout=30,
        )
    finally:
        if srv:
            srv.shutdown()


def test_claude_approval_is_a_permission_decision(tmp_path):
    out = _hook(tmp_path, CLAUDE, {"decision": "approve"})
    assert out.returncode == 0
    reply = json.loads(out.stdout)
    assert "decision" not in reply  # the top-level form is deprecated
    decided = reply["hookSpecificOutput"]
    assert decided["hookEventName"] == "PreToolUse"
    assert decided["permissionDecision"] == "allow"
    assert decided["permissionDecisionReason"]


def test_claude_denial_is_a_permission_decision_and_exit_code_2(tmp_path):
    out = _hook(tmp_path, CLAUDE, {"decision": "deny", "reason": "not this one"})
    assert out.returncode == 2
    assert out.stderr.strip() == "not this one"
    reply = json.loads(out.stdout)
    assert "decision" not in reply
    assert reply["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert reply["hookSpecificOutput"]["permissionDecisionReason"] == "not this one"


def test_claude_denial_without_a_reason_still_says_why(tmp_path):
    out = _hook(tmp_path, CLAUDE, {"decision": "deny"})
    assert out.returncode == 2
    assert out.stderr.strip() == "denied by switchbay rail"
    assert json.loads(out.stdout)["hookSpecificOutput"]["permissionDecisionReason"] == "denied by switchbay rail"


def test_claude_muted_source_falls_through_with_an_empty_reply(tmp_path):
    out = _hook(tmp_path, CLAUDE, {"decision": "skip"})
    assert out.returncode == 0 and json.loads(out.stdout) == {}


def test_claude_protected_web_tool_with_no_daemon_is_denied_with_exit_code_2(tmp_path):
    out = _hook(tmp_path, {**CLAUDE, "tool_name": "WebFetch"})
    assert out.returncode == 2
    assert json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_grok_keeps_its_own_dialect(tmp_path):
    """Grok reads {"decision": "allow"|"deny"} and never an exit code 2."""
    ok = _hook(tmp_path, GROK, {"decision": "approve"})
    assert ok.returncode == 0 and json.loads(ok.stdout) == {"decision": "allow"}
    no = _hook(tmp_path, GROK, {"decision": "deny", "reason": "r"})
    assert no.returncode == 0 and json.loads(no.stdout) == {"decision": "deny", "reason": "r"}
    down = _hook(tmp_path, GROK)  # daemon unreachable: a silent hook would allow
    assert down.returncode == 0 and json.loads(down.stdout)["decision"] == "deny"


def test_settings_log_each_tool_call_after_it_ran(tmp_path):
    hooks = ccs.build_settings(tmp_path, 8765)["hooks"]
    assert set(hooks) == {"PreToolUse", "PostToolUse", "PostToolUseFailure"}
    want = ccs.tool_hook_command(tmp_path, "claude-code")
    for event in ("PostToolUse", "PostToolUseFailure"):
        (group,) = hooks[event]
        assert group["matcher"] == "*"
        (hook,) = group["hooks"]
        assert hook["type"] == "command" and hook["command"] == want
    # The permission hook is still the one that decides.
    (pre,) = hooks["PreToolUse"][0]["hooks"]
    assert "permission-hook.py" in pre["command"] and pre["command"].endswith(" 8765")


def test_hook_commands_survive_a_path_with_spaces(tmp_path):
    ws = tmp_path / "my workspace"
    ws.mkdir()
    hooks = ccs.build_settings(ws, 8765)["hooks"]
    pre = hooks["PreToolUse"][0]["hooks"][0]["command"]
    post = hooks["PostToolUse"][0]["hooks"][0]["command"]
    if os.name != "nt":
        assert shlex.split(pre)[1] == str(ccs._permission_hook_path(ws))
        assert shlex.split(post)[1] == str(ccs._tool_hook_path(ws))
        assert shlex.split(post)[3] == str(ws.resolve())
    else:
        assert subprocess.list2cmdline([sys.executable, str(ccs._tool_hook_path(ws))]) in post


def test_writing_the_settings_writes_both_hook_scripts(tmp_path):
    path = ccs.write(tmp_path, 8765)
    assert json.loads(path.read_text(encoding="utf-8"))["hooks"]["PostToolUse"]
    assert ccs._permission_hook_path(tmp_path).is_file()
    assert ccs._tool_hook_path(tmp_path).is_file()


_BASH_RULE = re.compile(r"^Bash\((.*)\)$")


def test_no_allow_rule_has_a_colon_in_the_middle():
    """In a Bash rule only a trailing ":*" is a wildcard; a colon anywhere
    else is a literal character, so the rule can never match."""
    for rule in ccs._BASH_ALLOW:
        m = _BASH_RULE.match(rule)
        assert m, rule
        body = m.group(1)
        body = body[:-2] if body.endswith(":*") else body
        assert ":" not in body, rule


@pytest.mark.parametrize("prog", ["awk", "xargs", "sed"])
def test_programs_that_run_other_programs_are_not_prefix_allowed(prog):
    # awk (system()), xargs and sed (e, w) turn a prefix rule into
    # "run anything". Claude Code's own read-only analysis, and the
    # rule for each command xargs runs, still cover the safe uses.
    assert not [r for r in ccs._BASH_ALLOW if r.startswith(f"Bash({prog}")]
    assert not [r for r in ccs.build_settings(Path("/w"), 1)["permissions"]["allow"]
                if r.startswith(f"Bash({prog}")]


def test_the_read_only_allowlist_keeps_its_plain_readers():
    for rule in ("Bash(ls:*)", "Bash(cat:*)", "Bash(grep:*)", "Bash(jq:*)", "Bash(git status*)"):
        assert rule in ccs._BASH_ALLOW


def test_sub_agents_are_denied_under_both_names():
    names = claude_code.DISALLOWED_TOOL_NAMES
    assert "Agent" in names and "Task" in names
    req = base.ChatRequest(messages=[])
    assert {"Agent", "Task"} <= set(claude_code.disallowed_tools_for(req).split(","))
    off = claude_code.disallowed_tools_for(base.ChatRequest(messages=[], no_tools=True)).split(",")
    assert {"Agent", "Task"} <= set(off)


def test_default_model_is_the_alias():
    assert claude_code.DEFAULT_MODEL == "sonnet"
    assert claude_code.PROVIDER["default_model"] == "sonnet"
    assert "sonnet" in claude_code.PROVIDER["model_suggestions"]


@pytest.mark.asyncio
async def test_api_keys_and_cloud_switches_never_reach_claude(cli, monkeypatch):
    ws, calls = cli
    monkeypatch.setenv("FAKE_KIND", "claude")
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK",
              "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY"):
        monkeypatch.setenv(k, "1")
    await _drain("claude-code", _req(ws))
    (call,) = calls()
    assert call["stripped"] == []
    assert "--bare" not in call["argv"]  # --bare would skip the hooks and settings


@pytest.mark.asyncio
async def test_launch_points_claude_at_the_hooked_settings(cli, monkeypatch):
    ws, calls = cli
    monkeypatch.setenv("FAKE_KIND", "claude")
    await _drain("claude-code", _req(ws))
    argv = calls()[0]["argv"]
    disallowed = argv[argv.index("--disallowed-tools") + 1].split(",")
    assert "Agent" in disallowed and "Task" in disallowed
    settings = json.loads(open(argv[argv.index("--settings") + 1], encoding="utf-8").read())
    assert "PostToolUseFailure" in settings["hooks"]
