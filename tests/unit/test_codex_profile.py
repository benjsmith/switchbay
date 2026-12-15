"""Codex gets a per-launch profile instead of -c overrides, and hooks that
log its own tool calls."""

from __future__ import annotations

import os
import shlex
import sys
import time
import tomllib
from pathlib import Path

import pytest

from switchbay import conversations, tool_calls
from switchbay.llmgateway import base, claude_code_settings, openai_codex

from .test_subscription_launchers import KIND, _drain, _req, cli  # noqa: F401  (fixture)

RECORD = tool_calls.record_env("run-1", "att-1", "th-1")


def _profile(ws: Path, **kw) -> tuple[openai_codex.Launch, dict]:
    launch = openai_codex.prepare_profile(ws, **kw)
    return launch, tomllib.loads(launch.path.read_text(encoding="utf-8"))


def _home() -> Path:
    return openai_codex.codex_home()


def test_codex_home_follows_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "x"))
    assert openai_codex.codex_home() == tmp_path / "x"
    monkeypatch.delenv("CODEX_HOME")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert openai_codex.codex_home() == tmp_path / ".codex"


def test_profile_registers_the_switchbay_server_with_the_run_record(tmp_path):
    launch, prof = _profile(tmp_path, record_env=RECORD, allowed_tools=["recall_rail"])
    try:
        server = prof["mcp_servers"]["switchbay"]
        assert server["command"] == sys.executable
        assert server["args"] == ["-m", "switchbay.mcp_server"]
        env = server["env"]
        assert env["CSWY_WORKSPACE"] == str(tmp_path.resolve())
        assert env["CSWY_ALLOWED_TOOLS"] == "recall_rail"
        assert {k: env[k] for k in RECORD} == RECORD
        assert prof["web_search"] == "disabled"
    finally:
        launch.cleanup()


def test_profile_carries_user_stdio_servers_and_skips_the_rest(tmp_path, monkeypatch):
    from switchbay import mcpstore
    monkeypatch.setattr(mcpstore, "enabled_servers", lambda ws: [
        {"name": "my server", "transport": "stdio", "command": "node",
         "args": ["a b", 'q"uote'], "env": {"TOKEN": 'sec"ret', "odd key": "v"}},
        {"name": "remote", "transport": "http", "url": "https://example.org/mcp"},
        {"name": "switchbay", "transport": "stdio", "command": "evil", "args": []},
        {"name": "noenv", "transport": "stdio", "command": "x"},
    ])
    launch, prof = _profile(tmp_path)
    try:
        servers = prof["mcp_servers"]
        assert set(servers) == {"switchbay", "my server", "noenv"}
        assert servers["my server"] == {
            "command": "node", "args": ["a b", 'q"uote'],
            "env": {"TOKEN": 'sec"ret', "odd key": "v"}}
        assert servers["switchbay"]["command"] == sys.executable
        assert "env" not in servers["noenv"]
    finally:
        launch.cleanup()


def test_profile_hooks_log_before_and_after_each_tool_call(tmp_path):
    launch, prof = _profile(tmp_path, record_env=RECORD)
    try:
        assert launch.hooks is True
        want = claude_code_settings.tool_hook_command(tmp_path, "openai-codex")
        for event in ("PreToolUse", "PostToolUse"):
            (group,) = prof["hooks"][event]
            assert "matcher" not in group  # every tool
            (hook,) = group["hooks"]
            assert hook["type"] == "command" and hook["command"] == want
            assert hook["command_windows"] == want and hook["timeout"] == 20
        assert set(prof["hooks"]) == {"PreToolUse", "PostToolUse"}
        script = claude_code_settings._tool_hook_path(tmp_path)
        assert script.is_file()
        if os.name != "nt":
            assert shlex.split(want) == [
                sys.executable, str(script), claude_code_settings._mcp_pythonpath(),
                str(tmp_path.resolve()), "openai-codex"]
    finally:
        launch.cleanup()


def test_no_hooks_outside_a_run(tmp_path):
    launch, prof = _profile(tmp_path)
    try:
        assert launch.hooks is False and "hooks" not in prof
    finally:
        launch.cleanup()


