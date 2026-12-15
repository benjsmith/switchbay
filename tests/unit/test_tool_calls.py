"""Tool-call key: a later attempt of a run does not run a tool again."""

from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

import pytest

from switchbay import conversations, tool_calls


def _ledger(ws: Path, run_id: str = "run-1", attempt: str | None = None) -> tool_calls.Ledger:
    return tool_calls.Ledger(ws, run_id, attempt or tool_calls.new_attempt())


def test_key_ignores_input_key_order():
    a = tool_calls.call_key("r", "t", {"a": 1, "b": [1, 2]})
    b = tool_calls.call_key("r", "t", {"b": [1, 2], "a": 1})
    assert a == b
    assert a != tool_calls.call_key("r2", "t", {"a": 1, "b": [1, 2]})
    assert a != tool_calls.call_key("r", "t2", {"a": 1, "b": [1, 2]})
    assert a != tool_calls.call_key("r", "t", {"a": 2, "b": [1, 2]})


def test_earlier_attempt_matches_and_returns_recorded_result(tmp_path: Path):
    first = _ledger(tmp_path)
    assert first.take("run_command", {"argv": ["x"]}) is None
    first.record("th", "run_command", {"argv": ["x"]}, "toolu_a")
    conversations.append_event(
        tmp_path, "th", "tool_result", "ok", actor="run_command", ref_id="toolu_a",
        run_id="run-1", payload={"ok": True, "output": {"exit": 0}},
    )
    second = _ledger(tmp_path)
    taken = second.take("run_command", {"argv": ["x"]})
    assert taken is not None
    assert taken["ref_id"] == "toolu_a"
    assert taken["result"]["output"] == {"exit": 0}
    assert '"exit": 0' in tool_calls.skipped_content("run_command", taken)
    # Used once: the same call again in this attempt runs.
    assert second.take("run_command", {"argv": ["x"]}) is None


def test_same_attempt_never_matches(tmp_path: Path):
    led = _ledger(tmp_path, attempt="att-same")
    led.record("th", "run_command", {"argv": ["x"]}, "toolu_a")
    again = _ledger(tmp_path, attempt="att-same")
    assert again.take("run_command", {"argv": ["x"]}) is None


def test_other_run_never_matches(tmp_path: Path):
    _ledger(tmp_path, run_id="run-1").record("th", "run_command", {"argv": ["x"]}, "toolu_a")
    assert _ledger(tmp_path, run_id="run-2").take("run_command", {"argv": ["x"]}) is None


def test_called_without_result_is_still_skipped(tmp_path: Path):
    _ledger(tmp_path).record("th", "run_command", {"argv": ["x"]}, "toolu_a")
    taken = _ledger(tmp_path).take("run_command", {"argv": ["x"]})
    assert taken is not None and taken["result"] is None
    assert "not recorded" in tool_calls.skipped_content("run_command", taken)


def test_two_earlier_calls_skip_two_then_run(tmp_path: Path):
    first = _ledger(tmp_path)
    first.record("th", "t", {}, "toolu_a")
    first.record("th", "t", {}, "toolu_b")
    second = _ledger(tmp_path)
    assert second.take("t", {})["ref_id"] == "toolu_a"
    assert second.take("t", {})["ref_id"] == "toolu_b"
    assert second.take("t", {}) is None


class _RetryProvider:
    """Asks for one run_command call, then fails or answers. Each call
    issues a new tool-use id, as a real provider does."""

    PROVIDER = {"default_model": "fake"}

    def __init__(self, pid: str, fail: bool, argv: list[str]) -> None:
        self.ID = pid
        self.LABEL = pid
        self.fail = fail
        self.argv = argv

    def has_key(self) -> bool:
        return True

    async def chat_stream(self, req):
        from switchbay import llmgateway
        from switchbay.llmgateway import base

        last = req.messages[-1].get("content") if req.messages else ""
        answered = isinstance(last, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in last
        )
        if not answered:
            yield base.ToolUseChunk(
                id=f"toolu_{uuid.uuid4().hex[:16]}", name="run_command",
                input={"argv": self.argv},
            )
            yield base.DoneChunk(stop_reason="tool_use", input_tokens=1, output_tokens=1)
        elif self.fail:
            raise llmgateway.ProviderError("injected timeout", code="timeout", retryable=True)
        else:
            yield base.TextChunk(text="done")
            yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)


