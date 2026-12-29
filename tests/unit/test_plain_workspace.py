"""Opt-in wiki scaffolding and the plain workspace kind.

A folder without wiki/ opens as a plain workspace: no Curiosity Engine
setup, no wiki-oriented default tabs, and mode.json lives in the
machine-local state dir unless a legacy .workbench/mode.json already
exists.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from switchbay import daemon, micro_edits, modestore, selection, statedir, thread_modes, ui_focus, workspaces
from switchbay.httpapi.workspace_files import _compose_mode


WIKI_TAB_IDS = {
    "graph", "editor", "table", "spreadsheet", "plot", "sketch", "library",
}


def _tab_ids(mode: dict) -> list[str]:
    return [str(t.get("id")) for t in mode.get("tabs") or [] if isinstance(t, dict)]


def _workspace_files(ws: Path) -> set[str]:
    found: set[str] = set()
    for path in ws.rglob("*"):
        if path.is_file():
            found.add(str(path.relative_to(ws)))
    return found


def test_plain_folder_resolves_without_writing(tmp_path: Path) -> None:
    ws = tmp_path / "coding-repo"
    ws.mkdir()
    (ws / "README.md").write_text("hello\n", encoding="utf-8")
    before = _workspace_files(ws)

    kind, enabled = modestore.resolve_workspace_kind(ws)
    mode = modestore.load(ws)
    composed = _compose_mode(ws)

    assert kind == "plain"
    assert enabled is False
    assert mode["workspace_kind"] == "plain"
    assert mode["wiki"]["enabled"] is False
    assert composed["workspace_kind"] == "plain"
    assert composed["wiki"]["enabled"] is False
    assert WIKI_TAB_IDS.isdisjoint(_tab_ids(composed))
    assert _tab_ids(composed)[0] == "overview"
    assert "projects" in _tab_ids(composed)
    assert "agents" in _tab_ids(composed)
    assert _workspace_files(ws) == before
    assert not (ws / "wiki").exists()
    assert not (ws / "vault").exists()
    assert not (ws / ".workbench").exists()


def test_legacy_wiki_dir_resolves_as_wiki(tmp_path: Path) -> None:
    ws = tmp_path / "kb"
    (ws / "wiki").mkdir(parents=True)
    (ws / "wiki" / "index.md").write_text("# Index\n", encoding="utf-8")

    kind, enabled = modestore.resolve_workspace_kind(ws)
    composed = _compose_mode(ws)

    assert kind == "wiki"
    assert enabled is True
    assert composed["wiki"]["enabled"] is True
    ids = set(_tab_ids(composed))
    assert WIKI_TAB_IDS <= ids
    assert "agents" in ids


def test_legacy_workbench_mode_json_is_read_in_place(tmp_path: Path) -> None:
    ws = tmp_path / "legacy"
    wb = ws / ".workbench"
    wb.mkdir(parents=True)
    (wb / "mode.json").write_text(json.dumps({
        "name": "legacy",
        "tabs": [
            {"id": "graph", "title": "Graph", "kind": "graph"},
            {"id": "projects", "title": "Projects", "kind": "projects"},
            {"id": "agents", "title": "Agents", "kind": "agents"},
        ],
        "model_ladder": {},
    }), encoding="utf-8")

    mode = modestore.load(ws)
    assert modestore.existing_mode_path(ws) == modestore.legacy_mode_path(ws)
    assert mode["name"] == "legacy"
    assert mode["workspace_kind"] == "wiki"
    assert mode["wiki"]["enabled"] is True
    assert "graph" in _tab_ids(mode)

    modestore.set_ladder(ws, {
        "normal": {"provider": "anthropic", "model": "claude-sonnet-4-6"},
    })
    assert modestore.legacy_mode_path(ws).is_file()
    saved = json.loads(modestore.legacy_mode_path(ws).read_text(encoding="utf-8"))
    assert saved["model_ladder"]["normal"]["model"] == "claude-sonnet-4-6"
    assert not modestore.state_mode_path(ws).exists()


def test_save_writes_statedir_without_touching_workspace(tmp_path: Path) -> None:
    ws = tmp_path / "plain"
    ws.mkdir()
    (ws / "README.md").write_text("x\n", encoding="utf-8")
    before = _workspace_files(ws)

    modestore.set_ladder(ws, {
        "trivial": {"provider": "ollama", "model": "llama3.2"},
    })

    state_path = modestore.state_mode_path(ws)
    assert state_path.is_file()
    assert state_path == statedir.workspace_state_dir(ws) / "config" / "mode.json"
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved["model_ladder"]["trivial"]["provider"] == "ollama"
    assert saved["workspace_kind"] == "plain"
    assert saved["wiki"]["enabled"] is False
    assert _workspace_files(ws) == before
    assert not (ws / ".workbench").exists()


def test_enable_and_disable_wiki_leaves_files(tmp_path: Path) -> None:
    ws = tmp_path / "kb"
    wiki = ws / "wiki"
    wiki.mkdir(parents=True)
    page = wiki / "index.md"
    page.write_text("# Keep me\n", encoding="utf-8")

    disabled = modestore.set_wiki_enabled(ws, False)
    assert disabled["wiki"]["enabled"] is False
    assert disabled["workspace_kind"] == "plain"
    composed = _compose_mode(ws)
    assert WIKI_TAB_IDS.isdisjoint(_tab_ids(composed))
    assert page.is_file()
    assert page.read_text(encoding="utf-8") == "# Keep me\n"

    enabled = modestore.set_wiki_enabled(ws, True)
    assert enabled["wiki"]["enabled"] is True
    assert enabled["workspace_kind"] == "wiki"
    composed = _compose_mode(ws)
    assert WIKI_TAB_IDS <= set(_tab_ids(composed))
    assert page.read_text(encoding="utf-8") == "# Keep me\n"


def test_plain_workspace_can_pin_wiki_tabs_back(tmp_path: Path) -> None:
    ws = tmp_path / "plain"
    ws.mkdir()
    composed = _compose_mode(ws)
    assert "graph" not in _tab_ids(composed)
    assert any(t.get("id") == "graph" for t in composed["unpinned_wiki_tabs"])

    pinned = modestore.pin_core_tab(ws, "graph")
    assert pinned is not None and pinned["id"] == "graph"
    composed = _compose_mode(ws)
    assert "graph" in _tab_ids(composed)
    assert all(t.get("id") != "graph" for t in composed["unpinned_wiki_tabs"])

    assert modestore.unpin_core_tab(ws, "graph") is True
    composed = _compose_mode(ws)
    assert "graph" not in _tab_ids(composed)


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
async def test_api_add_plain_folder_writes_nothing_inside(
    home: Path, monkeypatch,
) -> None:
    start = home / "start"
    (start / "wiki").mkdir(parents=True)
    plain = home / "coding"
    plain.mkdir()
    (plain / "README.md").write_text("code\n", encoding="utf-8")
    before = _workspace_files(plain)

    setup_calls: list[Path] = []

    async def fake_setup(path: Path):
        setup_calls.append(Path(path))
        return True, "should not run"

    monkeypatch.setattr(
        "switchbay.httpapi.workspaces_open.cebridge.setup", fake_setup,
    )

    app = daemon.build_app(start)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.post(
                "/api/workspaces/add", json={"path": str(plain)},
            )
            assert resp.status == 200
            body = await resp.json()
            assert body["ok"] is True

            # Hydrate creates the destination thread; that must not
            # write into the plain workspace folder either.
            for _ in range(40):
                if not app.get("workspace_hydrating"):
                    break
                await asyncio.sleep(0.05)

            mode_resp = await client.get("/api/mode")
            assert mode_resp.status == 200
            mode = await mode_resp.json()

    assert setup_calls == []
    assert mode["workspace_kind"] == "plain"
    assert mode["wiki"]["enabled"] is False
    assert WIKI_TAB_IDS.isdisjoint(_tab_ids(mode))
    assert _tab_ids(mode)[0] == "overview"
    assert _workspace_files(plain) == before
    assert not (plain / "wiki").exists()
    assert not (plain / ".workbench").exists()


@pytest.mark.asyncio
async def test_api_mode_wiki_toggle_and_pin(home: Path, monkeypatch) -> None:
    ws = home / "plain-api"
    ws.mkdir()
    (ws / "notes.txt").write_text("n\n", encoding="utf-8")

    async def fake_setup(path: Path):
        wiki = Path(path) / "wiki"
        wiki.mkdir(parents=True, exist_ok=True)
        (wiki / "index.md").write_text("# Wiki\n", encoding="utf-8")
        return True, "ok"

    monkeypatch.setattr(
        "switchbay.httpapi.workspaces_open.cebridge.setup", fake_setup,
    )

    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            mode = await (await client.get("/api/mode")).json()
            assert mode["wiki"]["enabled"] is False
            assert "graph" not in _tab_ids(mode)

            pin = await client.post("/api/tabs/pin", json={"id": "graph"})
            assert pin.status == 200
            mode = await (await client.get("/api/mode")).json()
            assert "graph" in _tab_ids(mode)

            enabled = await client.post(
                "/api/workspaces/wiki", json={"enabled": True},
            )
            assert enabled.status == 200
            body = await enabled.json()
            assert body["wiki"]["enabled"] is True
            assert body["workspace_kind"] == "wiki"
            mode = await (await client.get("/api/mode")).json()
            assert WIKI_TAB_IDS <= set(_tab_ids(mode))
            assert not (ws / "wiki").exists()
            store = Path(body["project_kg"]["path"])
            assert (store / "wiki" / "index.md").is_file()
            assert store != ws

            disabled = await client.post(
                "/api/workspaces/wiki", json={"enabled": False},
            )
            assert disabled.status == 200
            body = await disabled.json()
            assert body["wiki"]["enabled"] is False
            assert body["workspace_kind"] == "plain"
            mode = await (await client.get("/api/mode")).json()
            assert WIKI_TAB_IDS.isdisjoint(_tab_ids(mode))
            assert (store / "wiki" / "index.md").read_text(encoding="utf-8") == "# Wiki\n"
            assert not (ws / "wiki").exists()
            assert (ws / "notes.txt").is_file()


def test_concurrent_pin_core_tab_keeps_every_tab(tmp_path: Path) -> None:
    import threading

    ws = tmp_path / "plain"
    ws.mkdir()
    tab_ids = [
        "graph", "editor", "table", "spreadsheet", "plot", "sketch", "library",
    ]
    errors: list[BaseException] = []

    def pin(tab_id: str) -> None:
        try:
            modestore.pin_core_tab(ws, tab_id)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    for _ in range(5):
        # Fresh workspace each run so a leftover pin cannot hide a loss.
        if modestore.state_mode_path(ws).exists():
            modestore.state_mode_path(ws).unlink()
        threads = [threading.Thread(target=pin, args=(tid,)) for tid in tab_ids]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []
        ids = set(_tab_ids(modestore.load(ws)))
        assert set(tab_ids) <= ids, ids


def test_corrupt_mode_json_is_preserved(tmp_path: Path) -> None:
    ws = tmp_path / "plain"
    ws.mkdir()
    path = modestore.state_mode_path(ws)
    path.parent.mkdir(parents=True, exist_ok=True)
    corrupt = "{not json"
    path.write_text(corrupt, encoding="utf-8")

    with pytest.raises(modestore.ModeFileUnreadable):
        modestore.set_wiki_enabled(ws, True)
    assert path.read_text(encoding="utf-8") == corrupt

    with pytest.raises(modestore.ModeFileUnreadable):
        modestore.pin_core_tab(ws, "graph")
    assert path.read_text(encoding="utf-8") == corrupt

    with pytest.raises(modestore.ModeFileUnreadable):
        modestore.set_ladder(ws, {
            "normal": {"provider": "anthropic", "model": "claude-sonnet-4-6"},
        })
    assert path.read_text(encoding="utf-8") == corrupt


def test_pin_already_pinned_does_not_create_mode_file(tmp_path: Path) -> None:
    ws = tmp_path / "wiki-ws"
    (ws / "wiki").mkdir(parents=True)
    assert modestore.existing_mode_path(ws) is None
    pinned = modestore.pin_core_tab(ws, "graph")
    assert pinned is not None
    assert modestore.existing_mode_path(ws) is None


def test_thread_modes_path_stable_across_wiki_toggle(tmp_path: Path) -> None:
    ws = tmp_path / "plain"
    ws.mkdir()
    thread_modes.put(
        ws, "thread-a", {"web": True, "browser": False, "computer": False},
        update_last=True,
    )
    first = thread_modes._path(ws)
    assert first == statedir.workspace_state_dir(ws) / "state" / "thread-modes.json"
    assert first.is_file()
    assert not (ws / ".workbench" / "state" / "thread-modes.json").exists()

    (ws / "wiki").mkdir()
    modestore.set_wiki_enabled(ws, True)
    assert thread_modes._path(ws) == first
    assert thread_modes.get(ws, "thread-a") == {
        "web": True, "browser": False, "computer": False,
    }

    modestore.set_wiki_enabled(ws, False)
    assert thread_modes._path(ws) == first
    assert thread_modes.get(ws, "thread-a")["web"] is True


def test_thread_modes_keeps_legacy_file(tmp_path: Path) -> None:
    ws = tmp_path / "legacy"
    legacy = ws / ".workbench" / "state" / "thread-modes.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({
        "new_threads_start_off": False,
        "last": None,
        "threads": {
            "old": {"web": True, "browser": False, "computer": False},
        },
    }), encoding="utf-8")
    assert thread_modes._path(ws) == legacy
    assert thread_modes.get(ws, "old")["web"] is True


@pytest.mark.asyncio
async def test_api_wiki_toggle_rejects_non_boolean(
    home: Path, monkeypatch,
) -> None:
    ws = home / "plain-bool"
    ws.mkdir()
    setup_calls: list[Path] = []

    async def fake_setup(path: Path):
        setup_calls.append(Path(path))
        (Path(path) / "wiki").mkdir(exist_ok=True)
        return True, "ok"

    monkeypatch.setattr(
        "switchbay.httpapi.workspaces_open.cebridge.setup", fake_setup,
    )
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            for value in ("false", 0, None, "true"):
                resp = await client.post(
                    "/api/workspaces/wiki", json={"enabled": value},
                )
                assert resp.status == 400, value
                body = await resp.json()
                assert "boolean" in body["error"]
            mode = await (await client.get("/api/mode")).json()
            assert mode["wiki"]["enabled"] is False
    assert setup_calls == []
    assert not (ws / "wiki").exists()


@pytest.mark.asyncio
async def test_api_corrupt_mode_json_returns_409(home: Path) -> None:
    ws = home / "plain-corrupt"
    ws.mkdir()
    path = modestore.state_mode_path(ws)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            toggle = await client.post(
                "/api/workspaces/wiki", json={"enabled": False},
            )
            assert toggle.status == 409
            pin = await client.post("/api/tabs/pin", json={"id": "graph"})
            assert pin.status == 409
            ladder = await client.post(
                "/api/llm/ladder",
                json={"ladder": {"normal": {
                    "provider": "anthropic", "model": "claude-sonnet-4-6",
                }}},
            )
            assert ladder.status == 409
    assert path.read_text(encoding="utf-8") == "{not json"


@pytest.mark.asyncio
async def test_api_micro_edit_feedback_corrupt_mode_returns_409(home: Path) -> None:
    ws = home / "plain-micro"
    ws.mkdir()
    path = modestore.state_mode_path(ws)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    micro_edits.store_pending_feedback(
        "fb-corrupt",
        workspace=ws,
        thread_id="t1",
        original_text="change the cell",
        rung_used="trivial",
        provider="anthropic",
        model="claude-sonnet-4-6",
    )
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.post(
                "/api/micro-edits/feedback",
                json={"id": "fb-corrupt", "action": "keep", "scope": "workspace"},
            )
            assert resp.status == 409
            body = await resp.json()
            assert body["error"] == "mode.json unreadable"
    assert path.read_text(encoding="utf-8") == "{not json"
    micro_edits.pop_pending_feedback("fb-corrupt")


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )


@pytest.mark.asyncio
async def test_plain_git_repo_stays_clean_after_tabs_wiki_and_page(
    home: Path, monkeypatch,
) -> None:
    repo = home / "coding-git"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "README.md").write_text("code\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")
    assert _git(repo, "status", "--porcelain").stdout == ""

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
            mode = await (await client.get("/api/mode")).json()
            assert mode["wiki"]["enabled"] is False

            focus = await client.post(
                "/api/ui/focus",
                json={
                    "surface": "tabs",
                    "active_id": "overview",
                    "active_kind": "overview",
                    "active_title": "Overview",
                },
            )
            assert focus.status == 200
            switched = await client.post(
                "/api/ui/focus",
                json={
                    "surface": "tabs",
                    "active_id": "projects",
                    "active_kind": "projects",
                    "active_title": "Projects",
                },
            )
            assert switched.status == 200

            enabled = await client.post(
                "/api/workspaces/wiki", json={"enabled": True},
            )
            assert enabled.status == 200
            body = await enabled.json()
            assert body["wiki"]["enabled"] is True

            page = await client.get("/api/page?path=wiki/index.md")
            assert page.status == 200
            selection.save(repo, {
                "kind": "page", "id": "index", "path": "wiki/index.md",
            })
            opened = await client.post(
                "/api/ui/focus",
                json={
                    "surface": "tabs",
                    "active_id": "editor",
                    "active_kind": "markdown",
                    "active_title": "Editor",
                },
            )
            assert opened.status == 200

    assert not (repo / ".workbench").exists()
    assert ui_focus.load(repo, "tabs") is not None
    assert selection.load(repo) is not None
    from switchbay import meta_ontology, project_kg
    ont = meta_ontology.config_path(repo)
    assert ont.is_file()
    porcelain = _git(repo, "status", "--porcelain").stdout
    dirty = [line[3:] for line in porcelain.splitlines() if line.strip()]
    if ont.resolve().is_relative_to(repo.resolve()):
        assert dirty == [str(ont.resolve().relative_to(repo.resolve()))]
    else:
        assert dirty == []
        assert ont.resolve().is_relative_to(project_kg.default_state_store(repo).resolve())