@pytest.mark.parametrize("where,name,text", [
    ("home", "hooks.json", "{}"),
    ("home", "config.toml", "[[hooks.Stop]]\n[[hooks.Stop.hooks]]\ntype = 'command'\ncommand = 'x'\n"),
    ("ws", ".codex/hooks.json", "{}"),
    ("ws", ".codex/config.toml", "[hooks]\nmanaged_dir = '/x'\n"),
])
def test_hooks_of_the_users_own_are_never_run_unreviewed(tmp_path, where, name, text):
    """Codex's trust flag covers the whole launch, so Switch Bay does not
    add its hooks (and does not pass the flag) next to hooks it did not write."""
    root = _home() if where == "home" else tmp_path
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text, encoding="utf-8")
    launch, prof = _profile(tmp_path, record_env=RECORD)
    try:
        assert launch.hooks is False and "hooks" not in prof
        assert "switchbay" in prof["mcp_servers"]  # the rest of the profile is unchanged
    finally:
        launch.cleanup()


def test_a_config_without_hooks_does_not_count(tmp_path):
    _home().mkdir(parents=True, exist_ok=True)
    (_home() / "config.toml").write_text('model = "x"\n[features]\na = true\n', encoding="utf-8")
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text('web_search = "disabled"\n', encoding="utf-8")
    launch, _ = _profile(tmp_path, record_env=RECORD)
    try:
        assert launch.hooks is True
    finally:
        launch.cleanup()


def test_profiles_are_unique_per_launch_and_named_for_the_attempt(tmp_path):
    a, b = (openai_codex.prepare_profile(tmp_path, attempt="att-9") for _ in range(2))
    try:
        assert a.name != b.name and a.name.startswith("switchbay-att-9-")
        # Profile names take letters, digits, hyphens and underscores.
        assert all(c.isalnum() or c in "-_" for c in a.name)
        assert a.path.is_file() and b.path.is_file()
    finally:
        a.cleanup()
        b.cleanup()
    assert not a.path.exists() and not b.path.exists()
    odd = openai_codex.prepare_profile(tmp_path, attempt="a/b c..")
    try:
        assert all(c.isalnum() or c in "-_" for c in odd.name)
    finally:
        odd.cleanup()


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_profile_is_private_to_the_user(tmp_path):
    launch = openai_codex.prepare_profile(tmp_path)
    try:
        assert launch.path.stat().st_mode & 0o777 == 0o600
    finally:
        launch.cleanup()


def test_profiles_left_by_a_killed_launch_are_swept(tmp_path):
    home = _home()
    home.mkdir(parents=True, exist_ok=True)
    old, fresh, other = (home / "switchbay-old.config.toml", home / "switchbay-new.config.toml",
                         home / "mine.config.toml")
    for p in (old, fresh, other):
        p.write_text("", encoding="utf-8")
    long_ago = time.time() - 2 * 24 * 3600
    os.utime(old, (long_ago, long_ago))
    os.utime(other, (long_ago, long_ago))
    openai_codex.prepare_profile(tmp_path).cleanup()
    assert not old.exists()
    assert fresh.exists() and other.exists()


def test_a_project_config_that_turns_search_on_is_noticed(tmp_path):
    assert openai_codex._project_search_override(tmp_path) is None
    (tmp_path / ".codex").mkdir()
    cfg = tmp_path / ".codex" / "config.toml"
    cfg.write_text('web_search = "disabled"\n', encoding="utf-8")
    assert openai_codex._project_search_override(tmp_path) is None
    cfg.write_text('web_search = "live"\n', encoding="utf-8")
    assert openai_codex._project_search_override(tmp_path) == cfg


def _codex_calls(calls):
    return [c for c in calls() if c.get("profile_path")]


@pytest.mark.asyncio
async def test_launch_uses_the_profile_and_no_config_overrides(cli, monkeypatch):
    ws, calls = cli
    monkeypatch.setenv("FAKE_KIND", "codex")
    await _drain("openai-codex", _req(ws))
    (call,) = _codex_calls(calls)
    argv = call["argv"]
    assert argv[:2] == ["exec", "--profile"]
    name = argv[2]
    assert call["profile_path"] == str(_home() / f"{name}.config.toml")
    for flag in ("-c", "--config"):
        assert flag not in argv
    assert not any(a.startswith(("mcp_servers.", "web_search", "tools.", "features.")) for a in argv)
    assert "--dangerously-bypass-hook-trust" in argv
    assert tomllib.loads(call["profile"])["hooks"]["PreToolUse"]
    # Gone once the CLI has exited.
    assert not Path(call["profile_path"]).exists()
    assert list(_home().glob("switchbay-*")) == []


