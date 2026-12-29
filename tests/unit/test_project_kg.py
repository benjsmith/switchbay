"""Companion project-intelligence KG identity, store, lock, and Enable Wiki."""

from __future__ import annotations

import json
import multiprocessing
import os
import subprocess
import threading
import time
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from switchbay import daemon, modestore, preview_labels, project_kg, statedir, workspaces


GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **GIT_ENV},
    )


def _init_repo(path: Path, *, origin: str | None = None, branch: str = "main") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", branch)
    (path / "README.md").write_text("code\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-m", "init")
    if origin:
        _git(path, "remote", "add", "origin", origin)
    return path


def _porcelain(path: Path) -> str:
    return _git(path, "status", "--porcelain").stdout


@pytest.mark.parametrize(
    ("url", "canonical"),
    [
        ("https://github.com/Org/Repo.git", "github.com/org/repo"),
        ("https://github.com/org/repo", "github.com/org/repo"),
        ("https://github.com/org/repo/", "github.com/org/repo"),
        ("http://GitHub.com/Org/Repo.git/", "github.com/org/repo"),
        ("ssh://git@github.com/Org/Repo.git", "github.com/org/repo"),
        ("ssh://git@github.com/org/repo/", "github.com/org/repo"),
        ("git://github.com/Org/Repo.git", "github.com/org/repo"),
        ("git@github.com:Org/Repo.git", "github.com/org/repo"),
        ("git@github.com:org/repo", "github.com/org/repo"),
        ("https://user:pass@github.com/Org/Repo.git", "github.com/org/repo"),
        ("https://user@github.com/org/repo.git", "github.com/org/repo"),
        ("ssh://git@github.com:22/Org/Repo.git", "github.com/org/repo"),
    ],
)
def test_normalize_origin_url(url: str, canonical: str) -> None:
    assert project_kg.normalize_origin_url(url) == canonical


def test_normalize_origin_ssh_and_https_match() -> None:
    ssh = project_kg.normalize_origin_url("git@github.com:Org/Repo.git")
    https = project_kg.normalize_origin_url("https://github.com/org/repo")
    assert ssh == https == "github.com/org/repo"


@pytest.mark.parametrize(
    "url",
    [
        "file:///srv/git/repo.git",
        "file://localhost/srv/git/repo.git",
        r"C:\repos\x",
        "C:/repos/x",
        "/srv/git/repo.git",
        "../other-repo",
    ],
)
def test_local_origin_urls_are_rejected(url: str) -> None:
    with pytest.raises(project_kg.ProjectKgError, match="not a recognised git remote"):
        project_kg.normalize_origin_url(url)


def test_local_origin_falls_back_to_root_commit(tmp_path: Path) -> None:
    bare = tmp_path / "bare.git"
    bare.mkdir()
    repo = _init_repo(tmp_path / "local-origin")
    without_origin = project_kg.repo_key(repo)
    _git(repo, "remote", "add", "origin", str(bare))
    assert project_kg.origin_url(repo) == str(bare)
    assert project_kg.repo_key(repo) == without_origin


def test_worktrees_share_repo_key_and_store(tmp_path: Path) -> None:
    main = _init_repo(
        tmp_path / "main",
        origin="git@github.com:Org/Repo.git",
        branch="main",
    )
    other = tmp_path / "feature"
    _git(main, "worktree", "add", "-b", "feature", str(other))
    _git(other, "remote", "set-url", "origin", "https://github.com/org/repo")

    key_main = project_kg.repo_key(main)
    key_other = project_kg.repo_key(other)
    assert key_main == key_other
    assert project_kg.default_state_store(main) == project_kg.default_state_store(other)
    assert project_kg.default_state_store(main) == (
        statedir.state_root() / "project-kg" / key_main
    )

    label_main = preview_labels.preview_label_for_workspace(main)
    label_other = preview_labels.preview_label_for_workspace(other)
    assert label_main != label_other

    before_main = _porcelain(main)
    before_other = _porcelain(other)
    project_kg.prepare_store(main)
    project_kg.prepare_store(other)
    assert _porcelain(main) == before_main == ""
    assert _porcelain(other) == before_other == ""
    assert not (main / "wiki").exists()
    assert not (other / "wiki").exists()
    assert (project_kg.default_state_store(main) / "wiki").is_dir()


