"""ce_wave: wave start record, finish check, and the commit identity fallback."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from switchbay import ce_host, ce_wave


@pytest.fixture
def no_git_identity(tmp_path: Path, monkeypatch):
    """A machine with no global or system git identity, like the bench box."""
    home = tmp_path / "home"
    home.mkdir()
    empty = home / "gitconfig"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME",
                 "GIT_COMMITTER_EMAIL", "EMAIL"):
        monkeypatch.delenv(name, raising=False)


def _workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    wiki = ws / "wiki"
    wiki.mkdir(parents=True)
    (wiki / "a.md").write_text("# a\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(wiki), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(wiki), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(wiki), "-c", "user.name=t", "-c", "user.email=t@x",
                    "commit", "-qm", "base"], check=True)
    return ws


def test_finish_before_prime_is_not_started(tmp_path: Path):
    ws = _workspace(tmp_path)
    assert ce_wave.check_finish(ws) == ce_wave.NotStarted(kind="not_started")
    assert ce_wave.finish_tool(ws, {})["ok"] is False


def test_damaged_start_record_is_not_started(tmp_path: Path):
    ws = _workspace(tmp_path)
    ce_wave.record_start(ws)
    (ws / ce_wave.START_FILE).write_text("{torn", encoding="utf-8")
    assert ce_wave.check_finish(ws).kind == "not_started"


def test_no_commit_and_uncommitted_are_not_finished(tmp_path: Path):
    ws = _workspace(tmp_path)
    start = ce_wave.record_start(ws)
    assert start
    assert ce_wave.check_finish(ws) == ce_wave.NoCommit(kind="no_commit", head=start)
    (ws / "wiki" / "b.md").write_text("# b\n", encoding="utf-8")
    state = ce_wave.check_finish(ws)
    assert state == ce_wave.Uncommitted(kind="uncommitted", files=("b.md",))
    out = ce_wave.finish_tool(ws, {})
    assert out["ok"] is False and out["uncommitted"] == ["b.md"]
    assert "ce_wiki_commit" in out["error"]


def test_commit_without_git_identity_then_finish(tmp_path: Path, no_git_identity):
    """The L1 failure: git had no identity, so ce_wiki_commit failed and
    the wave never committed. The fallback identity lets it commit."""
    ws = _workspace(tmp_path)
    wiki = ws / "wiki"
    assert ce_wave.identity_args(wiki) != ()
    ce_wave.record_start(ws)
    (wiki / "b.md").write_text("# b\n", encoding="utf-8")
    out = ce_host.wiki_commit(ws, {"message": "curate: add b"})
    assert out["ok"] is True and out["committed"] is True
    assert out["sha"] == ce_wave.head(wiki)
    author = subprocess.run(["git", "-C", str(wiki), "log", "-1", "--format=%an <%ae>"],
                            capture_output=True, text=True, check=True).stdout.strip()
    assert author == f"{ce_wave.FALLBACK_NAME} <{ce_wave.FALLBACK_EMAIL}>"
    state = ce_wave.check_finish(ws)
    assert isinstance(state, ce_wave.Committed) and state.commits == 1
    assert ce_wave.finish_tool(ws, {})["ok"] is True


def test_configured_identity_is_kept(tmp_path: Path):
    ws = _workspace(tmp_path)
    wiki = ws / "wiki"
    subprocess.run(["git", "-C", str(wiki), "config", "user.name", "Ben"], check=True)
    subprocess.run(["git", "-C", str(wiki), "config", "user.email", "ben@example.com"], check=True)
    assert ce_wave.identity_args(wiki) == ()


def test_nothing_to_commit_is_reported_not_failed(tmp_path: Path):
    ws = _workspace(tmp_path)
    out = ce_host.wiki_commit(ws, {"message": "curate: nothing"})
    assert out == {"ok": True, "committed": False, "note": "nothing to commit"}


def test_repo_with_no_commits_counts_all_commits(tmp_path: Path):
    ws = tmp_path / "ws"
    wiki = ws / "wiki"
    wiki.mkdir(parents=True)
    subprocess.run(["git", "-C", str(wiki), "init", "-q"], check=True)
    assert ce_wave.record_start(ws) == ""
    (wiki / "a.md").write_text("# a\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(wiki), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(wiki), "-c", "user.name=t", "-c", "user.email=t@x",
                    "commit", "-qm", "first"], check=True)
    state = ce_wave.check_finish(ws)
    assert isinstance(state, ce_wave.Committed) and state.commits == 1
