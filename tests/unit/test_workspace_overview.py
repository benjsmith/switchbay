"""Workspace Overview endpoint, read-only git branch, and Open Editor."""

from __future__ import annotations

import asyncio
import os
import stat
import subprocess
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from switchbay import app_settings, daemon, external_editor, gitinfo, workspaces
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

    bindir = tmp_path / "bin"
    bindir.mkdir()
    cursor = bindir / "cursor"
    cursor.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    cursor.chmod(cursor.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))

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
            assert launched[0][0].endswith("cursor")
            assert launched[0][1] == str(ws.resolve())
            assert all(";" not in part for part in launched[0])

            monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
            (tmp_path / "empty-bin").mkdir(exist_ok=True)
            gone = await client.post("/api/workspaces/open-editor", json={})
            # cursor preset falls back to a URL when the binary is missing
            assert gone.status in (200, 404)
            if gone.status == 200:
                gone_body = await gone.json()
                assert gone_body["method"] == "url"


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