def test_independent_clones_with_different_origin_forms_share_key(
    tmp_path: Path,
) -> None:
    ssh_clone = _init_repo(
        tmp_path / "ssh-clone", origin="git@github.com:Org/Repo.git",
    )
    https_clone = _init_repo(
        tmp_path / "https-clone", origin="https://github.com/org/repo",
    )
    assert project_kg.repo_key(ssh_clone) == project_kg.repo_key(https_clone)


def test_root_commit_fallback_without_origin(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "no-origin")
    root = project_kg.root_commit_sha(repo)
    assert root is not None
    key = project_kg.repo_key(repo)
    other = tmp_path / "no-origin-wt"
    _git(repo, "worktree", "add", "-b", "topic", str(other))
    assert project_kg.repo_key(other) == key
    path_key = project_kg.repo_key(tmp_path / "not-a-repo")
    assert key != path_key


def test_non_git_path_hash_fallback(tmp_path: Path) -> None:
    folder = tmp_path / "plain-folder"
    folder.mkdir()
    key = project_kg.repo_key(folder)
    assert key == project_kg.repo_key(folder)
    other = tmp_path / "other-folder"
    other.mkdir()
    assert project_kg.repo_key(other) != key
    assert project_kg.origin_url(folder) is None
    assert project_kg.root_commit_sha(folder) is None


def test_store_repo_config_validation(tmp_path: Path) -> None:
    ws = tmp_path / "coding"
    ws.mkdir()
    wiki_repo = tmp_path / "private-wiki"
    wiki_repo.mkdir()

    cfg = project_kg.validate_store_config(ws, store="repo", path=str(wiki_repo))
    assert cfg["store"] == "repo"
    assert Path(cfg["path"]) == wiki_repo.resolve()

    with pytest.raises(project_kg.ProjectKgError, match="state.*repo"):
        project_kg.validate_store_config(ws, store="cloud")

    with pytest.raises(project_kg.ProjectKgError, match="requires a path"):
        project_kg.validate_store_config(ws, store="repo")

    with pytest.raises(project_kg.ProjectKgError, match=r"\.\."):
        project_kg.validate_store_config(
            ws, store="repo", path=str(tmp_path / ".." / "escape"),
        )

    with pytest.raises(project_kg.ProjectKgError, match="absolute"):
        project_kg.validate_store_config(ws, store="repo", path="private-wiki")

    with pytest.raises(project_kg.ProjectKgError, match="outside"):
        project_kg.validate_store_config(ws, store="repo", path=str(ws / "wiki"))

    nested = ws / "nested"
    nested.mkdir()
    with pytest.raises(project_kg.ProjectKgError, match="outside"):
        project_kg.validate_store_config(ws, store="repo", path=str(nested))

    default = project_kg.validate_store_config(ws)
    assert default["store"] == "state"
    assert Path(default["path"]) == project_kg.default_state_store(ws)


def _append_from_process(repo: str, prefix: str, count: int) -> None:
    from switchbay import project_kg as kg

    path = Path(repo)
    for index in range(count):
        kg.append_entry(path, {"kind": "note", "id": f"{prefix}-{index}"})


def _acquire_store_lock(store: str, result_path: str, ready_path: str) -> None:
    from switchbay import project_kg as kg

    Path(ready_path).write_text("ready", encoding="utf-8")
    started = time.time()
    with kg.store_lock(Path(store)):
        acquired = time.time()
    Path(result_path).write_text(
        json.dumps({"started": started, "acquired": acquired}),
        encoding="utf-8",
    )


def test_lock_serializes_writers(tmp_path: Path) -> None:
    store = tmp_path / "kg-store"
    store.mkdir()
    counter = store / "counter.txt"
    counter.write_text("0", encoding="utf-8")
    errors: list[BaseException] = []

    def bump() -> None:
        try:
            for _ in range(25):
                with project_kg.store_lock(store):
                    value = int(counter.read_text(encoding="utf-8"))
                    counter.write_text(str(value + 1), encoding="utf-8")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=bump) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert counter.read_text(encoding="utf-8") == "100"


