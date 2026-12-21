"""Live Preview manifest load, merge, validation, and local writers."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from switchbay import preview_manifest, statedir


def _ws(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def test_local_manifest_path_is_outside_workspace(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    path = preview_manifest.local_manifest_path(ws)
    assert path == statedir.workspace_state_dir(ws) / "config" / "preview.json"
    assert ws.resolve() not in path.resolve().parents
    assert preview_manifest.team_manifest_path(ws) == ws / ".workbench" / "preview.json"


def test_declare_server_keeps_git_repo_clean(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    (ws / "README.md").write_text("hi\n", encoding="utf-8")
    _git(ws, "init")
    _git(ws, "config", "user.email", "dev@example.test")
    _git(ws, "config", "user.name", "Dev")
    _git(ws, "add", "README.md")
    _git(ws, "commit", "-m", "init")
    before = _git(ws, "status", "--porcelain").stdout

    preview_manifest.declare_preview_server(ws, {
        "id": "web",
        "command": ["npm", "run", "dev", "--", "--port", "{port}"],
        "cwd": ".",
    })

    assert _git(ws, "status", "--porcelain").stdout == before == ""
    assert not (ws / ".workbench").exists()
    local = preview_manifest.local_manifest_path(ws)
    assert local.is_file()
    loaded = preview_manifest.load_preview_manifest(ws)
    assert [row["id"] for row in loaded.servers] == ["web"]
    assert loaded.servers[0]["declared_by"] == {"kind": "user"}
    assert loaded.servers[0]["title"] == "web"
    assert loaded.servers[0]["ready_path"] == "/"
    assert loaded.default_server_id == "web"
    assert loaded.idle_timeout_minutes == 15


def test_team_and_local_merge_override_and_append(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_json(preview_manifest.team_manifest_path(ws), {
        "idle_timeout_minutes": 30,
        "servers": [
            {"id": "web", "title": "Team web", "command": ["npm", "run", "dev"], "cwd": "."},
            {"id": "docs", "title": "Docs", "command": ["npm", "run", "docs"], "cwd": "."},
        ],
        "tabs": [
            {"id": "preview-web", "title": "Web", "target": {"type": "preview", "server": "web"}},
            {"id": "notes", "title": "Notes", "target": {"type": "file", "path": "README.md"}},
        ],
    })
    (ws / "README.md").write_text("n\n", encoding="utf-8")
    _write_json(preview_manifest.local_manifest_path(ws), {
        "idle_timeout_minutes": 5,
        "servers": [
            {"id": "web", "title": "Local web", "command": ["pnpm", "run", "dev"], "cwd": "."},
            {"id": "story", "title": "Story", "command": ["npm", "run", "storybook"], "cwd": "."},
        ],
        "tabs": [
            {"id": "preview-web", "title": "Local web tab", "target": {"type": "preview", "server": "web"}},
            {"id": "report", "title": "Report", "target": {"type": "report", "slug": "weekly"}},
        ],
    })

    loaded = preview_manifest.load_preview_manifest(ws)
    assert [row["id"] for row in loaded.servers] == ["web", "docs", "story"]
    assert loaded.servers[0]["title"] == "Local web"
    assert loaded.servers[0]["command"] == ["pnpm", "run", "dev"]
    assert loaded.servers[1]["title"] == "Docs"
    assert [row["id"] for row in loaded.tabs] == ["preview-web", "notes", "report"]
    assert loaded.tabs[0]["title"] == "Local web tab"
    assert loaded.idle_timeout_minutes == 5
    assert loaded.issues == []


def test_partial_valid_manifest_reports_field_and_reason(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_json(preview_manifest.local_manifest_path(ws), {
        "servers": [
            {"id": "good", "command": ["npm", "run", "dev"], "cwd": "."},
            {"id": "bad id", "command": ["npm", "run", "dev"], "cwd": "."},
            {"id": "escape", "command": ["npm", "run", "dev"], "cwd": "../outside"},
            {"title": "missing-id", "command": ["npm", "run", "x"], "cwd": "."},
        ],
        "tabs": [
            {"id": "ok-tab", "title": "Ok", "target": {"type": "preview", "server": "good"}},
            {"id": "bad-tab", "title": "Bad", "target": {"type": "file", "path": "../secret"}},
        ],
    })
    loaded = preview_manifest.load_preview_manifest(ws)
    assert [row["id"] for row in loaded.servers] == ["good"]
    assert [row["id"] for row in loaded.tabs] == ["ok-tab"]
    fields = {(issue.field, issue.entry_id, issue.source) for issue in loaded.issues}
    assert ("id", "bad id", "local") in fields
    assert ("cwd", "escape", "local") in fields
    assert ("id", None, "local") in fields
    assert ("target", "bad-tab", "local") in fields
    reasons = " ".join(issue.reason for issue in loaded.issues)
    assert "URL-safe" in reasons
    assert "inside the workspace" in reasons


def test_cwd_and_env_files_reject_traversal(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.env").write_text("SECRET=1\n", encoding="utf-8")
    (ws / "ok.env").write_text("OK=1\n", encoding="utf-8")

    with pytest.raises(preview_manifest.PreviewManifestError, match="cwd"):
        preview_manifest.declare_preview_server(ws, {
            "id": "web",
            "command": ["npm", "run", "dev"],
            "cwd": "../outside",
        })
    with pytest.raises(preview_manifest.PreviewManifestError, match="cwd"):
        preview_manifest.declare_preview_server(ws, {
            "id": "web",
            "command": ["npm", "run", "dev"],
            "cwd": str(outside),
        })
    with pytest.raises(preview_manifest.PreviewManifestError, match="env_files"):
        preview_manifest.declare_preview_server(ws, {
            "id": "web",
            "command": ["npm", "run", "dev"],
            "cwd": ".",
            "env_files": ["../outside/secret.env"],
        })

    link = ws / "leak"
    link.symlink_to(outside)
    with pytest.raises(preview_manifest.PreviewManifestError, match="cwd"):
        preview_manifest.declare_preview_server(ws, {
            "id": "web",
            "command": ["npm", "run", "dev"],
            "cwd": "leak",
        })

    declared = preview_manifest.declare_preview_server(ws, {
        "id": "web",
        "command": ["npm", "run", "dev"],
        "cwd": ".",
        "env_files": ["ok.env"],
    })
    assert declared["env_files"] == ["ok.env"]


def test_atomic_local_write_and_declared_by(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    declared = preview_manifest.declare_preview_server(
        ws,
        {"id": "web", "command": ["npm", "run", "dev"], "cwd": "."},
        declared_by={"kind": "agent", "thread_id": "thr_123"},
    )
    assert declared["declared_by"] == {"kind": "agent", "thread_id": "thr_123"}
    path = preview_manifest.local_manifest_path(ws)
    leftovers = list(path.parent.glob(".preview.json.*"))
    assert leftovers == []
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["servers"][0]["declared_by"]["thread_id"] == "thr_123"

    tab = preview_manifest.declare_custom_tab(
        ws,
        {
            "id": "game",
            "title": "Game",
            "target": {"type": "preview", "server": "web"},
        },
        declared_by={"kind": "user"},
    )
    assert tab["declared_by"] == {"kind": "user"}
    loaded = preview_manifest.load_preview_manifest(ws)
    assert loaded.tabs[0]["id"] == "game"
    assert not preview_manifest.team_manifest_path(ws).exists()


def test_share_with_team_is_explicit(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    preview_manifest.declare_preview_server(ws, {
        "id": "web",
        "command": ["npm", "run", "dev"],
        "cwd": ".",
    })
    assert not preview_manifest.team_manifest_path(ws).exists()
    written = preview_manifest.share_preview_manifest_with_team(ws)
    assert written == preview_manifest.team_manifest_path(ws)
    team = json.loads(written.read_text(encoding="utf-8"))
    assert team["servers"][0]["id"] == "web"
    leftovers = list(written.parent.glob(".preview.json.*"))
    assert leftovers == []


def test_multiple_defaults_are_reported_without_dropping_servers(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_json(preview_manifest.local_manifest_path(ws), {
        "servers": [
            {"id": "a", "command": ["npm", "run", "a"], "cwd": ".", "default": True},
            {"id": "b", "command": ["npm", "run", "b"], "cwd": ".", "default": True},
        ],
    })
    loaded = preview_manifest.load_preview_manifest(ws)
    assert [row["id"] for row in loaded.servers] == ["a", "b"]
    assert loaded.default_server_id is None
    assert any(
        issue.field == "default" and "multiple" in issue.reason
        for issue in loaded.issues
    )


def test_static_dir_server_does_not_require_command(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    (ws / "dist").mkdir()
    (ws / "dist" / "index.html").write_text("<html></html>\n", encoding="utf-8")
    declared = preview_manifest.declare_preview_server(ws, {
        "id": "static",
        "static_dir": "dist",
        "cwd": ".",
    })
    assert declared["static_dir"] == "dist"
    assert "command" not in declared


def test_share_rejects_symlinked_workbench_and_omits_env(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (ws / ".workbench").symlink_to(outside)
    preview_manifest.declare_preview_server(ws, {
        "id": "web",
        "command": ["npm", "run", "dev"],
        "cwd": ".",
        "env": {"SECRET": "s3cret"},
    })
    with pytest.raises(preview_manifest.PreviewManifestError, match="workbench"):
        preview_manifest.share_preview_manifest_with_team(ws)
    assert not (outside / "preview.json").exists()

    (ws / ".workbench").unlink()
    written = preview_manifest.share_preview_manifest_with_team(ws)
    team = json.loads(written.read_text(encoding="utf-8"))
    assert "env" not in team["servers"][0]
    assert "declared_by" not in team["servers"][0]
    local = json.loads(preview_manifest.local_manifest_path(ws).read_text(encoding="utf-8"))
    assert local["servers"][0]["env"] == {"SECRET": "s3cret"}


def test_declared_by_payload_cannot_spoof_provenance(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    declared = preview_manifest.declare_preview_server(
        ws,
        {
            "id": "web",
            "command": ["npm", "run", "dev"],
            "cwd": ".",
            "declared_by": {"kind": "user"},
        },
        declared_by={"kind": "agent", "thread_id": "thr_real"},
    )
    assert declared["declared_by"] == {"kind": "agent", "thread_id": "thr_real"}

    spoofed = preview_manifest.declare_preview_server(
        ws,
        {
            "id": "docs",
            "command": ["npm", "run", "docs"],
            "cwd": ".",
            "declared_by": {"kind": "agent", "thread_id": "spoof"},
        },
    )
    assert spoofed["declared_by"] == {"kind": "user"}


def test_team_multiple_defaults_report_team_source(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_json(preview_manifest.team_manifest_path(ws), {
        "servers": [
            {"id": "a", "command": ["npm", "run", "a"], "cwd": ".", "default": True},
            {"id": "b", "command": ["npm", "run", "b"], "cwd": ".", "default": True},
        ],
    })
    loaded = preview_manifest.load_preview_manifest(ws)
    assert loaded.default_server_id is None
    default_issues = [issue for issue in loaded.issues if issue.field == "default"]
    assert default_issues
    assert all(issue.source == "team" for issue in default_issues)


def test_reserved_unsafe_id_is_rejected(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    with pytest.raises(preview_manifest.PreviewManifestError, match="id"):
        preview_manifest.declare_preview_server(ws, {
            "id": "__proto__",
            "command": ["npm", "run", "dev"],
            "cwd": ".",
        })
