"""Workspace web policy: default off, per-call, never blanket."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from switchbay import permissions, web_policy
from switchbay.llmgateway import openai_codex


def test_default_off(tmp_path: Path):
    assert web_policy.is_enabled(tmp_path) is False
    assert web_policy.effective_enabled(tmp_path) is False


def test_toggle_persists_per_workspace(tmp_path: Path):
    web_policy.save(tmp_path, enabled=True)
    assert web_policy.is_enabled(tmp_path) is True
    other = tmp_path / "other"
    other.mkdir()
    assert web_policy.is_enabled(other) is False


def test_protected_never_pre_approved_even_with_mcp_wildcard(tmp_path: Path):
    permissions.add_pattern(tmp_path, "mcp__switchbay__*")
    permissions.add_pattern(tmp_path, "WebSearch(*)")
    permissions.add_pattern(tmp_path, "_codex:web-search")
    for tool, payload in (
        ("WebSearch", {"query": "q"}),
        ("web_search", {"query": "q"}),
        ("research_search", {"query": "q"}),
        ("mcp__switchbay__research_fetch", {"url": "https://example.edu/x"}),
    ):
        pat = permissions.pattern_for(tool, payload)
        assert permissions.is_protected_egress(tool)
        assert not permissions.is_pre_approved(
            tmp_path, pat, tool=tool, tool_input=payload,
        )


def test_add_pattern_ignores_protected(tmp_path: Path):
    before = permissions.list_allowed(tmp_path)
    permissions.add_pattern(tmp_path, "_codex:web-search")
    permissions.add_pattern(tmp_path, "WebSearch(*)")
    permissions.add_pattern(tmp_path, "Bash(npm test*)")
    after = permissions.list_allowed(tmp_path)
    assert "_codex:web-search" not in after
    assert "WebSearch(*)" not in after
    assert "Bash(npm test*)" in after
    assert set(before).issubset(set(after))


def test_resolve_ignores_remember_for_protected(tmp_path: Path):
    rec = permissions.register(
        workspace=tmp_path, provider="claude-code", tool="WebSearch",
        tool_input={"query": "qwen"}, run_id=None,
    )
    out = permissions.resolve(
        rec.req_id, decision="approve", remember=True,
        pattern="WebSearch(*)", session=True,
    )
    assert out is not None
    assert out.remember is False
    assert "WebSearch(*)" not in permissions.list_allowed(tmp_path)
    session = permissions._SESSION_ALLOW.get(str(tmp_path), set())
    assert "WebSearch(*)" not in session


def test_codex_native_search_always_disabled(tmp_path: Path):
    permissions.add_pattern(tmp_path, "_codex:web-search")
    assert openai_codex.web_search_toml() == ['web_search = "disabled"']
    launch = openai_codex.prepare_profile(tmp_path)
    try:
        text = launch.path.read_text(encoding="utf-8")
    finally:
        launch.cleanup()
    assert tomllib.loads(text)["web_search"] == "disabled"
    assert "live" not in text


def test_codex_profile_beats_preexisting_live(tmp_path: Path, monkeypatch):
    """The profile layer sits above the user's config.toml, so a
    `web_search = "live"` there cannot win. The profile must also be
    the only place the setting comes from: `-c` overrides are
    deprecated in Codex and limited to legacy keys."""
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "config.toml").write_text('web_search = "live"\n', encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(home))
    launch = openai_codex.prepare_profile(tmp_path)
    try:
        assert launch.path.parent == home
        assert launch.path.name == f"{launch.name}.config.toml"
        profile = tomllib.loads(launch.path.read_text(encoding="utf-8"))
        base = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    finally:
        launch.cleanup()
    assert base["web_search"] == "live" and profile["web_search"] == "disabled"
    assert not launch.path.exists()

def test_block_reason_when_off(tmp_path: Path):
    reason = permissions.web_egress_block_reason(
        tmp_path, "research_search", {"query": "x"},
    )
    assert reason is not None
    web_policy.save(tmp_path, enabled=True)
    assert permissions.web_egress_block_reason(
        tmp_path, "research_search", {"query": "x"},
    ) is None