def test_append_entry_multiprocess_lock(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "mp-lock", origin="https://github.com/org/repo.git")
    modestore.set_wiki_enabled(repo, True)
    project_kg.prepare_store(repo)
    project_kg.record_wiki_store(repo, enabled=True)

    workers = 4
    per_worker = 20
    ctx = multiprocessing.get_context("spawn")
    procs = [
        ctx.Process(target=_append_from_process, args=(str(repo), f"w{i}", per_worker))
        for i in range(workers)
    ]
    for proc in procs:
        proc.start()
    # Windows spawn plus fsync under the store lock can exceed a short
    # per-process join on a loaded runner. Wait for every worker, then
    # still require a clean exit and the full entry set.
    deadline = time.time() + 120
    for proc in procs:
        proc.join(timeout=max(0.0, deadline - time.time()))
    for proc in procs:
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=5)
        assert proc.exitcode == 0

    raw = (project_kg.store_path(repo) / "entries.jsonl").read_bytes()
    assert b"\r" not in raw
    lines = raw.decode("utf-8").splitlines()
    assert len(lines) == workers * per_worker
    parsed = [json.loads(line) for line in lines]
    ids = {row["id"] for row in parsed}
    assert ids == {f"w{i}-{j}" for i in range(workers) for j in range(per_worker)}
    assert all(isinstance(row.get("provenance"), dict) for row in parsed)
    assert _porcelain(repo) == ""


def test_store_lock_blocks_across_processes(tmp_path: Path) -> None:
    store = tmp_path / "kg-excl"
    store.mkdir()
    result_path = tmp_path / "child-lock.json"
    ready_path = tmp_path / "child-ready.txt"
    ctx = multiprocessing.get_context("spawn")
    proc = ctx.Process(
        target=_acquire_store_lock,
        args=(str(store), str(result_path), str(ready_path)),
    )
    with project_kg.store_lock(store):
        proc.start()
        deadline = time.time() + 10
        while not ready_path.is_file():
            if time.time() >= deadline:
                proc.kill()
                raise AssertionError("child did not reach store_lock")
            time.sleep(0.01)
        time.sleep(0.4)
        assert proc.is_alive(), "child acquired the store lock while the parent held it"
        released_at = time.time()
    proc.join(timeout=10)
    assert proc.exitcode == 0
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    assert payload["acquired"] >= released_at
    assert payload["acquired"] - payload["started"] >= 0.3


def test_append_entry_recovers_torn_tail(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "torn", origin="https://github.com/org/repo.git")
    modestore.set_wiki_enabled(repo, True)
    project_kg.prepare_store(repo)
    project_kg.record_wiki_store(repo, enabled=True)
    journal = project_kg.store_path(repo) / "entries.jsonl"
    journal.write_bytes(b'{"partial":')

    project_kg.append_entry(repo, {"kind": "decision", "title": "after-crash"})
    raw = journal.read_bytes()
    assert b"\r" not in raw
    assert raw.endswith(b"\n")
    lines = raw.decode("utf-8").splitlines()
    assert lines[0] == '{"partial":'
    saved = json.loads(lines[1])
    assert saved["title"] == "after-crash"
    recovered = project_kg.read_entries(repo)
    assert len(recovered) == 1
    assert recovered[0]["title"] == "after-crash"


def test_append_entry_records_worktree_provenance(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "prov", origin="https://github.com/org/repo.git")
    modestore.set_wiki_enabled(repo, True)
    project_kg.prepare_store(repo)
    project_kg.record_wiki_store(repo, enabled=True)
    record = project_kg.append_entry(repo, {"kind": "decision", "title": "Use flock"})
    prov = record["provenance"]
    assert prov["worktree_path"] == str(repo.resolve())
    assert prov["branch"] == "main"
    assert isinstance(prov["timestamp"], str) and prov["timestamp"].endswith("Z")
    entries = (project_kg.store_path(repo) / "entries.jsonl").read_text(encoding="utf-8")
    saved = json.loads(entries.splitlines()[0])
    assert saved["title"] == "Use flock"
    assert saved["provenance"]["worktree_path"] == str(repo.resolve())
    assert _porcelain(repo) == ""


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    h = tmp_path / "home"
    (h / ".config").mkdir(parents=True)
    for key, value in {
        "HOME": h,
        "USERPROFILE": h,
        "XDG_CONFIG_HOME": h / ".config",
        "XDG_DATA_HOME": h / ".local" / "share",
        "XDG_CACHE_HOME": h / ".cache",
        "XDG_STATE_HOME": h / ".local" / "state",
        "LOCALAPPDATA": h / "AppData" / "Local",
        "APPDATA": h / "AppData" / "Roaming",
    }.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.setattr(workspaces, "is_within_home", lambda _p: True)
    return h


