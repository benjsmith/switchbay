"""Every subscription CLI launcher: the run and attempt ids reach Switch
Bay's tool bridge, each launch and its outcome is logged, and a retry is
told what the earlier launches did. Real child processes (a stand-in CLI
script), real workspace database."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import tomllib
from pathlib import Path

import pytest

from switchbay import conversations
from switchbay.llmgateway import (
    PROVIDERS, base, claude_code, cli_record, grok_build, muse_code, openai_codex,
)

FAKE = r'''#!PYTHON
import json, os, sys, time
argv = sys.argv[1:]
rec = {"argv": argv, "env": {k: v for k, v in os.environ.items() if k.startswith("CSWY_")}}
if "--mcp-config" in argv:
    with open(argv[argv.index("--mcp-config") + 1]) as f:
        rec["mcp_config"] = json.load(f)
rec["stripped"] = sorted(k for k in (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "OPENAI_API_KEY",
    "CODEX_API_KEY") if k in os.environ)
if "--profile" in argv:
    # The profile exists while the CLI runs and is gone afterwards.
    ph = os.path.join(os.environ["CODEX_HOME"], argv[argv.index("--profile") + 1] + ".config.toml")
    rec["profile_path"] = ph
    with open(ph, encoding="utf-8") as f:
        rec["profile"] = f.read()
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps(rec) + "\n")
mode = os.environ.get("FAKE_MODE", "ok")
kind = os.environ["FAKE_KIND"]
if mode == "fail":
    sys.stderr.write("boom\n")
    sys.exit(3)
text = {
    "grok": {"type": "text", "data": "ok"},
    "claude": {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}},
    "codex": {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}},
    "muse": {"type": "message", "text": "ok"},
}[kind]
print(json.dumps(text), flush=True)
if mode == "hang":
    time.sleep(30)
end = {
    "grok": {"type": "end", "stopReason": "EndTurn"},
    "claude": {"type": "result", "stop_reason": "end_turn"},
    "codex": {"type": "turn.completed", "usage": {}},
    "muse": {"type": "result", "stop_reason": "end_turn"},
}[kind]
print(json.dumps(end), flush=True)
'''

LAUNCHERS = ["grok-build", "claude-code", "openai-codex", "muse-code"]
KIND = {"grok-build": "grok", "claude-code": "claude", "openai-codex": "codex", "muse-code": "muse"}


def test_every_subscription_cli_launcher_is_covered():
    """A new CLI launcher in llmgateway must be added here and to cli_record."""
    cli = {pid for pid, mod in PROVIDERS.items()
           if mod.PROVIDER.get("category") == "subscription" and hasattr(mod, "_chat_stream")}
    assert cli == set(LAUNCHERS)
    assert set(cli_record.LABELS) == set(LAUNCHERS)
    # GitHub Copilot is a subscription too, but over HTTP: its tool calls
    # run in Switch Bay's own loop and are recorded there.
    assert not hasattr(PROVIDERS["github_copilot"], "_chat_stream")


@pytest.fixture
def cli(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.jsonl"
    script = bindir / "fake_cli.py"
    script.write_text(FAKE.replace("PYTHON", sys.executable), encoding="utf-8")
    for name in ("grok", "claude", "codex", "muse"):
        p = bindir / name
        p.write_text(FAKE.replace("PYTHON", sys.executable), encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IXUSR)

    # Start the stand-in through the Python interpreter, so it also runs
    # where #! scripts cannot be executed (Windows). The provider still
    # starts a real child process with the argv and env it built.
    real_exec = asyncio.create_subprocess_exec

    async def exec_fake(program, *args, **kwargs):
        if Path(str(program)).name in ("grok", "claude", "codex", "muse"):
            return await real_exec(sys.executable, str(script), *args, **kwargs)
        return await real_exec(program, *args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", exec_fake)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("CSWY_RUN_ID", "stale-run")  # never inherited
    monkeypatch.setenv("CSWY_ATTEMPT_ID", "stale-attempt")

    monkeypatch.setattr(grok_build, "grok_binary", lambda: str(bindir / "grok"))
    monkeypatch.setattr(grok_build, "_verify_workspace", lambda raw: ws)

    async def _mcp(workspace, *, allowed_tools=None):
        return "switchbay"

    monkeypatch.setattr(grok_build, "_ensure_mcp", _mcp)
    monkeypatch.setattr(grok_build, "_ensure_hooks_ok", lambda workspace, port: True)
    monkeypatch.setattr(grok_build.ce_toolscope, "all_rules", lambda workspace: [])
    monkeypatch.setattr(claude_code, "has_key", lambda: True)
    monkeypatch.setattr(claude_code, "_verify_workspace", lambda raw: ws)
    monkeypatch.setattr(openai_codex, "has_key", lambda: True)
    monkeypatch.setattr(openai_codex, "BINARY", str(bindir / "codex"))
    monkeypatch.setattr(openai_codex, "_verify_workspace", lambda raw: ws)
    monkeypatch.setattr(muse_code, "muse_binary", lambda: str(bindir / "muse"))
    monkeypatch.setattr(muse_code, "has_key", lambda: True)
    monkeypatch.setattr(muse_code, "_verify_workspace", lambda raw: ws)

    def calls() -> list[dict]:
        if not log.is_file():
            return []
        return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]

    return ws, calls


def _req(ws: Path, run: str | None = "run-1", attempt: str | None = "att-1", **kw) -> base.ChatRequest:
    return base.ChatRequest(
        messages=[{"role": "user", "content": "SECRET-TASK-TEXT"}], workspace=str(ws),
        system="RULES-TEXT", run_id=run, attempt_id=attempt,
        record_thread="th-1" if run else None, **kw,
    )


async def _drain(provider: str, req: base.ChatRequest) -> list:
    return [ev async for ev in PROVIDERS[provider].chat_stream(req)]


def _rows(ws: Path, run: str = "run-1") -> list[dict]:
    return conversations.run_cli_rows(ws, run)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", LAUNCHERS)
async def test_launch_and_outcome_are_logged(cli, monkeypatch, provider):
    ws, calls = cli
    monkeypatch.setenv("FAKE_KIND", KIND[provider])
    events = await _drain(provider, _req(ws))
    assert any(isinstance(e, base.DoneChunk) for e in events)
    rows = _rows(ws)
    assert [r["kind"] for r in rows] == [cli_record.INVOKED, cli_record.ENDED]
    invoked, ended = rows[0]["payload"], rows[1]["payload"]
    assert invoked["provider"] == provider and invoked["attempt"] == "att-1"
    command = " ".join(invoked["command"])
    assert "<prompt>" in command
    assert "SECRET-TASK-TEXT" not in command and "RULES-TEXT" not in command
    assert ended["outcome"] == "finished" and ended["returncode"] == 0
    assert len(calls()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", LAUNCHERS)
async def test_a_failed_launch_is_logged_with_its_exit_code(cli, monkeypatch, provider):
    ws, _ = cli
    monkeypatch.setenv("FAKE_KIND", KIND[provider])
    monkeypatch.setenv("FAKE_MODE", "fail")
    with pytest.raises(base.ProviderError):
        await _drain(provider, _req(ws))
    ended = _rows(ws)[-1]["payload"]
    assert ended["outcome"] == "failed" and ended["returncode"] == 3
    assert "boom" in ended["detail"] or "3" in ended["detail"]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", LAUNCHERS)
async def test_a_launch_stopped_midway_is_logged_as_stopped(cli, monkeypatch, provider):
    ws, _ = cli
    monkeypatch.setenv("FAKE_KIND", KIND[provider])
    monkeypatch.setenv("FAKE_MODE", "hang")
    stream = PROVIDERS[provider].chat_stream(_req(ws))
    async for ev in stream:
        if isinstance(ev, base.TextChunk):
            break
    await stream.aclose()
    ended = _rows(ws)[-1]
    assert ended["kind"] == cli_record.ENDED
    assert ended["payload"]["outcome"] == "stopped"


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", LAUNCHERS)
async def test_a_retry_is_told_what_earlier_launches_did(cli, monkeypatch, provider):
    ws, calls = cli
    monkeypatch.setenv("FAKE_KIND", KIND[provider])
    monkeypatch.setenv("FAKE_MODE", "fail")
    with pytest.raises(base.ProviderError):
        await _drain(provider, _req(ws, attempt="att-1"))
    monkeypatch.setenv("FAKE_MODE", "ok")
    await _drain(provider, _req(ws, attempt="att-2"))
    first, retry = calls()
    first_text = "\n".join(first["argv"])
    retry_text = "\n".join(retry["argv"])
    assert "Earlier attempts of this run" not in first_text
    assert "Earlier attempts of this run" in retry_text
    assert "Outcome: failed (exit code 3)" in retry_text
    assert "check the workspace for its effect" in retry_text
    # The note quotes the earlier command line, not the earlier prompt.
    assert retry_text.count("SECRET-TASK-TEXT") == 1
    if provider in cli_record.BRIDGED:
        assert "Switch Bay tools those attempts called were recorded" in retry_text
    else:
        assert "Switch Bay tools" not in retry_text


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", LAUNCHERS)
async def test_a_launch_cut_off_with_switchbay_has_no_recorded_end(cli, monkeypatch, provider):
    ws, calls = cli
    monkeypatch.setenv("FAKE_KIND", KIND[provider])
    inv = cli_record.Invocation(provider, ws, "run-1", "att-1", "th-1")
    await inv.started([provider, "-p", "x"], prompt="x")  # Switch Bay died here
    await _drain(provider, _req(ws, attempt="att-2"))
    assert "no recorded end" in "\n".join(calls()[-1]["argv"])


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", LAUNCHERS)
async def test_outside_a_run_nothing_is_logged(cli, monkeypatch, provider):
    ws, calls = cli
    monkeypatch.setenv("FAKE_KIND", KIND[provider])
    await _drain(provider, _req(ws, run=None, attempt=None))
    assert _rows(ws) == [] and conversations.run_cli_rows(ws, "stale-run") == []
    assert calls()[0]["env"].get("CSWY_RUN_ID") is None
    assert calls()[0]["env"].get("CSWY_ATTEMPT_ID") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", LAUNCHERS)
async def test_run_and_attempt_ids_reach_the_tool_bridge(cli, monkeypatch, provider):
    ws, calls = cli
    monkeypatch.setenv("FAKE_KIND", KIND[provider])
    await _drain(provider, _req(ws, run="run-7", attempt="att-3"))
    call = calls()[0]
    want = {"CSWY_RUN_ID": "run-7", "CSWY_ATTEMPT_ID": "att-3", "CSWY_RECORD_THREAD": "th-1"}
    if provider == "grok-build":
        # Grok passes its environment on to the MCP server it starts.
        assert {k: call["env"].get(k) for k in want} == want
    elif provider == "claude-code":
        # In the MCP config itself, so it does not depend on Claude
        # passing its environment on. The per-attempt file is removed after.
        spec_env = call["mcp_config"]["mcpServers"]["switchbay"]["env"]
        assert {k: spec_env.get(k) for k in want} == want
        assert {k: call["env"].get(k) for k in want} == want
        argv = call["argv"]
        assert not Path(argv[argv.index("--mcp-config") + 1]).exists()
    elif provider == "openai-codex":
        spec_env = tomllib.loads(call["profile"])["mcp_servers"]["switchbay"]["env"]
        assert {k: spec_env.get(k) for k in want} == want
        assert {k: call["env"].get(k) for k in want} == want
        assert not Path(call["profile_path"]).exists()
    else:
        # Muse Code has no MCP support, so no Switch Bay tools to record.
        # A stale id from Switch Bay's own environment is not passed on.
        assert muse_code.PROVIDER.get("category") == "subscription"
        assert call["env"].get("CSWY_RUN_ID") is None


@pytest.mark.asyncio
async def test_codex_resume_fallback_logs_both_launches(cli, monkeypatch):
    ws, calls = cli
    monkeypatch.setenv("FAKE_KIND", "codex")
    real = openai_codex._stream_codex
    seen: list[str | None] = []

    async def stream(req, workspace, resume_id, inv=None):
        seen.append(resume_id)
        if resume_id:
            if inv is not None:
                await inv.started(["codex", "exec", "resume", resume_id], prompt=None)
            raise base.ProviderError("thread/resume: no rollout found", code="server")
        async for ev in real(req, workspace, resume_id, inv):
            yield ev

    monkeypatch.setattr(openai_codex, "_stream_codex", stream)
    await _drain("openai-codex", _req(ws, session_id="thread-x"))
    assert seen == ["thread-x", None]
    rows = _rows(ws)
    assert [r["kind"] for r in rows] == [
        cli_record.INVOKED, cli_record.ENDED, cli_record.INVOKED, cli_record.ENDED]
    assert rows[1]["payload"]["detail"] == "replaced by a fresh launch"
    assert rows[3]["payload"]["outcome"] == "finished"


def test_command_text_hides_prompt_and_shortens_long_arguments():
    out = cli_record.command_text(
        ["grok", "-p", "do the task", "--rules", "be careful", "x" * 400],
        {"<prompt>": "do the task", "<instructions>": "be careful"},
    )
    assert out[:5] == ["grok", "-p", "<prompt>", "--rules", "<instructions>"]
    assert out[5].endswith("…(400 chars)") and len(out[5]) < 330


def test_agent_guidance_names_every_headless_launcher():
    from switchbay.agents import orchestration, rail_default
    for text in (rail_default.SYSTEM_PROMPT, orchestration.EXECUTE_SYSTEM):
        for cmd in ("grok -p", "claude -p", "codex exec", "muse exec", "cursor-agent -p"):
            assert cmd in text, cmd
    assert "logs\n    the launch and how it ended" in rail_default.SYSTEM_PROMPT
    assert "earlier launches" in orchestration.EXECUTE_SYSTEM


@pytest.mark.asyncio
async def test_reaping_a_cli_that_closed_its_output_keeps_its_exit_code():
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import sys; print('done'); sys.exit(5)",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    assert proc.stdout is not None
    async for _ in proc.stdout:
        pass
    await base.reap_cli_process(proc)
    assert proc.returncode == 5
