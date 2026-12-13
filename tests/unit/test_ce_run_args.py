"""ce_run argument parsing: JSON array strings, and the forms Pi used on L1."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from switchbay import cebridge, ce_tools, tools


@pytest.mark.parametrize("raw, expected", [
    # Run 1 of the v0.27.0 validation: each of these exited 2 before the
    # array form was parsed, because the string was split on spaces.
    ('["kv cache", "--limit", "15"]', ["kv cache", "--limit", "15"]),
    ('["kv cache","--limit","8","--text"]', ["kv cache", "--limit", "8", "--text"]),
    ('["--count"]', ["--count"]),
    ('["recommend-analysis","wiki","--title","KV cache serving memory"]',
     ["recommend-analysis", "wiki", "--title", "KV cache serving memory"]),
    ('  ["a b", 3]  ', ["a b", "3"]),
    # Plain strings still split on spaces.
    ("recommend-analysis wiki --title KV-cache", ["recommend-analysis", "wiki", "--title", "KV-cache"]),
    ("--count", ["--count"]),
    # Not a usable array: handled as a plain string, as before.
    ("[not json", ["[not", "json"]),
    ('[{"a": 1}]', ['[{"a":', "1}]"]),
    ("[]", []),
])
def test_safe_args_string_forms(raw: str, expected: list[str]):
    assert ce_tools._safe_args(raw) == (expected, None)


def test_safe_args_list_and_none():
    assert ce_tools._safe_args(["a b", "c"]) == (["a b", "c"], None)
    assert ce_tools._safe_args(None) == ([], None)
    assert ce_tools._safe_args(7)[1] is not None


def test_metacharacters_are_refused_inside_an_array_element():
    args, err = ce_tools._safe_args('["recommend-analysis","--title","KV cache; Mamba"]')
    assert args == [] and err is not None and "shell metacharacters" in err


def test_ce_run_passes_the_array_elements_to_the_script(tmp_path: Path, monkeypatch):
    seen: list[list[str]] = []

    def fake_run(script: str, args: list[str] | None = None, **_kw: Any) -> dict[str, Any]:
        seen.append(list(args or []))
        return {"result": []}

    monkeypatch.setattr(cebridge, "run_script", fake_run)
    out = tools.execute("ce_run", tmp_path, {"script": "vault_search.py",
                                             "args": json.dumps(["kv cache", "--limit", "8"])})
    assert out == {"result": []}
    assert seen == [["kv cache", "--limit", "8"]]