@pytest.mark.asyncio
async def test_enable_wiki_api_on_coding_repo_leaves_git_clean(
    home: Path, monkeypatch,
) -> None:
    repo = _init_repo(
        home / "coding", origin="git@github.com:Org/Repo.git",
    )
    before_files = {p.relative_to(repo).as_posix() for p in repo.rglob("*") if p.is_file()}

    async def fake_setup(path: Path):
        wiki = Path(path) / "wiki"
        wiki.mkdir(parents=True, exist_ok=True)
        (wiki / "index.md").write_text("# Companion\n", encoding="utf-8")
        return True, "ok"

    monkeypatch.setattr(
        "switchbay.httpapi.workspaces_open.cebridge.setup", fake_setup,
    )
    monkeypatch.setattr(
        "switchbay.ce_viewer_supervisor.start",
        lambda _ws: {"ok": True},
    )

    app = daemon.build_app(repo)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            status = await client.get("/api/workspaces/project-kg")
            assert status.status == 200
            before = await status.json()
            assert before["enabled"] is False
            assert before["repo_key"] == project_kg.repo_key(repo)
            assert before["worktree_path"] == str(repo.resolve())
            assert before["branch"] == "main"
            assert before["preview_origin_key"] == "workspace_path"

            enabled = await client.post(
                "/api/workspaces/wiki", json={"enabled": True},
            )
            assert enabled.status == 200
            body = await enabled.json()
            assert body["wiki"]["enabled"] is True
            assert body["project_kg"]["companion"] is True
            assert body["project_kg"]["store"] == "state"
            store = Path(body["project_kg"]["path"])
            assert store == project_kg.default_state_store(repo)
            assert (store / "wiki" / "index.md").is_file()
            assert not (repo / "wiki").exists()
            assert not (repo / ".workbench").exists()

            mode = await (await client.get("/api/mode")).json()
            assert mode["wiki"]["enabled"] is True
            assert mode["wiki"]["repo_key"] == project_kg.repo_key(repo)
            assert mode["wiki"]["store"] == "state"

            overview = await (await client.get("/api/workspaces/overview")).json()
            assert overview["wiki"]["enabled"] is True
            assert overview["project_kg"]["path"] == str(store)
            assert overview["project_kg"]["branch"] == "main"

            bad = await client.post(
                "/api/workspaces/wiki",
                json={"enabled": True, "store": "repo", "path": str(repo / "wiki")},
            )
            assert bad.status == 400

    after_files = {p.relative_to(repo).as_posix() for p in repo.rglob("*") if p.is_file()}
    assert after_files == before_files
    assert _porcelain(repo) == ""
    saved = json.loads(modestore.state_mode_path(repo).read_text(encoding="utf-8"))
    assert saved["wiki"]["enabled"] is True
    assert saved["wiki"]["store"] == "state"
    assert saved["wiki"]["repo_key"] == project_kg.repo_key(repo)