@pytest.mark.asyncio
async def test_provider_retry_keeps_run_id_and_does_not_rerun_tool(tmp_path: Path, monkeypatch):
    from switchbay import daemon, llmgateway
    from switchbay.httpapi.reports_http import handle_provider_retry_decide

    ws = tmp_path / "ws"
    ws.mkdir()
    argv = [sys.executable, "-c", "open('calls.log', 'a').write('CALL\\n')"]
    providers = {
        "openai": _RetryProvider("openai", True, argv),
        "anthropic": _RetryProvider("anthropic", False, argv),
    }
    monkeypatch.setattr(llmgateway, "PROVIDERS", providers)
    monkeypatch.setattr(llmgateway, "get", lambda pid=None, *_a, **_k: providers[pid or "openai"])
    app = daemon.build_app(ws)

    class Req:
        def __init__(self, body):
            self.app = app
            self._body = body

        async def json(self):
            return self._body

    run_id = "run-retry"
    await daemon._dispatch_chat(
        app, None, "append", run_id=run_id,
        workspace_override=ws, provider_override="openai",
    )
    offers = dict(app.get("provider_retries") or {})
    assert len(offers) == 1
    rid, rec = next(iter(offers.items()))
    assert rec["run_id"] == run_id
    await handle_provider_retry_decide(Req({"id": rid, "provider": "anthropic"}))
    tasks = [
        t for t in asyncio.all_tasks()
        if t is not asyncio.current_task() and "_dispatch_chat" in repr(t.get_coro())
    ]
    await asyncio.wait(tasks, timeout=20)
    assert (ws / "calls.log").read_text().splitlines() == ["CALL"]
    called = [
        r for r in conversations.run_tool_rows(ws, run_id) if r["kind"] == tool_calls.CALLED
    ]
    assert len(called) == 1


class _BridgeProvider:
    """A CLI-style provider: it runs the tool itself through Switchbay's
    MCP bridge (a real `switchbay.mcp_server` process spawned with the
    env the request carries) and reports a final answer, as Grok Build
    does. The first instance fails after its tool call."""

    PROVIDER = {"default_model": "fake"}

    def __init__(self, pid: str, fail: bool, argv: list[str], seen: list) -> None:
        self.ID = pid
        self.LABEL = pid
        self.fail = fail
        self.argv = argv
        self.seen = seen

    def has_key(self) -> bool:
        return True

    async def chat_stream(self, req):
        import json
        import os
        import subprocess

        from switchbay import llmgateway
        from switchbay.llmgateway import base

        self.seen.append((req.run_id, req.attempt_id, req.record_thread))
        if req.run_id is None:
            yield base.TextChunk(text="title")
            yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)
            return
        env = {k: v for k, v in os.environ.items() if not k.startswith("CSWY_")}
        env.update(tool_calls.record_env(req.run_id, req.attempt_id, req.record_thread))
        env["CSWY_WORKSPACE"] = str(req.workspace)
        env["CSWY_ALLOWED_TOOLS"] = "run_command"
        env["PYTHONPATH"] = str(Path(tool_calls.__file__).resolve().parents[1])
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "run_command", "arguments": {"argv": self.argv}}},
        ]
        proc = await asyncio.to_thread(
            subprocess.run, [sys.executable, "-m", "switchbay.mcp_server"],
            input="".join(json.dumps(m) + "\n" for m in msgs),
            capture_output=True, text=True, env=env, timeout=120,
        )
        assert proc.returncode == 0, proc.stderr
        if self.fail:
            raise llmgateway.ProviderError("injected timeout", code="timeout", retryable=True)
        yield base.TextChunk(text="done")
        yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)


@pytest.mark.asyncio
async def test_provider_retry_through_the_mcp_bridge_does_not_rerun_tool(tmp_path: Path, monkeypatch):
    from switchbay import daemon, llmgateway
    from switchbay.httpapi.reports_http import handle_provider_retry_decide

    ws = tmp_path / "ws"
    ws.mkdir()
    argv = [sys.executable, "-c", "open('calls.log', 'a').write('CALL\\n')"]
    seen: list = []
    providers = {
        "openai": _BridgeProvider("openai", True, argv, seen),
        "anthropic": _BridgeProvider("anthropic", False, argv, seen),
    }
    monkeypatch.setattr(llmgateway, "PROVIDERS", providers)
    monkeypatch.setattr(llmgateway, "get", lambda pid=None, *_a, **_k: providers[pid or "openai"])
    app = daemon.build_app(ws)

    class Req:
        def __init__(self, body):
            self.app = app
            self._body = body

        async def json(self):
            return self._body

    run_id = "run-bridge-retry"
    await daemon._dispatch_chat(
        app, None, "append", run_id=run_id,
        workspace_override=ws, provider_override="openai",
    )
    offers = dict(app.get("provider_retries") or {})
    rid, rec = next(iter(offers.items()))
    assert rec["run_id"] == run_id
    await handle_provider_retry_decide(Req({"id": rid, "provider": "anthropic"}))
    tasks = [
        t for t in asyncio.all_tasks()
        if t is not asyncio.current_task() and "_dispatch_chat" in repr(t.get_coro())
    ]
    await asyncio.wait(tasks, timeout=60)
    # Side calls (thread naming) carry no run; the chat turns do.
    turns = [s for s in seen if s[0] is not None]
    assert len(turns) == 2
    assert turns[0][0] == turns[1][0] == run_id
    assert turns[0][1] and turns[1][1] and turns[0][1] != turns[1][1]
    assert (ws / "calls.log").read_text().splitlines() == ["CALL"]
    called = [
        r for r in conversations.run_tool_rows(ws, run_id) if r["kind"] == tool_calls.CALLED
    ]
    assert len(called) == 1
