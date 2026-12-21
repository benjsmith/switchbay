"""Workspace Overview endpoint, read-only git branch, and Open Editor."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import threading
from pathlib import Path
from urllib.parse import quote

import pytest
from aiohttp.test_utils import TestClient, TestServer

from switchbay import (
    app_settings,
    conversations,
    daemon,
    external_editor,
    gitinfo,
    workspaces,
)
from switchbay.httpapi.workspace_files import _compose_mode


def _workspace_files(ws: Path) -> set[str]:
    found: set[str] = set()
    for path in ws.rglob("*"):
        if path.is_file():
            found.add(str(path.relative_to(ws)))
    return found


def _git(ws: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(ws), *args],
        capture_output=True, text=True, check=True,
        env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"},
    )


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


def test_plain_compose_lands_on_overview(tmp_path: Path) -> None:
    ws = tmp_path / "plain"
    ws.mkdir()
    composed = _compose_mode(ws)
    ids = [t.get("id") for t in composed["tabs"]]
    assert ids[0] == "overview"
    assert "projects" in ids and "agents" in ids


def test_wiki_compose_keeps_graph_first_and_includes_overview(tmp_path: Path) -> None:
    ws = tmp_path / "kb"
    (ws / "wiki").mkdir(parents=True)
    composed = _compose_mode(ws)
    ids = [t.get("id") for t in composed["tabs"]]
    assert ids[0] == "graph"
    assert "overview" in ids


def test_self_heal_inserts_overview_first_on_existing_plain_mode(tmp_path: Path) -> None:
    ws = tmp_path / "plain"
    ws.mkdir()
    from switchbay import modestore
    modestore.save(ws, {
        "name": "default",
        "tabs": [
            {"id": "projects", "title": "Projects", "kind": "projects"},
            {"id": "agents", "title": "Agents", "kind": "agents"},
        ],
        "model_ladder": {},
        "workspace_kind": "plain",
        "wiki": {"enabled": False},
    })
    composed = _compose_mode(ws)
    ids = [t.get("id") for t in composed["tabs"]]
    assert ids[0] == "overview"


def test_git_branch_non_git_folder_is_none(tmp_path: Path) -> None:
    ws = tmp_path / "nongit"
    ws.mkdir()
    (ws / "README.md").write_text("x\n", encoding="utf-8")
    assert gitinfo.current_branch(ws) is None


def test_git_branch_reads_head_without_status(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    _git(ws, "init", "-b", "overview-branch")
    (ws / "README.md").write_text("x\n", encoding="utf-8")
    _git(ws, "add", "README.md")
    _git(ws, "commit", "-m", "init")
    before = _git(ws, "status", "--porcelain").stdout
    files_before = _workspace_files(ws)
    assert gitinfo.current_branch(ws) == "overview-branch"
    after = _git(ws, "status", "--porcelain").stdout
    assert before == after == ""
    assert _workspace_files(ws) == files_before


def test_git_branch_detached_head_returns_short_sha(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    _git(ws, "init", "-b", "main")
    (ws / "README.md").write_text("x\n", encoding="utf-8")
    _git(ws, "add", "README.md")
    _git(ws, "commit", "-m", "init")
    sha = _git(ws, "rev-parse", "HEAD").stdout.strip()
    _git(ws, "checkout", "--detach", "HEAD")
    assert gitinfo.current_branch(ws) == sha[:7]


def test_editor_external_rejects_bool_and_unknown_preset(home: Path) -> None:
    with pytest.raises(external_editor.EditorError):
        external_editor.normalize_config(True)
    with pytest.raises(external_editor.EditorError):
        external_editor.normalize_config({"preset": True})
    with pytest.raises(external_editor.EditorError):
        external_editor.normalize_config({"preset": "emacs"})
    saved = app_settings.set_editor_external({"preset": "cursor"})
    assert saved["preset"] == "cursor"
    assert app_settings.get_editor_external()["preset"] == "cursor"


def test_custom_command_rejects_shell_injection() -> None:
    with pytest.raises(external_editor.EditorError):
        external_editor.normalize_config({
            "preset": "custom",
            "command": "code; rm -rf /",
        })
    with pytest.raises(external_editor.EditorError):
        external_editor.normalize_config({
            "preset": "custom",
            "command": "code && evil",
        })
    with pytest.raises(external_editor.EditorError):
        external_editor.normalize_config({
            "preset": "custom",
            "url": "javascript:alert(1)//{path}",
        })


@pytest.mark.asyncio
async def test_overview_endpoint_git_and_non_git_leave_status_clean(home: Path) -> None:
    git_ws = home / "git-ws"
    git_ws.mkdir()
    (git_ws / "README.md").write_text("git\n", encoding="utf-8")
    _git(git_ws, "init", "-b", "topic")
    _git(git_ws, "add", "README.md")
    _git(git_ws, "commit", "-m", "init")
    workspaces.register(git_ws)

    plain = home / "plain-ws"
    plain.mkdir()
    (plain / "notes.txt").write_text("n\n", encoding="utf-8")
    workspaces.register(plain, set_active=False)

    git_files = _workspace_files(git_ws)
    git_status = _git(git_ws, "status", "--porcelain").stdout
    plain_files = _workspace_files(plain)

    app = daemon.build_app(git_ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            git_resp = await client.get("/api/workspaces/overview")
            assert git_resp.status == 200
            git_body = await git_resp.json()
            assert git_body["name"] == "git-ws"
            assert git_body["path"] == str(git_ws.resolve())
            assert git_body["git_branch"] == "topic"
            assert git_body["wiki"]["enabled"] is False
            assert git_body["preview_servers"] == []
            assert git_body["active_runs"] == []
            for banned in ("commits", "commit_count", "diff", "issues", "activity"):
                assert banned not in git_body

            plain_resp = await client.get(
                "/api/workspaces/overview", params={"workspace": str(plain)},
            )
            assert plain_resp.status == 200
            plain_body = await plain_resp.json()
            assert plain_body["name"] == "plain-ws"
            assert plain_body["git_branch"] is None
            assert plain_body["wiki"] == {"enabled": False, "location": None}

    assert _workspace_files(git_ws) == git_files
    assert _git(git_ws, "status", "--porcelain").stdout == git_status == ""
    assert _workspace_files(plain) == plain_files
    assert not (plain / ".git").exists()
    assert not (plain / ".workbench").exists()


@pytest.mark.asyncio
async def test_overview_lists_active_runs_for_this_workspace(home: Path) -> None:
    ws = home / "runs-ws"
    ws.mkdir()
    other = home / "other-ws"
    other.mkdir()
    workspaces.register(ws)
    workspaces.register(other, set_active=False)

    app = daemon.build_app(ws)
    app.on_startup.clear()
    app["runs"] = {
        "r1": {
            "run_id": "r1",
            "thread_id": "thread-a",
            "status": "running",
            "workspace": str(ws),
        },
        "r2": {
            "run_id": "r2",
            "thread_id": "thread-b",
            "status": "done",
            "workspace": str(ws),
        },
        "r3": {
            "run_id": "r3",
            "thread_id": "thread-c",
            "status": "running",
            "workspace": str(other),
        },
    }
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.get("/api/workspaces/overview")
            assert resp.status == 200
            body = await resp.json()
    ids = [row["thread_id"] for row in body["active_runs"]]
    assert ids == ["thread-a"]
    assert body["active_runs"][0]["status"] == "running"


@pytest.mark.asyncio
async def test_settings_editor_external_round_trip_and_rejects_bool(home: Path) -> None:
    ws = home / "settings-ws"
    ws.mkdir()
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            bad = await client.post("/api/settings", json={"editor": {"external": True}})
            assert bad.status == 400
            bad_preset = await client.post(
                "/api/settings", json={"editor": {"external": {"preset": True}}},
            )
            assert bad_preset.status == 400
            ok = await client.post(
                "/api/settings",
                json={"editor": {"external": {"preset": "vscode"}}},
            )
            assert ok.status == 200
            body = await ok.json()
            assert body["editor"]["external"]["preset"] == "vscode"
            got = await (await client.get("/api/settings")).json()
            assert got["editor"]["external"]["preset"] == "vscode"


@pytest.mark.asyncio
async def test_open_editor_unconfigured_unregistered_injection_and_launch(
    home: Path, monkeypatch, tmp_path: Path,
) -> None:
    ws = home / "edit-ws"
    ws.mkdir()
    workspaces.register(ws)
    outsider = home / "outsider"
    outsider.mkdir()

    launched: list[list[str]] = []

    class FakeProc:
        pid = 4242

        async def wait(self) -> int:
            return 0

    async def fake_exec(*argv, **kwargs):
        launched.append([str(a) for a in argv])
        assert kwargs.get("start_new_session") is True
        return FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    cursor_bin = str(tmp_path / "bin" / "cursor")
    monkeypatch.setattr(external_editor.sys, "platform", "linux")

    def which_with_cursor(name: str):
        if name == "cursor":
            return cursor_bin
        if name == "xdg-open":
            return "/usr/bin/xdg-open"
        return None

    monkeypatch.setattr(external_editor.shutil, "which", which_with_cursor)

    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            missing = await client.post("/api/workspaces/open-editor", json={})
            assert missing.status == 409

            inject = await client.post(
                "/api/settings",
                json={"editor": {"external": {
                    "preset": "custom",
                    "command": "cursor; touch pwned",
                }}},
            )
            assert inject.status == 400

            unreg = await client.post(
                "/api/workspaces/open-editor", json={"path": str(outsider)},
            )
            assert unreg.status == 404

            save = await client.post(
                "/api/settings",
                json={"editor": {"external": {"preset": "cursor"}}},
            )
            assert save.status == 200

            launched.clear()
            opened = await client.post("/api/workspaces/open-editor", json={})
            assert opened.status == 200
            body = await opened.json()
            assert body["ok"] is True
            assert body["method"] == "argv"
            assert launched, "editor launch must spawn a process"
            assert launched[0][0] == cursor_bin
            assert launched[0][1] == str(ws.resolve())
            assert all(";" not in part for part in launched[0])

            def which_without_cursor(name: str):
                if name == "xdg-open":
                    return "/usr/bin/xdg-open"
                return None

            monkeypatch.setattr(external_editor.shutil, "which", which_without_cursor)
            launched.clear()
            gone = await client.post("/api/workspaces/open-editor", json={})
            assert gone.status == 200
            gone_body = await gone.json()
            assert gone_body["method"] == "url"
            assert launched, "URL fallback must spawn the opener"
            assert launched[0][0] == "/usr/bin/xdg-open"
            assert launched[0][1] == "cursor://file/" + quote(str(ws.resolve()), safe="/:")


@pytest.mark.asyncio
async def test_win32_url_launch_uses_startfile(monkeypatch, tmp_path: Path) -> None:
    ws = tmp_path / "win-ws"
    ws.mkdir()
    started: list[str] = []
    spawned: list[tuple] = []

    def fake_startfile(url: str) -> None:
        started.append(url)

    async def fake_exec(*argv, **kwargs):
        spawned.append(argv)
        raise AssertionError("win32 URL launch must not spawn a subprocess")

    monkeypatch.setattr(external_editor.sys, "platform", "win32")
    monkeypatch.setattr(external_editor.shutil, "which", lambda name: None)
    monkeypatch.setattr(external_editor.os, "startfile", fake_startfile, raising=False)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    result = await external_editor.launch({"preset": "cursor"}, ws)
    expected = "cursor://file/" + quote(str(ws), safe="/:")
    assert result["ok"] is True
    assert result["method"] == "url"
    assert started == [expected]
    assert spawned == []


@pytest.mark.asyncio
async def test_open_editor_missing_custom_binary_is_404(
    home: Path, monkeypatch, tmp_path: Path,
) -> None:
    ws = home / "missing-bin"
    ws.mkdir()
    workspaces.register(ws)
    app_settings.set_editor_external({
        "preset": "custom",
        "command": "definitely-not-an-editor {path}",
    })
    monkeypatch.setenv("PATH", str(tmp_path / "no-editors"))
    (tmp_path / "no-editors").mkdir()

    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.post("/api/workspaces/open-editor", json={})
            assert resp.status == 404
            body = await resp.json()
            assert "not found" in body["error"]


def test_settings_update_refuses_corrupt_file(home: Path) -> None:
    path = app_settings._path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    before = path.read_text(encoding="utf-8")
    with pytest.raises(app_settings.SettingsFileUnreadable):
        app_settings.set_editor_external({"preset": "cursor"})
    assert path.read_text(encoding="utf-8") == before


def test_concurrent_settings_setters_keep_both_updates(home: Path) -> None:
    errors: list[BaseException] = []

    def write_editor() -> None:
        try:
            app_settings.set_editor_external({"preset": "zed"})
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def write_wiki() -> None:
        try:
            app_settings.set_wiki_health_checks(False)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=write_editor),
        threading.Thread(target=write_wiki),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    data = json.loads(app_settings._path().read_text(encoding="utf-8"))
    assert data["editor"]["external"]["preset"] == "zed"
    assert data["wiki_health_checks"] is False


def test_invalid_saved_editor_is_surfaced(home: Path) -> None:
    path = app_settings._path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "editor": {"external": {"preset": "emacs"}},
    }), encoding="utf-8")
    cfg, error = app_settings.read_editor_external()
    assert cfg["preset"] is None
    assert error is not None and "invalid" in error
    with pytest.raises(external_editor.EditorError):
        app_settings.get_editor_external()


def test_url_scheme_allowlist_rejects_non_ide_schemes() -> None:
    for scheme in ("file", "smb", "ssh", "http", "https", "ms-settings"):
        with pytest.raises(external_editor.EditorError):
            external_editor.normalize_config({
                "preset": "custom",
                "url": f"{scheme}://file/{{path}}",
            })
    ok = external_editor.normalize_config({
        "preset": "custom",
        "url": "vscode://file/{path}",
    })
    assert ok["url"] == "vscode://file/{path}"


def test_bare_binary_does_not_use_cwd_file(tmp_path: Path, monkeypatch) -> None:
    cwd_bin = tmp_path / "cursor"
    cwd_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(external_editor.shutil, "which", lambda _name: None)
    with pytest.raises(external_editor.EditorError) as caught:
        external_editor.resolve_launch(
            {"preset": "custom", "command": "cursor {path}", "url": None},
            tmp_path,
        )
    assert caught.value.status == 404


def test_drive_relative_binary_is_not_absolute(monkeypatch) -> None:
    monkeypatch.setattr(external_editor.os, "name", "nt")
    assert external_editor._is_absolute_binary("C:foo") is False
    assert external_editor._is_absolute_binary(r"C:\Tools\cursor.exe") is True
    assert external_editor._is_absolute_binary("C:/Tools/cursor.exe") is True
    assert external_editor._is_absolute_binary(r"\\server\share\cursor.exe") is True


def test_gitdir_pointer_requires_real_git_dir(tmp_path: Path) -> None:
    ws = tmp_path / "wt"
    ws.mkdir()
    decoy = tmp_path / "not-git"
    decoy.mkdir()
    (ws / ".git").write_text(f"gitdir: {decoy}\n", encoding="utf-8")
    assert gitinfo.git_dir(ws) is None
    assert gitinfo.current_branch(ws) is None


@pytest.mark.asyncio
async def test_corrupt_settings_post_leaves_file_untouched(home: Path) -> None:
    ws = home / "corrupt-settings"
    ws.mkdir()
    path = app_settings._path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.post(
                "/api/settings",
                json={"editor": {"external": {"preset": "cursor"}}},
            )
            assert resp.status == 409
    assert path.read_text(encoding="utf-8") == "{broken"


@pytest.mark.asyncio
async def test_settings_get_and_open_editor_surface_invalid_saved_editor(
    home: Path,
) -> None:
    ws = home / "bad-editor"
    ws.mkdir()
    workspaces.register(ws)
    path = app_settings._path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "editor": {"external": {"preset": "emacs"}},
    }), encoding="utf-8")
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            got = await (await client.get("/api/settings")).json()
            assert "invalid" in got["editor"]["error"]
            opened = await client.post("/api/workspaces/open-editor", json={})
            assert opened.status == 409
            body = await opened.json()
            assert "invalid" in body["error"]


@pytest.mark.asyncio
async def test_open_editor_rejects_non_string_path(home: Path) -> None:
    ws = home / "path-type"
    ws.mkdir()
    workspaces.register(ws)
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.post(
                "/api/workspaces/open-editor", json={"path": 1},
            )
            assert resp.status == 400
            body = await resp.json()
            assert "string" in body["error"]

            bad = await client.post(
                "/api/workspaces/open-editor",
                data="{not json",
                headers={"Content-Type": "application/json"},
            )
            assert bad.status == 400
            bad_body = await bad.json()
            assert bad_body["error"] == "invalid json"


@pytest.mark.asyncio
async def test_settings_post_validates_editor_before_other_writes(home: Path) -> None:
    ws = home / "editor-first"
    ws.mkdir()
    app_settings.set_wiki_health_checks(True)
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.post("/api/settings", json={
                "wiki_health_checks": False,
                "editor": {"external": True},
            })
            assert resp.status == 400
    assert app_settings.get_wiki_health_checks() is True


@pytest.mark.asyncio
async def test_wiki_enable_reports_viewer_start_failure(
    home: Path, monkeypatch,
) -> None:
    ws = home / "viewer-fail"
    ws.mkdir()
    workspaces.register(ws)

    async def fake_setup(path: Path):
        wiki = Path(path) / "wiki"
        wiki.mkdir(parents=True, exist_ok=True)
        (wiki / "index.md").write_text("# Wiki\n", encoding="utf-8")
        return True, "ok"

    def fake_start(_workspace: Path):
        return {"ok": False, "error": "viewer boom"}

    monkeypatch.setattr(
        "switchbay.httpapi.workspaces_open.cebridge.setup", fake_setup,
    )
    monkeypatch.setattr(
        "switchbay.httpapi.workspaces_open.ce_viewer_supervisor.start",
        fake_start,
    )
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.post(
                "/api/workspaces/wiki", json={"enabled": True},
            )
            assert resp.status == 200
            body = await resp.json()
            assert body["ok"] is True
            assert body["viewer_started"] is False
            assert body["viewer_error"] == "viewer boom"


@pytest.mark.asyncio
async def test_overview_with_synced_conversations_db_leaves_git_clean(
    home: Path,
) -> None:
    ws = home / "git-db"
    ws.mkdir()
    (ws / "README.md").write_text("git\n", encoding="utf-8")
    (ws / ".gitignore").write_text(".workbench/\n", encoding="utf-8")
    _git(ws, "init", "-b", "db-branch")
    _git(ws, "add", "README.md", ".gitignore")
    _git(ws, "commit", "-m", "init")
    workspaces.register(ws)
    app_settings.set_rail_history_local(False)
    conversations.new_thread(ws, "Hello thread")
    files_before = _workspace_files(ws)
    status_before = _git(ws, "status", "--porcelain").stdout

    app = daemon.build_app(ws)
    app.on_startup.clear()
    app["runs"] = {
        "r1": {
            "run_id": "r1",
            "thread_id": "missing-title",
            "status": "running",
            "workspace": str(ws),
        },
    }
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.get("/api/workspaces/overview")
            assert resp.status == 200
            body = await resp.json()
            assert body["git_branch"] == "db-branch"
            assert body["active_runs"][0]["thread_id"] == "missing-title"

    assert _git(ws, "status", "--porcelain").stdout == status_before == ""
    assert _workspace_files(ws) == files_before