@pytest.mark.asyncio
async def test_enable_wiki_repo_store_and_reject_traversal(
    home: Path, monkeypatch,
) -> None:
    repo = _init_repo(home / "coding-repo-store")
    wiki_repo = home / "private-wiki"
    wiki_repo.mkdir()

    async def fake_setup(path: Path):
        wiki = Path(path) / "wiki"
        wiki.mkdir(parents=True, exist_ok=True)
        (wiki / "index.md").write_text("# Wiki repo\n", encoding="utf-8")
        return True, "ok"

    monkeypatch.setattr(
        "switchbay.httpapi.workspaces_open.cebridge.setup", fake_setup,
    )
    monkeypatch.setattr(
        "switchbay.ce_viewer_supervisor.start",
        lambda _ws: {"ok": True},
    )

    app = daemon.build_app(repo)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            traversal = await client.post(
                "/api/workspaces/wiki",
                json={
                    "enabled": True,
                    "store": "repo",
                    "path": str(home / ".." / "outside"),
                },
            )
            assert traversal.status == 400
            enabled = await client.post(
                "/api/workspaces/wiki",
                json={"enabled": True, "store": "repo", "path": str(wiki_repo)},
            )
            assert enabled.status == 200
            body = await enabled.json()
            assert body["project_kg"]["store"] == "repo"
            assert Path(body["project_kg"]["path"]) == wiki_repo.resolve()
            assert (wiki_repo / "wiki" / "index.md").is_file()
    assert _porcelain(repo) == ""
    saved = json.loads(modestore.state_mode_path(repo).read_text(encoding="utf-8"))
    assert saved["wiki"]["store"] == "repo"
    assert saved["wiki"]["path"] == str(wiki_repo.resolve())


@pytest.mark.asyncio
async def test_existing_wiki_workspace_still_uses_in_repo_setup(
    home: Path, monkeypatch,
) -> None:
    ws = home / "kb"
    (ws / "wiki").mkdir(parents=True)
    (ws / "wiki" / "index.md").write_text("# Keep\n", encoding="utf-8")
    setup_calls: list[Path] = []

    async def fake_setup(path: Path):
        setup_calls.append(Path(path))
        return True, "ok"

    monkeypatch.setattr(
        "switchbay.httpapi.workspaces_open.cebridge.setup", fake_setup,
    )
    monkeypatch.setattr(
        "switchbay.ce_viewer_supervisor.start",
        lambda _ws: {"ok": True},
    )
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            enabled = await client.post(
                "/api/workspaces/wiki", json={"enabled": True},
            )
            assert enabled.status == 200
            body = await enabled.json()
            assert body["wiki"]["enabled"] is True
            assert body["project_kg"]["companion"] is False
    assert setup_calls == []
    assert (ws / "wiki" / "index.md").read_text(encoding="utf-8") == "# Keep\n"


def test_second_worktree_inherits_enabled_companion_wiki(tmp_path: Path) -> None:
    from switchbay.httpapi.workspace_files import _compose_mode
    from switchbay import workspace_overview

    main = _init_repo(
        tmp_path / "main",
        origin="git@github.com:Org/Repo.git",
        branch="main",
    )
    project_kg.prepare_store(main)
    project_kg.record_wiki_store(main, enabled=True)
    wiki = project_kg.default_state_store(main) / "wiki"
    wiki.mkdir(parents=True, exist_ok=True)
    (wiki / "index.md").write_text("# Shared\n", encoding="utf-8")

    other = tmp_path / "feature"
    _git(main, "worktree", "add", "-b", "feature", str(other))

    assert modestore.wiki_enabled(other) is True
    composed = _compose_mode(other)
    assert composed["wiki"]["enabled"] is True
    assert composed["wiki"]["companion"] is True
    status = project_kg.public_status(other)
    assert status["enabled"] is True
    assert status["companion"] is True
    overview = workspace_overview.snapshot(other)
    assert overview["wiki"]["enabled"] is True
    page = project_kg.resolve_wiki_markdown(other, "wiki/index.md")
    assert page is not None and page.is_file()
    assert page.read_text(encoding="utf-8") == "# Shared\n"
    assert _porcelain(other) == ""

    modestore.set_wiki_enabled(other, False)
    assert modestore.wiki_enabled(other) is False
    assert _compose_mode(other)["wiki"]["enabled"] is False


def test_plain_repo_stays_plain_after_health_observe(tmp_path: Path) -> None:
    from switchbay import project_kg_health as kgh

    repo = _init_repo(tmp_path / "plain-observe", origin="https://github.com/org/repo.git")
    assert modestore.wiki_enabled(repo) is False
    kgh.observe_branch(repo)
    kgh.should_run_scheduled_pass(repo)
    store = project_kg.default_state_store(repo)
    assert (store / "wiki").is_dir()
    assert modestore.wiki_enabled(repo) is False
    assert project_kg.public_status(repo)["enabled"] is False


