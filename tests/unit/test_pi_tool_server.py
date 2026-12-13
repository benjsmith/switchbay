"""switchbay.pi_tool_server: request parsing, outcomes, and the stdio loop."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from switchbay import pi_tool_server as srv
from switchbay import tools

SRC = str(Path(srv.__file__).resolve().parents[1])


@pytest.fixture
def fake_tools(monkeypatch):
    def ok(_ws, data):
        return {"ok": True, "echo": data.get("q")}

    def fails(_ws, _data):
        return {"ok": False, "error": "nope"}

    def boom(_ws, _data):
        raise RuntimeError("tool bug")

    def noisy(_ws, _data):
        print("stray print from a tool")
        return "plain text"

    for name, fn in {"t_ok": ok, "t_fail": fails, "t_boom": boom, "t_noisy": noisy}.items():
        monkeypatch.setitem(tools.REGISTRY, name, tools.Tool(name, name, {"type": "object"}, fn))


@pytest.mark.parametrize("line, rid, error", [
    ("not json", "", "not JSON"),
    ("[1]", "", "must be an object"),
    ('{"tool": "x"}', "", "id must be"),
    ('{"id": "1"}', "1", "tool must be"),
    ('{"id": "1", "tool": "x", "input": []}', "1", "input must be"),
])
def test_parse_request_rejects_bad_lines(line, rid, error):
    parsed = srv.parse_request(line)
    assert isinstance(parsed, srv.Response)
    assert parsed.outcome == "bad_request"
    assert parsed.id == rid
    assert error in parsed.error


def test_parse_request_defaults_input():
    assert srv.parse_request('{"id": "1", "tool": "x"}') == srv.Request(id="1", tool="x", input={})


def test_run_call_outcomes(tmp_path: Path, fake_tools):
    def call(tool, allowed=None):
        return srv.run_call(srv.Request(id="1", tool=tool, input={"q": "hi"}), tmp_path, allowed)

    assert call("t_ok") == srv.Response(id="1", outcome="ok", result={"ok": True, "echo": "hi"})
    assert call("t_fail").outcome == "tool_error"
    crashed = call("t_boom")
    assert crashed.outcome == "crashed"
    assert "RuntimeError: tool bug" in crashed.error
    assert call("no_such_tool").outcome == "refused"
    refused = call("t_ok", allowed={"t_fail"})
    assert refused.outcome == "refused"
    assert "allowlist" in refused.error


def test_response_line_shape():
    ok = json.loads(srv.Response(id="2", outcome="ok", result={"a": 1}).to_line())
    assert ok == {"id": "2", "outcome": "ok", "result": {"a": 1}}
    refused = json.loads(srv.Response(id="2", outcome="refused", error="x").to_line())
    assert refused == {"id": "2", "outcome": "refused", "error": "x"}


def test_serve_answers_in_order_and_keeps_tool_prints_off_protocol(tmp_path: Path, fake_tools):
    lines = [
        json.dumps({"id": "1", "tool": "t_noisy"}),
        "",
        "garbage",
        json.dumps({"id": "3", "tool": "t_ok", "input": {"q": "z"}}),
    ]
    out = io.StringIO()
    assert srv.serve(io.StringIO("\n".join(lines) + "\n"), out, tmp_path, None) == 0
    replies = [json.loads(x) for x in out.getvalue().splitlines()]
    assert [r["outcome"] for r in replies] == ["ok", "bad_request", "ok"]
    assert replies[0]["result"] == {"text": "plain text"}
    assert replies[2]["result"] == {"ok": True, "echo": "z"}


def _spawn(workspace: Path, allow: str) -> subprocess.Popen[str]:
    env = {**os.environ, "PYTHONPATH": SRC, "SWITCHBAY_PACKAGE_TOOLS": allow}
    return subprocess.Popen(
        [sys.executable, "-m", "switchbay.pi_tool_server", "--workspace", str(workspace)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env,
    )


def test_process_serves_real_tools_and_honours_allowlist(tmp_path: Path):
    (tmp_path / "wiki").mkdir()
    (tmp_path / "wiki" / "attention.md").write_text("# Attention\n\nScaled dot product.\n", encoding="utf-8")
    proc = _spawn(tmp_path, "search_wiki,list_wiki_pages")
    requests = [
        {"id": "1", "tool": "list_wiki_pages", "input": {}},
        {"id": "2", "tool": "search_wiki", "input": {"query": "attention"}},
        {"id": "3", "tool": "ce_wiki_commit", "input": {"message": "x"}},
    ]
    stdout, stderr = proc.communicate("".join(json.dumps(r) + "\n" for r in requests), timeout=120)
    assert proc.returncode == 0, stderr
    replies = [json.loads(x) for x in stdout.splitlines()]
    assert [r["id"] for r in replies] == ["1", "2", "3"]
    assert replies[0]["outcome"] == "ok"
    assert "attention" in json.dumps(replies[1]["result"]).lower()
    assert replies[2]["outcome"] == "refused"


def test_process_rejects_missing_workspace(tmp_path: Path):
    proc = _spawn(tmp_path / "missing", "")
    _out, err = proc.communicate("", timeout=60)
    assert proc.returncode == 2
    assert "not a directory" in err
