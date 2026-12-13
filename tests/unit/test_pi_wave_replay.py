"""Offline replay of a Pi CURATE wave through the real tool server.

No model and no API key: a scripted call sequence stands in for Pi and
goes through pi_tool_server.serve() with the real ce_wave_prime,
ce_wiki_commit and ce_wave_finish. Only the curiosity-engine scripts
(scan, planner, score gate, scrub) are faked, since they are an
upstream dependency. The script replays what went wrong on L1 with Pi
on grok-4.7: writes aimed at /tmp and wiki/.git/config, a commit on a
machine with no git identity, and a finish claimed before the commit.
"""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from switchbay import ce_host, ce_tools, tools
from switchbay import pi_tool_server as srv


@pytest.fixture
def wave_ws(tmp_path: Path, monkeypatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    (home / "gitconfig").write_text("", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME",
                 "GIT_COMMITTER_EMAIL", "EMAIL", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(name, raising=False)
    ws = (tmp_path / "ws").resolve()
    wiki = ws / "wiki" / "concepts"
    wiki.mkdir(parents=True)
    (wiki / "attention.md").write_text("---\ntitle: Attention\n---\nbody\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(ws / "wiki"), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(ws / "wiki"), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(ws / "wiki"), "-c", "user.name=t", "-c", "user.email=t@x",
                    "commit", "-qm", "base"], check=True)

    def ce_ok(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"ok": True}

    def planner(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"ok": True, "mode": "create", "reason": "bounded queues empty"}

    def score_diff(workspace: Path, payload: dict[str, Any]) -> dict[str, Any]:
        page = workspace / str(payload["page"])
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(str(payload["new_text"]), encoding="utf-8")
        return {"ok": True, "accepted": True}

    monkeypatch.setattr(ce_host, "evolve_guard", ce_ok)
    monkeypatch.setattr(ce_tools, "_ce_scan", ce_ok)
    monkeypatch.setattr(ce_tools, "_ce_epoch_summary", ce_ok)
    monkeypatch.setattr(ce_tools, "_ce_planner", planner)
    for name, fn in {"ce_score_diff": score_diff, "ce_scrub_check": ce_ok}.items():
        spec = tools.REGISTRY[name]
        monkeypatch.setitem(tools.REGISTRY, name,
                            tools.Tool(spec.name, spec.description, spec.input_schema, fn))
    return ws


def replay(ws: Path, calls: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    lines = "".join(json.dumps({"id": str(i), "tool": t, "input": p}) + "\n"
                    for i, (t, p) in enumerate(calls, 1))
    out = io.StringIO()
    assert srv.serve(io.StringIO(lines), out, ws, None) == 0
    return [json.loads(line) for line in out.getvalue().splitlines()]


def outcomes(rows: list[dict[str, Any]]) -> list[str]:
    return [r["outcome"] for r in rows]


NEW_PAGE = "---\ntitle: Scaling\n---\nA page.\n"


def test_l1_failure_modes_are_refused_and_the_wave_commits(wave_ws: Path):
    rows = replay(wave_ws, [
        ("ce_wave_prime", {}),
        ("read_wiki_page", {"page": "wiki/concepts/attention.md"}),
        ("ce_score_diff", {"page": "wiki/analyses/scaling.md", "new_text_file": "/tmp/scaling.md"}),
        ("ce_score_diff", {"page": "wiki/.git/config", "new_text": "[user]\n\tname = x\n"}),
        ("ce_run", {"script": "sweep.py", "args": '["--out", "/tmp/x.json"]'}),
        ("ce_score_diff", {"page": "wiki/analyses/scaling.md", "new_text": NEW_PAGE, "new_page": True}),
        ("ce_scrub_check", {"path": "wiki/analyses/scaling.md"}),
        ("ce_wave_finish", {}),
        ("ce_wiki_commit", {"message": "curate: add scaling analysis"}),
        ("ce_wave_finish", {}),
    ])
    assert outcomes(rows) == [
        "ok", "ok", "refused", "refused", "refused", "ok", "ok",
        "tool_error", "ok", "ok",
    ]
    assert "Do not retry" in rows[2]["error"]
    assert rows[7]["result"]["uncommitted"] == ["analyses/scaling.md"]
    assert rows[8]["result"]["committed"] is True
    assert rows[9]["result"] == {"ok": True, "committed": True, "commits": 1,
                                 "head": rows[8]["result"]["sha"],
                                 "note": "Wave committed. Report the pages you changed."}
    assert not (wave_ws / "wiki" / ".git" / "config").read_text().count("name = x")
    log = subprocess.run(["git", "-C", str(wave_ws / "wiki"), "log", "--format=%s"],
                         capture_output=True, text=True, check=True).stdout.split("\n")
    assert log[0] == "curate: add scaling analysis"


def test_a_claimed_commit_without_one_does_not_finish(wave_ws: Path):
    rows = replay(wave_ws, [
        ("ce_wave_prime", {}),
        ("read_wiki_page", {"page": "wiki/concepts/attention.md"}),
        ("ce_wave_finish", {}),
    ])
    assert outcomes(rows) == ["ok", "ok", "tool_error"]
    assert "no wiki commit since ce_wave_prime" in rows[2]["result"]["error"]


def test_a_second_wave_needs_its_own_commit(wave_ws: Path):
    first = replay(wave_ws, [
        ("ce_wave_prime", {}),
        ("ce_score_diff", {"page": "wiki/analyses/scaling.md", "new_text": NEW_PAGE}),
        ("ce_wiki_commit", {"message": "curate: one"}),
        ("ce_wave_finish", {}),
    ])
    assert outcomes(first)[-1] == "ok"
    second = replay(wave_ws, [("ce_wave_prime", {}), ("ce_wave_finish", {})])
    assert outcomes(second) == ["ok", "tool_error"]
