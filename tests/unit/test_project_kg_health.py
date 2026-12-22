"""Project KG health: watermark, debounce, immutable pages, Current State."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from switchbay import project_kg_health as kgh
from switchbay.project_kg_health_pages import (
    claim_matches_line,
    extract_claims,
    split_page,
    write_bytes_atomic,
)
import switchbay.daemon as daemon


CLAIM = "The preview is served from the daemon origin."
UPDATED = "The default preview is served from `http://<ws>.localhost:8769/`."
UPDATED_AGAIN = "The default preview is served from the isolated preview origin."
DAEMON_CLAIM = "The daemon returns JSON over HTTP on port 8765."


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["GIT_AUTHOR_NAME"] = "Test"
    env["GIT_AUTHOR_EMAIL"] = "test@example.com"
    env["GIT_COMMITTER_NAME"] = "Test"
    env["GIT_COMMITTER_EMAIL"] = "test@example.com"
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=check,
        env=env,
    )


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "README.md").write_text(CLAIM + "\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial preview claim")


def _commit_file(repo: Path, rel: str, text: str, message: str) -> str:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    _git(repo, "add", rel)
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _workspace(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    ws = tmp_path / "ws"
    ws.mkdir()
    _init_repo(repo)
    kgh.configure_workspace(ws, repo=repo, branch="main")
    kgh.add_page(ws, "preview.md", f"# Preview\n\n{CLAIM}\n")
    kgh.observe_branch(ws)
    return ws, repo


@pytest.fixture(autouse=True)
def _reset_clock():
    kgh.set_clock(None)
    kgh.set_utcnow(None)
    yield
    kgh.set_clock(None)
    kgh.set_utcnow(None)


def test_store_lives_outside_the_code_repo(tmp_path):
    repo = tmp_path / "coding"
    _init_repo(repo)
    kgh.configure_workspace(repo, branch="main")
    kgh.add_page(repo, "preview.md", f"# Preview\n\n{CLAIM}\n")
    store = kgh.store_dir(repo)
    assert store.is_dir()
    assert repo.resolve() not in store.resolve().parents and store.resolve() != repo.resolve()
    assert not str(store.resolve()).startswith(str(repo.resolve()) + os.sep)
    assert _git(repo, "status", "--porcelain").stdout == ""
    assert not (repo / ".workbench" / "project-kg").exists()


def test_first_observe_records_internal_watermark(tmp_path):
    ws, repo = _workspace(tmp_path)
    state = kgh.load_health_state(ws)
    tip = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert state.watermark == tip
    status = kgh.public_status(ws)
    dumped = json.dumps(status)
    assert "watermark" not in status
    assert tip not in dumped
    assert "ahead" not in status
    assert "commits" not in status


def test_n_commit_threshold_default_20(tmp_path):
    ws, repo = _workspace(tmp_path)
    for i in range(19):
        _commit_file(repo, "notes.txt", f"n{i}\n", f"commit {i}")
    state = kgh.observe_branch(ws)
    assert state.due is False
    _commit_file(repo, "notes.txt", "n19\n", "commit 19")
    state = kgh.observe_branch(ws)
    assert state.due is True
    assert state.due_reason == "threshold"
    assert kgh.DEFAULT_COMMIT_THRESHOLD == 20


def test_custom_commit_threshold(tmp_path):
    ws, repo = _workspace(tmp_path)
    kgh.configure_workspace(ws, commit_threshold=2)
    _commit_file(repo, "notes.txt", "a\n", "one")
    assert kgh.observe_branch(ws).due is False
    _commit_file(repo, "notes.txt", "b\n", "two")
    assert kgh.observe_branch(ws).due is True


def test_merge_commit_marks_pass_due(tmp_path):
    ws, repo = _workspace(tmp_path)
    _git(repo, "checkout", "-b", "topic")
    _commit_file(repo, "topic.txt", "topic\n", "topic work")
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", "topic", "-m", "Merge pull request #123 from topic")
    state = kgh.observe_branch(ws)
    assert state.due is True
    assert state.due_reason == "merge"
    ahead = kgh.commits_ahead(repo, state.watermark, kgh.resolve_tip(repo, "main"))
    assert ahead < kgh.DEFAULT_COMMIT_THRESHOLD


def test_quiet_period_debounce_default_10_minutes(tmp_path):
    ws, repo = _workspace(tmp_path)
    kgh.configure_workspace(ws, commit_threshold=1)
    tip = _commit_file(repo, "README.md", UPDATED + "\n", "move preview origin")
    kgh.observe_branch(ws)
    commit_at = float(_git(repo, "log", "-1", "--format=%ct", tip).stdout.strip())
    kgh.set_clock(lambda: commit_at + 9 * 60)
    assert kgh.should_run_scheduled_pass(ws) is False
    kgh.set_clock(lambda: commit_at + 10 * 60)
    assert kgh.should_run_scheduled_pass(ws) is True
    assert kgh.DEFAULT_QUIET_MINUTES == 10


def test_quiet_period_resets_when_a_new_commit_lands(tmp_path):
    ws, repo = _workspace(tmp_path)
    kgh.configure_workspace(ws, commit_threshold=1, quiet_minutes=10)
    first = _commit_file(repo, "notes.txt", "a\n", "first")
    first_at = float(_git(repo, "log", "-1", "--format=%ct", first).stdout.strip())
    kgh.set_clock(lambda: first_at + 11 * 60)
    assert kgh.should_run_scheduled_pass(ws) is True
    second = _commit_file(repo, "notes.txt", "b\n", "second")
    second_at = float(_git(repo, "log", "-1", "--format=%ct", second).stdout.strip())
    kgh.set_clock(lambda: second_at + 60)
    assert kgh.should_run_scheduled_pass(ws) is False


def test_health_pass_is_read_only_on_the_repo(tmp_path):
    ws, repo = _workspace(tmp_path)
    hooks_before = kgh.hooks_fingerprint(repo)
    porcelain_before = _git(repo, "status", "--porcelain").stdout
    _commit_file(repo, "README.md", UPDATED + "\n", "preview origin (#123)")
    kgh.set_utcnow(lambda: datetime(2026, 12, 21, tzinfo=timezone.utc))
    result = kgh.run_health_pass(ws)
    assert result["ok"] is True
    assert _git(repo, "status", "--porcelain").stdout == porcelain_before == ""
    assert kgh.hooks_fingerprint(repo) == hooks_before
    with pytest.raises(kgh.GitReadError):
        kgh.git_readonly(repo, "commit", "-m", "nope")
    with pytest.raises(kgh.GitReadError):
        kgh.git_readonly(repo, "checkout", "main")
    with pytest.raises(kgh.GitReadError):
        kgh.git_readonly(repo, "diff", "--output=/tmp/nope")


def test_user_edit_during_pass_does_not_fail_the_pass(tmp_path, monkeypatch):
    ws, repo = _workspace(tmp_path)
    _commit_file(repo, "README.md", UPDATED + "\n", "preview origin")
    real_diff = kgh.git_readonly

    def dirty_then_diff(repo_path, *args, **kwargs):
        if args and args[0] == "diff":
            (repo / "scratch.txt").write_text("user edit\n", encoding="utf-8")
        return real_diff(repo_path, *args, **kwargs)

    monkeypatch.setattr("switchbay.project_kg_health.git_diff", lambda r, s, t: dirty_then_diff(r, "diff", "--no-ext-diff", "--no-textconv", f"{s}..{t}"))
    result = kgh.run_health_pass(ws)
    assert result["ok"] is True


def test_immutable_page_and_exact_errata_format(tmp_path):
    ws, repo = _workspace(tmp_path)
    page = kgh.pages_dir(ws) / "preview.md"
    original = page.read_bytes()
    start = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "checkout", "-b", "topic")
    _commit_file(repo, "README.md", UPDATED + "\n", "preview origin")
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", "topic", "-m", "Merge pull request #123 from topic")
    tip = _git(repo, "rev-parse", "HEAD").stdout.strip()
    kgh.set_utcnow(lambda: datetime(2026, 12, 21, tzinfo=timezone.utc))
    kgh.run_health_pass(ws)
    after = page.read_bytes()
    assert after.startswith(original)
    text = after.decode("utf-8")
    expected = (
        f"> **Errata, 21 Dec 2026** (commits `{start[:7]}..{tip[:7]}`, PR #123)\n"
        f"> {CLAIM} Superseded: {UPDATED}\n"
    )
    assert expected in text
    parsed = kgh.split_page(text, rel="preview.md")
    assert after.startswith(original)
    assert parsed.blocks[0].superseded.rstrip(".") == CLAIM.rstrip(".")
    assert UPDATED in parsed.blocks[0].current
    assert b"\r\n" not in after


def test_errata_header_parses_windows_path_with_parentheses(tmp_path):
    block = kgh.format_errata_block(
        date="21 Dec 2026",
        commit_from="a1b2c3d4",
        commit_to="e4f5a6b7",
        superseded=CLAIM,
        current=UPDATED,
        pr=123,
        branch="main",
        worktree=r"C:\Program Files (x86)\repo",
    )
    text = f"# Preview\n\n{CLAIM}\n\n{block}"
    parsed = split_page(text, rel="preview.md")
    assert len(parsed.blocks) == 1
    assert r"C:\Program Files (x86)\repo" in parsed.blocks[0].provenance
    # A header that itself contains ')' must still parse.
    raw = (
        "# Preview\n\n"
        f"{CLAIM}\n\n"
        "> **Errata, 21 Dec 2026** (commits `a1b2c3d..e4f5a6b`, worktree `C:\\Program Files (x86)\\repo`)\n"
        f"> {CLAIM} Superseded: {UPDATED}\n"
    )
    parsed = split_page(raw, rel="preview.md")
    assert len(parsed.blocks) == 1


def test_short_token_does_not_create_false_errata(tmp_path):
    ws, repo = _workspace(tmp_path)
    kgh.add_page(ws, "daemon.md", f"# Daemon\n\n{DAEMON_CLAIM}\n")
    (repo / "app.py").write_text("def handler():\n    return 'old'\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "add handler")
    kgh.observe_branch(ws)
    (repo / "app.py").write_text("def handler():\n    foo()\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "replace return")
    kgh.run_health_pass(ws)
    text = (kgh.pages_dir(ws) / "daemon.md").read_text(encoding="utf-8")
    assert "Errata" not in text
    assert claim_matches_line(DAEMON_CLAIM, "    return 'old'") is False
    assert claim_matches_line(CLAIM, CLAIM) is True


def test_claim_split_keeps_filenames_urls_and_versions():
    claims = extract_claims(
        "Edit daemon.py and bump v0.42.0. "
        "See http://ws.localhost:8769/preview. "
        "The preview is served from the daemon origin.\n"
    )
    assert "Edit daemon.py and bump v0.42.0." in claims
    assert any("http://ws.localhost:8769/preview" in c for c in claims)
    assert CLAIM in claims
    assert "Edit daemon." not in claims


def test_chained_errata_blocks_leave_prior_bytes_intact(tmp_path):
    ws, repo = _workspace(tmp_path)
    page = kgh.pages_dir(ws) / "preview.md"
    original = page.read_bytes()
    kgh.set_utcnow(lambda: datetime(2026, 12, 21, tzinfo=timezone.utc))
    _commit_file(repo, "README.md", UPDATED + "\n", "first change")
    kgh.run_health_pass(ws)
    after_first = page.read_bytes()
    assert after_first.startswith(original)
    kgh.set_utcnow(lambda: datetime(2026, 12, 22, tzinfo=timezone.utc))
    _commit_file(repo, "README.md", UPDATED_AGAIN + "\n", "second change")
    kgh.run_health_pass(ws)
    after_second = page.read_bytes()
    assert after_second.startswith(after_first)
    assert after_second.startswith(original)
    parsed = kgh.split_page(after_second.decode("utf-8"), rel="preview.md")
    assert len(parsed.blocks) == 2
    state = kgh.read_current_state_for_agents(ws)
    claim = state["pages"][0]["claims"][0]
    assert claim["statement"] == UPDATED_AGAIN
    assert claim["errata"].endswith("#errata-2")


def test_crash_during_append_leaves_original_bytes(tmp_path, monkeypatch):
    ws, _repo = _workspace(tmp_path)
    page = kgh.pages_dir(ws) / "preview.md"
    original = page.read_bytes()

    def boom(path, data):
        raise OSError("simulated crash")

    monkeypatch.setattr("switchbay.project_kg_health_pages.write_bytes_atomic", boom)
    with pytest.raises(OSError):
        kgh.append_errata_block(
            ws,
            "preview.md",
            kgh.format_errata_block(
                date="21 Dec 2026",
                commit_from="a1b2c3d4",
                commit_to="e4f5a6b7",
                superseded=CLAIM,
                current=UPDATED,
            ),
        )
    assert page.read_bytes() == original


def test_add_page_is_exclusive(tmp_path):
    ws, _repo = _workspace(tmp_path)
    with pytest.raises(FileExistsError):
        kgh.add_page(ws, "preview.md", "other\n")


def test_health_store_uses_companion_kg_lock_file(tmp_path):
    from switchbay import project_kg
    from switchbay.project_kg_health_store import store_dir, store_lock

    ws, _repo = _workspace(tmp_path)
    store = store_dir(ws)
    with store_lock(ws):
        assert (store / ".project-kg.lock").is_file()
        assert not (store / ".project-kg-health.lock").exists()
    with project_kg.store_lock(store):
        assert (store / ".project-kg.lock").is_file()


def test_health_pass_takes_the_store_lock_once(tmp_path, monkeypatch):
    ws, repo = _workspace(tmp_path)
    _commit_file(repo, "README.md", UPDATED + "\n", "preview origin")
    depth = {"n": 0}
    real_lock = kgh.store_lock

    from contextlib import contextmanager

    @contextmanager
    def once(workspace):
        depth["n"] += 1
        assert depth["n"] == 1, "store lock acquired while already held"
        try:
            with real_lock(workspace):
                yield
        finally:
            depth["n"] -= 1

    monkeypatch.setattr(kgh, "store_lock", once)
    monkeypatch.setattr("switchbay.project_kg_health_pages.store_lock", once)
    result = kgh.run_health_pass(ws)
    assert result["ok"] is True
    assert result["appended"] >= 1
    kgh.add_page(ws, "extra.md", "# Extra\n\nThe daemon listens on port 8765.\n")


def test_current_state_delete_and_rebuild_is_deterministic(tmp_path):
    ws, repo = _workspace(tmp_path)
    kgh.add_page(ws, "daemon.md", "# Daemon\n\nThe daemon listens on port 8765.\n")
    _commit_file(repo, "README.md", UPDATED + "\n", "preview origin")
    kgh.set_utcnow(lambda: datetime(2026, 12, 21, tzinfo=timezone.utc))
    kgh.run_health_pass(ws)
    json_path = kgh.current_state_json_path(ws)
    md_path = kgh.current_state_md_path(ws)
    first_json = json_path.read_bytes()
    first_md = md_path.read_bytes()
    kgh.delete_current_state(ws)
    kgh.rebuild_current_state(ws)
    assert json_path.read_bytes() == first_json
    assert md_path.read_bytes() == first_md
    audit = kgh.read_page_for_audit(ws, "preview.md")
    assert CLAIM in audit["original"]
    assert audit["errata"]
    current = kgh.read_current_state_for_agents(ws)
    preview = next(p for p in current["pages"] if p["page"] == "preview.md")
    assert preview["claims"][0]["statement"] == UPDATED


def test_later_decision_appends_errata(tmp_path):
    ws, repo = _workspace(tmp_path)
    kgh.decisions_path(ws).write_text(
        f"- 21 Dec 2026: {UPDATED} Supersedes: {CLAIM}\n",
        encoding="utf-8",
    )
    _commit_file(repo, "notes.txt", "decision landed\n", "record decision")
    kgh.set_utcnow(lambda: datetime(2026, 12, 21, tzinfo=timezone.utc))
    kgh.run_health_pass(ws)
    text = (kgh.pages_dir(ws) / "preview.md").read_text(encoding="utf-8")
    assert "Superseded:" in text
    assert UPDATED in text


def test_unreachable_watermark_reanchors(tmp_path):
    ws, repo = _workspace(tmp_path)
    missing = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    state = kgh.load_health_state(ws)
    kgh.save_health_state(ws, state.replace(watermark=missing))
    for i in range(25):
        _commit_file(repo, "notes.txt", f"n{i}\n", f"commit {i}")
    observed = kgh.observe_branch(ws)
    tip = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert observed.watermark == tip
    result = kgh.run_health_pass(ws)
    assert result["ok"] is True


def test_force_push_missing_watermark_does_not_stick(tmp_path):
    ws, repo = _workspace(tmp_path)
    old = kgh.load_health_state(ws).watermark
    _git(repo, "checkout", "--orphan", "rewritten")
    (repo / "README.md").write_text(UPDATED + "\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "rewritten history")
    _git(repo, "branch", "-M", "main")
    _git(repo, "reflog", "expire", "--expire=now", "--all")
    _git(repo, "gc", "--prune=now")
    assert _git(repo, "cat-file", "-e", f"{old}^{{commit}}", check=False).returncode != 0
    observed = kgh.observe_branch(ws)
    assert observed.watermark != old
    assert kgh.run_health_pass(ws)["ok"] is True


def test_page_banner_defaults_and_non_companion_pages(tmp_path):
    ws, _repo = _workspace(tmp_path)
    empty = kgh.page_current_state(ws, "preview.md")
    assert empty["companion"] is True
    assert empty["errata_count"] == 0
    assert empty["collapsed_default"] is True
    other = kgh.page_current_state(ws, "docs/README.md")
    assert other["companion"] is False
    kgh.append_errata_block(
        ws,
        "preview.md",
        kgh.format_errata_block(
            date="21 Dec 2026",
            commit_from="a1b2c3d4",
            commit_to="e4f5a6b7",
            superseded=CLAIM,
            current=UPDATED,
            pr=123,
        ),
    )
    filled = kgh.page_current_state(ws, "preview.md")
    assert filled["errata_count"] == 1
    assert filled["collapsed_default"] is False
    assert filled["claims"][0]["statement"] == UPDATED


def test_concurrent_passes_serialize(tmp_path):
    ws, repo = _workspace(tmp_path)
    _commit_file(repo, "README.md", UPDATED + "\n", "preview origin")
    results: list[dict] = []

    def run():
        results.append(kgh.run_health_pass(ws))

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert any(r.get("ok") for r in results)
    text = (kgh.pages_dir(ws) / "preview.md").read_text(encoding="utf-8")
    assert text.count("**Errata,") == 1


def _health_routes(app) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for route in app.router.routes():
        resource = getattr(route, "resource", None)
        canonical = getattr(resource, "canonical", None)
        if canonical and "/wiki/health" in canonical:
            found.add((route.method, canonical))
    return found


def test_daemon_registers_project_kg_health_routes(tmp_path):
    (tmp_path / "wiki").mkdir()
    app = daemon.build_app(tmp_path)
    routes = _health_routes(app)
    assert ("POST", "/api/wiki/health/check-now") in routes
    assert ("GET", "/api/wiki/health") in routes
    assert ("GET", "/api/wiki/health/current-state") in routes
    assert ("GET", "/api/wiki/health/page") in routes
    assert ("POST", "/api/workspaces/{ws}/wiki/health/check-now") in routes


async def test_check_now_runs_in_background(tmp_path, monkeypatch):
    ws, repo = _workspace(tmp_path)
    (ws / "wiki").mkdir()
    started = threading.Event()
    release = threading.Event()

    def slow_pass(workspace):
        started.set()
        release.wait(5)
        return {"ok": True, "appended": 0}

    monkeypatch.setattr(kgh, "run_health_pass", slow_pass)
    app = daemon.build_app(ws)
    async with TestClient(TestServer(app)) as client:
        t0 = time.monotonic()
        resp = await client.post("/api/wiki/health/check-now")
        elapsed = time.monotonic() - t0
        assert resp.status == 200
        body = await resp.json()
        assert body["ok"] is True
        assert body["started"] is True
        assert elapsed < 1.0
        assert started.wait(2.0)
        release.set()
        status = await client.get("/api/wiki/health")
        payload = await status.json()
        assert "watermark" not in payload
        bad = await client.get("/api/wiki/health/page?page=../secret.md")
        assert bad.status == 400
        missing = await client.get("/api/wiki/health/page?page=docs/README.md")
        assert missing.status == 200
        assert (await missing.json())["companion"] is False
