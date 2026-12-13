"""pi_scope: tool inputs that leave the workspace are refused before they run."""

from __future__ import annotations

from pathlib import Path

import pytest

from switchbay.pi_scope import out_of_scope


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    (tmp_path / "wiki" / ".git").mkdir(parents=True)
    return tmp_path.resolve()


@pytest.mark.parametrize("tool,payload", [
    ("ce_score_diff", {"page": "wiki/concepts/a.md", "new_text": "x"}),
    ("ce_score_diff", {"page": "Attention"}),
    ("ce_evolve_guard", {"verb": "snapshot", "path": ".curator/.guard.snapshot"}),
    ("read_source", {"path": "vault/raw/a.pdf"}),
    ("ce_run", {"script": "lint_scores.py", "args": '["--wiki", "wiki", "--top", "5"]'}),
    ("ce_run", {"script": "graph.py", "args": "rebuild wiki"}),
    ("search_wiki", {"query": "/tmp is a word here"}),
])
def test_in_scope_inputs_pass(ws: Path, tool: str, payload: dict):
    assert out_of_scope(tool, payload, ws) is None


@pytest.mark.parametrize("tool,payload,needle", [
    ("ce_score_diff", {"page": "wiki/a.md", "new_text_file": "/tmp/page.md"}, "outside the workspace"),
    ("ce_score_diff", {"page": "../elsewhere/a.md"}, "outside the workspace"),
    ("ce_score_diff", {"page": "wiki/.git/config", "new_text": "[user]"}, "inside a git directory"),
    ("ce_sweep", {"verb": "x", "json_file": "~/notes.json"}, "outside the workspace"),
    ("ce_run", {"script": "x.py", "args": '["--out", "/tmp/x"]'}, "ce_run argument"),
    ("ce_run", {"script": "x.py", "args": "--config=wiki/.git/config"}, "inside a git directory"),
    ("ce_run", {"script": "x.py", "args": ["../../etc/passwd"]}, "outside the workspace"),
])
def test_out_of_scope_inputs_are_refused(ws: Path, tool: str, payload: dict, needle: str):
    reason = out_of_scope(tool, payload, ws)
    assert reason is not None and needle in reason
    assert "Do not retry" in reason


def test_absolute_path_inside_workspace_passes(ws: Path):
    assert out_of_scope("read_source", {"path": str(ws / "vault" / "a.md")}, ws) is None
