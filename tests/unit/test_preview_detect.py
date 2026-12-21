"""Filesystem Live Preview auto-detect: priority and lockfile managers."""

from __future__ import annotations

import json
from pathlib import Path

from switchbay import preview_detect


def _ws(tmp_path: Path) -> Path:
    ws = tmp_path / "app"
    ws.mkdir()
    return ws


def _write_package(ws: Path, scripts: dict[str, str]) -> None:
    (ws / "package.json").write_text(
        json.dumps({"name": "app", "scripts": scripts}),
        encoding="utf-8",
    )


def test_dev_script_beats_preview_and_static(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_package(ws, {"dev": "vite", "preview": "vite preview"})
    (ws / "dist").mkdir()
    (ws / "dist" / "index.html").write_text("dist\n", encoding="utf-8")
    (ws / "index.html").write_text("root\n", encoding="utf-8")
    detected = preview_detect.detect_preview_setup(ws)
    assert detected is not None
    assert detected.kind == "script"
    assert detected.script == "dev"
    assert detected.package_manager == "npm"
    assert detected.command == (
        "npm", "run", "dev", "--", "--port", "{port}", "--host", "127.0.0.1",
    )
    assert detected.cwd == "."
    assert detected.ready_path == "/"


def test_preview_script_used_when_dev_is_absent(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_package(ws, {"preview": "vite preview", "build": "vite build"})
    (ws / "dist").mkdir()
    (ws / "dist" / "index.html").write_text("dist\n", encoding="utf-8")
    detected = preview_detect.detect_preview_setup(ws)
    assert detected is not None
    assert detected.script == "preview"
    assert detected.command is not None
    assert detected.command[2] == "preview"


def test_lockfile_selects_package_manager(tmp_path: Path) -> None:
    cases = [
        ("pnpm-lock.yaml", "pnpm", ("pnpm", "run", "dev", "--port", "{port}", "--host", "127.0.0.1")),
        ("yarn.lock", "yarn", ("yarn", "run", "dev", "--port", "{port}", "--host", "127.0.0.1")),
        ("bun.lock", "bun", ("bun", "run", "dev", "--port", "{port}", "--host", "127.0.0.1")),
        ("bun.lockb", "bun", ("bun", "run", "dev", "--port", "{port}", "--host", "127.0.0.1")),
    ]
    for lockfile, manager, command in cases:
        ws = tmp_path / manager / lockfile.replace(".", "-")
        ws.mkdir(parents=True)
        _write_package(ws, {"dev": "vite"})
        (ws / lockfile).write_text("lock\n", encoding="utf-8")
        detected = preview_detect.detect_preview_setup(ws)
        assert detected is not None
        assert detected.package_manager == manager
        assert detected.command == command


def test_pnpm_lockfile_wins_over_yarn(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_package(ws, {"dev": "vite"})
    (ws / "pnpm-lock.yaml").write_text("lock\n", encoding="utf-8")
    (ws / "yarn.lock").write_text("lock\n", encoding="utf-8")
    detected = preview_detect.detect_preview_setup(ws)
    assert detected is not None
    assert detected.package_manager == "pnpm"


def test_static_priority_dist_then_build_then_root(tmp_path: Path) -> None:
    dist_ws = tmp_path / "dist-ws"
    dist_ws.mkdir()
    (dist_ws / "dist").mkdir()
    (dist_ws / "dist" / "index.html").write_text("d\n", encoding="utf-8")
    (dist_ws / "build").mkdir()
    (dist_ws / "build" / "index.html").write_text("b\n", encoding="utf-8")
    (dist_ws / "index.html").write_text("r\n", encoding="utf-8")
    dist = preview_detect.detect_preview_setup(dist_ws)
    assert dist is not None
    assert dist.kind == "static"
    assert dist.static_dir == "dist"

    build_ws = tmp_path / "build-ws"
    build_ws.mkdir()
    (build_ws / "build").mkdir()
    (build_ws / "build" / "index.html").write_text("b\n", encoding="utf-8")
    (build_ws / "index.html").write_text("r\n", encoding="utf-8")
    build = preview_detect.detect_preview_setup(build_ws)
    assert build is not None
    assert build.static_dir == "build"

    root_ws = tmp_path / "root-ws"
    root_ws.mkdir()
    (root_ws / "index.html").write_text("r\n", encoding="utf-8")
    root = preview_detect.detect_preview_setup(root_ws)
    assert root is not None
    assert root.kind == "static"
    assert root.static_dir == "."


def test_package_json_without_dev_or_preview_falls_through(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_package(ws, {"build": "vite build", "test": "vitest"})
    (ws / "index.html").write_text("r\n", encoding="utf-8")
    detected = preview_detect.detect_preview_setup(ws)
    assert detected is not None
    assert detected.kind == "static"
    assert detected.static_dir == "."


def test_empty_workspace_returns_none(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    (ws / "README.md").write_text("hi\n", encoding="utf-8")
    assert preview_detect.detect_preview_setup(ws) is None


def test_detect_does_not_execute_package_scripts(tmp_path: Path, monkeypatch) -> None:
    ws = _ws(tmp_path)
    marker = tmp_path / "ran"
    _write_package(ws, {"dev": f"touch {marker}"})

    def boom(*_a, **_k):
        raise AssertionError("detection must not execute commands")

    monkeypatch.setattr("subprocess.run", boom)
    monkeypatch.setattr("subprocess.Popen", boom)
    monkeypatch.setattr("os.system", boom)
    detected = preview_detect.detect_preview_setup(ws)
    assert detected is not None
    assert detected.script == "dev"
    assert not marker.exists()