@pytest.mark.asyncio
async def test_failed_enable_wiki_does_not_turn_wiki_on(
    home: Path, monkeypatch,
) -> None:
    repo = _init_repo(home / "failed-enable", origin="git@github.com:Org/Repo.git")

    async def fake_setup(_path: Path):
        return False, "setup failed"

    monkeypatch.setattr(
        "switchbay.httpapi.workspaces_open.cebridge.setup", fake_setup,
    )
    app = daemon.build_app(repo)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            enabled = await client.post(
                "/api/workspaces/wiki", json={"enabled": True},
            )
            assert enabled.status == 500

    assert modestore.wiki_enabled(repo) is False
    marker = project_kg.default_state_store(repo) / "companion.json"
    if marker.is_file():
        saved = json.loads(marker.read_text(encoding="utf-8"))
        assert saved.get("wiki_enabled") is not True
    other = home / "failed-enable-wt"
    _git(repo, "worktree", "add", "-b", "feature", str(other))
    assert modestore.wiki_enabled(other) is False


def test_disable_wiki_on_main_is_respected_by_worktrees(tmp_path: Path) -> None:
    main = _init_repo(
        tmp_path / "disable-main",
        origin="git@github.com:Org/Repo.git",
    )
    project_kg.prepare_store(main)
    project_kg.record_wiki_store(main, enabled=True)
    inheriting = tmp_path / "disable-inherit"
    _git(main, "worktree", "add", "-b", "inherit", str(inheriting))
    assert modestore.wiki_enabled(inheriting) is True

    modestore.set_wiki_enabled(main, False)
    assert modestore.wiki_enabled(main) is False
    assert modestore.wiki_enabled(inheriting) is False
    marker = json.loads(
        (project_kg.default_state_store(main) / "companion.json").read_text(encoding="utf-8")
    )
    assert marker.get("wiki_enabled") is False

    fresh = tmp_path / "disable-fresh"
    _git(main, "worktree", "add", "-b", "fresh", str(fresh))
    assert modestore.wiki_enabled(fresh) is False
    assert project_kg.public_status(fresh)["enabled"] is False


def _write_legacy_v043_marker(workspace: Path) -> Path:
    marker = project_kg.default_state_store(workspace) / "companion.json"
    payload = json.loads(marker.read_text(encoding="utf-8"))
    payload.pop("wiki_enabled", None)
    marker.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    assert "wiki_enabled" not in json.loads(marker.read_text(encoding="utf-8"))
    return marker


def test_legacy_v043_marker_backfills_and_worktree_inherits(tmp_path: Path) -> None:
    main = _init_repo(
        tmp_path / "legacy-main",
        origin="git@github.com:Org/Repo.git",
    )
    project_kg.prepare_store(main)
    project_kg.record_wiki_store(main, enabled=True)
    marker = _write_legacy_v043_marker(main)

    other = tmp_path / "legacy-feature"
    _git(main, "worktree", "add", "-b", "feature", str(other))
    assert modestore.wiki_enabled(other) is False

    modestore.load(main)
    saved = json.loads(marker.read_text(encoding="utf-8"))
    assert saved.get("wiki_enabled") is True
    assert modestore.wiki_enabled(main) is True
    assert modestore.wiki_enabled(other) is True
    assert project_kg.public_status(other)["enabled"] is True


def test_legacy_v043_marker_disable_turns_worktrees_off(tmp_path: Path) -> None:
    main = _init_repo(
        tmp_path / "legacy-disable",
        origin="git@github.com:Org/Repo.git",
    )
    project_kg.prepare_store(main)
    project_kg.record_wiki_store(main, enabled=True)
    marker = _write_legacy_v043_marker(main)
    modestore.load(main)

    inheriting = tmp_path / "legacy-inherit"
    _git(main, "worktree", "add", "-b", "inherit", str(inheriting))
    assert modestore.wiki_enabled(inheriting) is True

    modestore.set_wiki_enabled(main, False)
    saved = json.loads(marker.read_text(encoding="utf-8"))
    assert saved.get("wiki_enabled") is False
    assert modestore.wiki_enabled(main) is False
    assert modestore.wiki_enabled(inheriting) is False

    fresh = tmp_path / "legacy-fresh"
    _git(main, "worktree", "add", "-b", "fresh", str(fresh))
    assert modestore.wiki_enabled(fresh) is False
