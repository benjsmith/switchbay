"""Typed custom-tab targets, unbound migration, and rebind API."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from switchbay import daemon, modestore, preview_manifest, tab_targets, tabstore
from switchbay.httpapi.workspace_files import _compose_mode


def _write_mode(ws: Path, tabs: list[dict], **extra) -> Path:
    path = ws / ".workbench" / "mode.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"name": "test", "tabs": tabs, "model_ladder": {}, **extra}
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _legacy_tabs() -> list[dict]:
    return [
        {"id": "graph", "title": "Graph", "kind": "graph"},
        {"id": "game", "title": "Game", "kind": "custom", "source": "user"},
        {"id": "agents", "title": "Agents", "kind": "agents"},
        {"id": "notes", "title": "Notes", "kind": "custom", "source": "user"},
    ]


def test_parse_all_three_target_types() -> None:
    assert tab_targets.parse_target({"type": "preview", "server": "game"}) == {
        "type": "preview", "server": "game",
    }
    assert tab_targets.parse_target({"type": "file", "path": "dist/game.html"}) == {
        "type": "file", "path": "dist/game.html",
    }
    assert tab_targets.parse_target({"type": "report", "slug": "weekly"}) == {
        "type": "report", "slug": "weekly",
    }


def test_file_target_rejects_path_traversal(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ok.txt").write_text("ok\n", encoding="utf-8")
    for bad in ("../secret.txt", "dist/../../etc/passwd", "/etc/passwd", "C:/Windows/x"):
        with pytest.raises(tab_targets.TargetValidationError):
            tab_targets.parse_target({"type": "file", "path": bad})
        assert tab_targets.resolve_workspace_file(ws, bad) is None
    resolved = tab_targets.resolve_workspace_file(ws, "ok.txt")
    assert resolved is not None
    assert resolved == (ws / "ok.txt").resolve()


def test_legacy_unbound_tabs_keep_strip_position(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "wiki").mkdir()
    _write_mode(ws, _legacy_tabs())
    mode = modestore.load(ws)
    ids = [t.get("id") for t in mode["tabs"]]
    assert ids.index("game") < ids.index("notes")
    composed = _compose_mode(ws)
    composed_ids = [t.get("id") for t in composed["tabs"]]
    assert "game" in composed_ids and "notes" in composed_ids
    assert composed_ids.index("game") < composed_ids.index("notes")
    game = next(t for t in composed["tabs"] if t.get("id") == "game")
    notes = next(t for t in composed["tabs"] if t.get("id") == "notes")
    assert "target" not in game
    assert game["target_status"]["state"] == "unbound"
    assert game["target_status"]["reason"] == "No target bound"
    assert notes["target_status"]["state"] == "unbound"


def test_resolve_bound_and_broken_targets(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "wiki").mkdir()
    dist = ws / "dist"
    dist.mkdir()
    (dist / "game.html").write_text("<h1>game</h1>\n", encoding="utf-8")
    report = ws / "reports" / "weekly"
    report.mkdir(parents=True)
    (report / "index.html").write_text("<p>weekly</p>\n", encoding="utf-8")
    _write_mode(
        ws,
        [
            {"id": "graph", "title": "Graph", "kind": "graph"},
            {
                "id": "file-tab", "title": "File", "kind": "custom", "source": "user",
                "target": {"type": "file", "path": "dist/game.html"},
            },
            {
                "id": "missing-file", "title": "Missing", "kind": "custom", "source": "user",
                "target": {"type": "file", "path": "dist/gone.html"},
            },
            {
                "id": "preview-tab", "title": "Preview", "kind": "custom", "source": "user",
                "target": {"type": "preview", "server": "game"},
            },
            {
                "id": "report-tab", "title": "Report", "kind": "custom", "source": "user",
                "target": {"type": "report", "slug": "weekly"},
            },
            {
                "id": "missing-report", "title": "No report", "kind": "custom",
                "source": "user",
                "target": {"type": "report", "slug": "absent"},
            },
        ],
    )
    preview_manifest.declare_preview_server(ws, {
        "id": "game",
        "title": "Game",
        "command": ["python", "-m", "http.server", "{port}"],
        "cwd": ".",
    })
    composed = {t["id"]: t for t in _compose_mode(ws)["tabs"] if isinstance(t, dict)}
    assert composed["file-tab"]["target_status"]["state"] == "bound"
    assert composed["missing-file"]["target_status"]["reason"] == "File not found: `dist/gone.html`"
    assert composed["preview-tab"]["target_status"]["state"] == "bound"
    assert composed["report-tab"]["target_status"]["state"] == "bound"
    assert composed["missing-report"]["target_status"]["reason"] == "Report not found: `absent`"

    missing = tmp_path / "missing-preview"
    missing.mkdir()
    (missing / "wiki").mkdir()
    _write_mode(
        missing,
        [{
            "id": "preview-tab", "title": "Preview", "kind": "custom", "source": "user",
            "target": {"type": "preview", "server": "game"},
        }],
    )
    status = tab_targets.resolve_target(missing, {
        "id": "preview-tab", "title": "Preview", "kind": "custom",
        "target": {"type": "preview", "server": "game"},
    })
    assert status["reason"] == "Preview server `game` is not configured"


def test_rebind_uses_locked_update(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "wiki").mkdir()
    (ws / "readme.txt").write_text("hi\n", encoding="utf-8")
    _write_mode(ws, _legacy_tabs())
    tab = tabstore.bind_custom_tab_target(
        ws, "game", {"type": "file", "path": "readme.txt"},
    )
    assert tab is not None
    assert tab["target"] == {"type": "file", "path": "readme.txt"}
    saved = json.loads((ws / ".workbench" / "mode.json").read_text(encoding="utf-8"))
    game = next(t for t in saved["tabs"] if t["id"] == "game")
    notes = next(t for t in saved["tabs"] if t["id"] == "notes")
    assert game["target"]["path"] == "readme.txt"
    assert "target" not in notes
    ids = [t["id"] for t in saved["tabs"]]
    assert ids.index("game") < ids.index("notes")


def test_corrupt_mode_json_is_not_overwritten(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    path = ws / ".workbench" / "mode.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(modestore.ModeFileUnreadable):
        tabstore.bind_custom_tab_target(
            ws, "game", {"type": "file", "path": "readme.txt"},
        )
    with pytest.raises(modestore.ModeFileUnreadable):
        tabstore.remove_custom_tab(ws, "game")
    assert path.read_text(encoding="utf-8") == "{not json"


def test_concurrent_rebind_keeps_both_tabs(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "wiki").mkdir()
    (ws / "a.txt").write_text("a\n", encoding="utf-8")
    (ws / "b.txt").write_text("b\n", encoding="utf-8")
    _write_mode(ws, _legacy_tabs())
    errors: list[BaseException] = []

    def bind(tab_id: str, path: str) -> None:
        try:
            tabstore.bind_custom_tab_target(
                ws, tab_id, {"type": "file", "path": path},
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    for _ in range(8):
        _write_mode(ws, _legacy_tabs())
        threads = [
            threading.Thread(target=bind, args=("game", "a.txt")),
            threading.Thread(target=bind, args=("notes", "b.txt")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []
        saved = json.loads((ws / ".workbench" / "mode.json").read_text(encoding="utf-8"))
        by_id = {t["id"]: t for t in saved["tabs"]}
        assert by_id["game"]["target"]["path"] == "a.txt"
        assert by_id["notes"]["target"]["path"] == "b.txt"


@pytest.mark.asyncio
async def test_api_rebind_validation_and_corrupt_mode(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "wiki").mkdir()
    (ws / "dist").mkdir()
    (ws / "dist" / "game.html").write_text("<p>ok</p>\n", encoding="utf-8")
    _write_mode(ws, _legacy_tabs())

    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            listed = await client.get("/api/tabs/custom")
            assert listed.status == 200
            body = await listed.json()
            ids = [t["id"] for t in body["tabs"]]
            assert ids == ["game", "notes"]
            assert body["preview_servers"] == []
            assert body["tabs"][0]["target_status"]["reason"] == "No target bound"

            bad = await client.post(
                "/api/tabs/custom/bind",
                json={"tab_id": "game", "target": {"type": "file", "path": "../x"}},
            )
            assert bad.status == 400

            extra = await client.post(
                "/api/tabs/custom/bind",
                json={
                    "tab_id": "game",
                    "target": {"type": "preview", "server": "game", "path": "x"},
                },
            )
            assert extra.status == 400

            ok = await client.post(
                "/api/tabs/custom/bind",
                json={
                    "tab_id": "game",
                    "target": {"type": "file", "path": "dist/game.html"},
                },
            )
            assert ok.status == 200
            bound = await ok.json()
            assert bound["tab"]["target"]["path"] == "dist/game.html"
            assert bound["target_status"]["state"] == "bound"

            preview = await client.post(
                "/api/tabs/custom/bind",
                json={
                    "tab_id": "notes",
                    "target": {"type": "preview", "server": "game"},
                },
            )
            assert preview.status == 200
            preview_body = await preview.json()
            assert preview_body["target_status"]["reason"] == (
                "Preview server `game` is not configured"
            )

            report = await client.post(
                "/api/tabs/custom/bind",
                json={
                    "tab_id": "notes",
                    "target": {"type": "report", "slug": "weekly"},
                },
            )
            assert report.status == 200

            mode = await (await client.get("/api/mode")).json()
            mode_ids = [t["id"] for t in mode["tabs"]]
            assert mode_ids.index("game") < mode_ids.index("notes")

    path = ws / ".workbench" / "mode.json"
    path.write_text("{not json", encoding="utf-8")
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.post(
                "/api/tabs/custom/bind",
                json={
                    "tab_id": "game",
                    "target": {"type": "file", "path": "dist/game.html"},
                },
            )
            assert resp.status == 409
            err = await resp.json()
            assert err["error"] == "mode.json unreadable"
            remove = await client.post(
                "/api/tabs/custom/remove", json={"tab_id": "game"},
            )
            assert remove.status == 409
    assert path.read_text(encoding="utf-8") == "{not json"


@pytest.mark.asyncio
async def test_api_remove_custom_tab(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "wiki").mkdir()
    _write_mode(ws, _legacy_tabs())
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.post(
                "/api/tabs/custom/remove", json={"tab_id": "game"},
            )
            assert resp.status == 200
            listed = await (await client.get("/api/tabs/custom")).json()
            assert [t["id"] for t in listed["tabs"]] == ["notes"]
            mode = await (await client.get("/api/mode")).json()
            ids = [t["id"] for t in mode["tabs"]]
            assert "game" not in ids
            assert "notes" in ids