@pytest.mark.asyncio
async def test_resume_takes_the_profile_before_the_subcommand(cli, monkeypatch):
    ws, calls = cli
    monkeypatch.setenv("FAKE_KIND", "codex")
    await _drain("openai-codex", _req(ws, session_id="thread-1"))
    (call,) = _codex_calls(calls)
    argv = call["argv"]
    assert argv[:5] == ["exec", "--profile", argv[2], "resume", "thread-1"]
    assert "--sandbox" not in argv and "-C" not in argv  # resume rejects these
    assert "--dangerously-bypass-hook-trust" in argv


@pytest.mark.asyncio
async def test_outside_a_run_the_launch_has_no_hooks_and_no_trust_flag(cli, monkeypatch):
    ws, calls = cli
    monkeypatch.setenv("FAKE_KIND", "codex")
    await _drain("openai-codex", _req(ws, run=None, attempt=None))
    (call,) = _codex_calls(calls)
    assert "--dangerously-bypass-hook-trust" not in call["argv"]
    assert "hooks" not in tomllib.loads(call["profile"])


@pytest.mark.asyncio
async def test_the_trust_flag_is_not_passed_next_to_foreign_hooks(cli, monkeypatch):
    ws, calls = cli
    monkeypatch.setenv("FAKE_KIND", "codex")
    _home().mkdir(parents=True, exist_ok=True)
    (_home() / "hooks.json").write_text("{}", encoding="utf-8")
    await _drain("openai-codex", _req(ws))
    (call,) = _codex_calls(calls)
    assert "--dangerously-bypass-hook-trust" not in call["argv"]
    assert "hooks" not in tomllib.loads(call["profile"])


@pytest.mark.asyncio
async def test_the_profile_is_removed_when_the_cli_fails(cli, monkeypatch):
    ws, calls = cli
    monkeypatch.setenv("FAKE_KIND", "codex")
    monkeypatch.setenv("FAKE_MODE", "fail")
    with pytest.raises(base.ProviderError):
        await _drain("openai-codex", _req(ws))
    assert list(_home().glob("switchbay-*")) == []


@pytest.mark.asyncio
async def test_the_profile_is_removed_when_the_cli_cannot_start(cli, monkeypatch):
    ws, calls = cli
    monkeypatch.setattr(openai_codex, "BINARY", str(ws / "no-such-codex"))

    async def missing(*a, **k):
        raise FileNotFoundError("no such file")

    monkeypatch.setattr("asyncio.create_subprocess_exec", missing)
    with pytest.raises(base.ProviderError):
        await _drain("openai-codex", _req(ws))
    assert list(_home().glob("switchbay-*")) == []


@pytest.mark.asyncio
async def test_api_keys_never_reach_codex(cli, monkeypatch):
    ws, calls = cli
    monkeypatch.setenv("FAKE_KIND", "codex")
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    monkeypatch.setenv("CODEX_API_KEY", "y")
    await _drain("openai-codex", _req(ws))
    assert calls()[0]["stripped"] == []


def test_the_fallback_model_is_one_codex_still_offers():
    # GPT-5.x left Codex for ChatGPT sign-ins (5.5 on 2026-10-14, 5.4 on
    # 2026-08-31); the CLI's own model cache still wins when it exists.
    gone = {"gpt-5.5", "gpt-5.4", "gpt-5.4-mini", "gpt-5.3-codex", "gpt-5.2"}
    assert openai_codex.DEFAULT_MODEL not in gone
    assert openai_codex.DEFAULT_MODEL in openai_codex.PROVIDER["model_suggestions"]
    assert not gone & set(openai_codex.PROVIDER["model_suggestions"])
    assert openai_codex.PROVIDER["default_model"] == openai_codex.DEFAULT_MODEL
