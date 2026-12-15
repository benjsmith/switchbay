"""A denied tool call reaches the agent with the reason it was denied."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from switchbay import permissions
from switchbay.llmgateway import claude_code_settings as ccs


def _rec(tmp_path: Path) -> permissions.PendingRequest:
    return permissions.register(
        workspace=tmp_path, provider="grok-build", tool="write",
        tool_input={"file_path": "/tmp/x.json"}, run_id=None,
        thread_id="t1", origin=None, origin_path=None,
    )


def test_user_reason_is_kept_and_worded_for_the_agent(tmp_path):
    rec = _rec(tmp_path)
    out = permissions.resolve(
        rec.req_id, decision="deny", remember=False,
        reason="  write the report with create_report,\n not to /tmp ",
    )
    assert out is rec
    assert rec.reason == "write the report with create_report, not to /tmp"
    assert permissions.deny_reason_for_agent(rec, "deny") == (
        "denied by the user: write the report with create_report, not to /tmp"
    )


def test_deny_without_a_reason_still_says_who_denied_it(tmp_path):
    rec = _rec(tmp_path)
    permissions.resolve(rec.req_id, decision="deny", remember=False)
    assert permissions.deny_reason_for_agent(rec, "deny") == (
        "denied by the user in the Switch Bay rail"
    )


def test_approve_has_no_reason(tmp_path):
    rec = _rec(tmp_path)
    permissions.resolve(rec.req_id, decision="approve", remember=False, reason="ignored")
    assert permissions.deny_reason_for_agent(rec, "approve") == ""


def test_reason_is_clipped(tmp_path):
    rec = _rec(tmp_path)
    permissions.resolve(rec.req_id, decision="deny", remember=False, reason="x" * 1000)
    assert len(rec.reason) == 300


@pytest.mark.asyncio
async def test_timeout_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(permissions, "REQUEST_TIMEOUT_S", 0.01)
    rec = _rec(tmp_path)
    assert await permissions.await_decision(rec) == "deny"
    assert permissions.deny_reason_for_agent(rec, "deny").startswith("no answer in the Switch Bay rail")


def _serve(reply: dict) -> HTTPServer:
    class H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            data = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.mark.parametrize("dialect,payload", [
    ("grok", {"toolName": "write", "toolInput": {"file_path": "/tmp/x"}, "sessionId": "s"}),
    ("claude", {"tool_name": "Write", "tool_input": {"file_path": "/tmp/x"}, "session_id": "s"}),
])
@pytest.mark.parametrize("reason", [
    "denied by the user: save it with create_report instead",
    "web egress denied by workspace policy",
])
def test_hook_passes_the_daemon_reason_to_the_cli(tmp_path, dialect, payload, reason):
    hook = tmp_path / "hook.py"
    hook.write_text(ccs._PERMISSION_HOOK_BODY, encoding="utf-8")
    srv = _serve({"decision": "deny", "reason": reason})
    try:
        out = subprocess.run(
            [sys.executable, str(hook), str(srv.server_address[1])],
            input=json.dumps(payload), capture_output=True, text=True, timeout=30,
        )
    finally:
        srv.shutdown()
    verdict = json.loads(out.stdout)
    if dialect == "grok":
        assert verdict["decision"] == "deny"
        assert verdict["reason"] == reason
    else:
        # Claude Code: hookSpecificOutput, plus exit code 2 and the
        # reason on stderr for a CLI that does not read the JSON.
        decided = verdict["hookSpecificOutput"]
        assert decided["hookEventName"] == "PreToolUse"
        assert decided["permissionDecision"] == "deny"
        assert decided["permissionDecisionReason"] == reason
        assert out.returncode == 2
        assert reason in out.stderr


def test_hook_falls_back_to_a_generic_reason(tmp_path):
    hook = tmp_path / "hook.py"
    hook.write_text(ccs._PERMISSION_HOOK_BODY, encoding="utf-8")
    srv = _serve({"decision": "deny"})
    try:
        out = subprocess.run(
            [sys.executable, str(hook), str(srv.server_address[1])],
            input=json.dumps({"toolName": "write", "toolInput": {}}),
            capture_output=True, text=True, timeout=30,
        )
    finally:
        srv.shutdown()
    assert json.loads(out.stdout) == {"decision": "deny", "reason": "denied by switchbay rail"}



def test_registry_path_returns_the_daemon_reason(tmp_path, monkeypatch):
    srv = _serve({"decision": "deny", "reason": "denied by the user: not this site"})
    monkeypatch.setenv("CSWY_DAEMON_PORT", str(srv.server_address[1]))
    try:
        got = permissions.request_protected_sync_with_reason(
            tmp_path, "web_fetch", {"url": "https://example.org"}, timeout=10,
        )
    finally:
        srv.shutdown()
    assert got == ("deny", "denied by the user: not this site")
    assert permissions.request_protected_sync is not None


def test_registry_path_approve_has_no_reason(tmp_path, monkeypatch):
    srv = _serve({"decision": "approve"})
    monkeypatch.setenv("CSWY_DAEMON_PORT", str(srv.server_address[1]))
    try:
        got = permissions.request_protected_sync_with_reason(tmp_path, "web_fetch", {}, timeout=10)
        plain = permissions.request_protected_sync(tmp_path, "web_fetch", {}, timeout=10)
    finally:
        srv.shutdown()
    assert got == ("approve", "")
    assert plain == "approve"


def test_registry_path_unreachable_daemon_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("CSWY_DAEMON_PORT", "9")
    decision, why = permissions.request_protected_sync_with_reason(tmp_path, "web_fetch", {}, timeout=2)
    assert decision == "deny"
    assert "unreachable" in why


def test_claude_code_no_tools_disallows_native_tools():
    from switchbay.llmgateway import base, claude_code
    off = claude_code.disallowed_tools_for(base.ChatRequest(messages=[], no_tools=True)).split(",")
    on = claude_code.disallowed_tools_for(base.ChatRequest(messages=[])).split(",")
    for n in ("Edit", "Write", "Bash", "WebFetch", "WebSearch"):
        assert n in off
    assert "Bash" not in on


@pytest.mark.asyncio
async def test_claude_code_no_tools_spawn_has_no_mcp_config(tmp_path, monkeypatch):
    from switchbay.llmgateway import base, claude_code
    seen = {}
    monkeypatch.setattr(claude_code, "has_key", lambda: True)
    monkeypatch.setattr(claude_code, "_verify_workspace", lambda raw: tmp_path)

    async def fake_exec(*argv, **kw):
        seen["argv"] = list(argv)
        raise RuntimeError("stop after spawn")

    monkeypatch.setattr(claude_code.asyncio, "create_subprocess_exec", fake_exec)
    req = base.ChatRequest(messages=[{"role": "user", "content": "x"}],
                           workspace=str(tmp_path), no_tools=True)
    with pytest.raises(Exception):
        [e async for e in claude_code.chat_stream(req)]
    argv = seen["argv"]
    assert "--mcp-config" not in argv
    assert "--strict-mcp-config" in argv
