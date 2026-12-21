"""Runner classification, including Windows executable suffixes."""

from __future__ import annotations

import json
from pathlib import Path

from switchbay.preview_scripts import (
    MakeTarget,
    PackageScript,
    ScriptFiles,
    Unresolvable,
    classify_argv,
    runner_name,
)


def _ws(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "server.py").write_text("print('ok')\n", encoding="utf-8")
    (ws / "app.js").write_text("console.log('ok')\n", encoding="utf-8")
    (ws / "package.json").write_text(json.dumps({
        "scripts": {"dev": "echo hi"},
    }), encoding="utf-8")
    (ws / "Makefile").write_text("all:\n\t@echo hi\n", encoding="utf-8")
    return ws


def test_runner_name_strips_one_windows_suffix() -> None:
    assert runner_name("python.exe") == "python"
    assert runner_name("PYTHON.EXE") == "python"
    assert runner_name(r"C:\Python\python.EXE") == "python"
    assert runner_name("node.exe") == "node"
    assert runner_name("npm.cmd") == "npm"
    assert runner_name("pnpm.CMD") == "pnpm"
    assert runner_name("yarn.bat") == "yarn"
    assert runner_name("bun.BAT") == "bun"
    assert runner_name("make.exe") == "make"
    assert runner_name("python") == "python"
    assert runner_name("python.exe.bak") == "python.exe.bak"


def test_windows_python_and_node_suffixes_resolve_script_files(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    for argv0 in ("python.exe", "PYTHON.EXE", r"C:\Python312\python.EXE", "python3.exe"):
        invocation = classify_argv(ws, ws, [argv0, "server.py"])
        assert isinstance(invocation, ScriptFiles), argv0
        assert invocation.paths == ("server.py",)
    node = classify_argv(ws, ws, ["node.exe", "app.js"])
    assert isinstance(node, ScriptFiles)
    assert node.paths == ("app.js",)


def test_windows_package_manager_and_make_suffixes(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    npm = classify_argv(ws, ws, ["npm.cmd", "run", "dev"])
    assert isinstance(npm, PackageScript)
    assert npm.manager == "npm"
    assert npm.script == "dev"
    pnpm = classify_argv(ws, ws, ["pnpm.CMD", "run", "dev"])
    assert isinstance(pnpm, PackageScript)
    assert pnpm.manager == "pnpm"
    yarn = classify_argv(ws, ws, ["yarn.bat", "run", "dev"])
    assert isinstance(yarn, PackageScript)
    assert yarn.manager == "yarn"
    bun = classify_argv(ws, ws, ["bun.EXE", "run", "dev"])
    assert isinstance(bun, PackageScript)
    assert bun.manager == "bun"
    make = classify_argv(ws, ws, ["make.exe", "all"])
    assert isinstance(make, MakeTarget)
    assert make.target == "all"


def test_unknown_windows_runner_stays_unresolvable(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    invocation = classify_argv(ws, ws, ["npx.exe", "vite"])
    assert isinstance(invocation, Unresolvable)
