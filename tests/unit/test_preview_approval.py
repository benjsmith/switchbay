"""Exact-command Live Preview approval: fingerprints, scripts, store."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from switchbay import preview_approval, statedir


def _ws(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


def _entry(**overrides) -> dict:
    row = {
        "id": "web",
        "command": ["npm", "run", "dev"],
        "cwd": ".",
    }
    row.update(overrides)
    return row


def _write_package(ws: Path, scripts: dict[str, str]) -> None:
    (ws / "package.json").write_text(
        json.dumps({"name": "app", "scripts": scripts}),
        encoding="utf-8",
    )


def test_approvals_are_stored_outside_the_repo(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_package(ws, {"dev": "vite"})
    path = preview_approval.approvals_path(ws)
    assert path == statedir.workspace_state_dir(ws) / "preview" / "approvals.json"
    preview_approval.record_approval(ws, _entry(), "allow_always")
    assert path.is_file()
    assert ws.resolve() not in path.resolve().parents
    assert not (ws / ".workbench").exists()
    assert not (ws / "approvals.json").exists()


def test_exact_argv_is_not_prefix_matched(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_package(ws, {"dev": "vite"})
    preview_approval.record_approval(ws, _entry(), "allow_always")
    approved = preview_approval.check_approval(ws, _entry())
    assert approved.status == "approved"

    extended = _entry(command=["npm", "run", "dev", "--", "--eval", "process.exit(1)"])
    decision = preview_approval.check_approval(ws, extended)
    assert decision.status == "needs_approval"
    assert "argv changed" in decision.changes


def test_placeholders_are_kept_verbatim_in_the_fingerprint(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_package(ws, {"dev": "vite --port {port}"})
    templated = _entry(command=["npm", "run", "dev", "--", "--port", "{port}"])
    preview_approval.record_approval(ws, templated, "allow_always")
    concrete = _entry(command=["npm", "run", "dev", "--", "--port", "5173"])
    decision = preview_approval.check_approval(ws, concrete)
    assert decision.status == "needs_approval"
    assert "argv changed" in decision.changes
    same = preview_approval.check_approval(ws, templated)
    assert same.status == "approved"


def test_npm_recursive_script_hashing_and_lifecycle(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_package(ws, {
        "predev": "npm run build",
        "dev": "vite",
        "build": "tsc && vite build",
    })
    resolved = preview_approval.resolve_command(ws, _entry())
    assert resolved.resolvable is True
    assert "dev" in resolved.resolved_scripts
    assert "predev" in resolved.resolved_scripts
    assert "build" in resolved.resolved_scripts
    assert resolved.resolved_scripts["dev"] == "vite"
    preview_approval.record_approval(ws, _entry(), "allow_always")

    _write_package(ws, {
        "predev": "npm run build",
        "dev": "vite --host",
        "build": "tsc && vite build",
    })
    decision = preview_approval.check_approval(ws, _entry())
    assert decision.status == "needs_approval"
    assert "script 'dev' hash changed" in decision.changes


@pytest.mark.parametrize(
    ("manager", "command"),
    [
        ("pnpm", ["pnpm", "run", "dev"]),
        ("pnpm", ["pnpm", "dev"]),
        ("yarn", ["yarn", "run", "dev"]),
        ("yarn", ["yarn", "dev"]),
        ("bun", ["bun", "run", "dev"]),
    ],
)
def test_package_managers_hash_named_scripts(
    tmp_path: Path, manager: str, command: list[str],
) -> None:
    ws = tmp_path / manager / "-".join(command)
    ws.mkdir(parents=True)
    _write_package(ws, {"dev": "vite", "predev": "yarn build", "build": "tsc"})
    entry = _entry(command=command)
    resolved = preview_approval.resolve_command(ws, entry)
    assert resolved.resolvable is True
    assert resolved.resolved_scripts["dev"] == "vite"
    preview_approval.record_approval(ws, entry, "allow_always")
    assert preview_approval.check_approval(ws, entry).status == "approved"


def test_yarn_script_calls_script_and_cycle_guard(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_package(ws, {
        "dev": "yarn predev && vite",
        "predev": "yarn dev",
    })
    resolved = preview_approval.resolve_command(ws, _entry(command=["yarn", "dev"]))
    assert resolved.resolvable is True
    assert resolved.resolved_scripts["dev"] == "yarn predev && vite"
    assert resolved.resolved_scripts["predev"] == "yarn dev"


def test_make_target_hash_includes_recipe(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    (ws / "Makefile").write_text(
        "preview: assets\n\tpython serve.py\n\nassets:\n\techo ok\n",
        encoding="utf-8",
    )
    (ws / "serve.py").write_text("print('ok')\n", encoding="utf-8")
    entry = _entry(command=["make", "preview"])
    resolved = preview_approval.resolve_command(ws, entry)
    assert resolved.resolvable is True
    assert "preview" in resolved.script_hashes
    assert "assets" in resolved.script_hashes
    preview_approval.record_approval(ws, entry, "allow_always")
    (ws / "Makefile").write_text(
        "preview: assets\n\tpython serve.py --reload\n\nassets:\n\techo ok\n",
        encoding="utf-8",
    )
    decision = preview_approval.check_approval(ws, entry)
    assert decision.status == "needs_approval"
    assert "script 'preview' hash changed" in decision.changes


@pytest.mark.parametrize(
    ("command", "filename", "contents"),
    [
        (["node", "server.js"], "server.js", "console.log(1)\n"),
        (["python", "serve.py"], "serve.py", "print(1)\n"),
        (["python3", "serve.py"], "serve.py", "print(1)\n"),
        (["bash", "run.sh"], "run.sh", "echo hi\n"),
        (["sh", "run.sh"], "run.sh", "echo hi\n"),
    ],
)
def test_file_runners_hash_script_contents(
    tmp_path: Path, command: list[str], filename: str, contents: str,
) -> None:
    ws = tmp_path / filename / command[0]
    ws.mkdir(parents=True)
    (ws / filename).write_text(contents, encoding="utf-8")
    entry = _entry(command=command)
    resolved = preview_approval.resolve_command(ws, entry)
    assert resolved.resolvable is True
    assert filename in resolved.script_hashes
    preview_approval.record_approval(ws, entry, "allow_always")
    (ws / filename).write_text(contents + "# changed\n", encoding="utf-8")
    decision = preview_approval.check_approval(ws, entry)
    assert decision.status == "needs_approval"
    assert f"script '{filename}' hash changed" in decision.changes


def test_unresolvable_script_is_allow_once_only(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_package(ws, {"dev": "vite $EXTRA"})
    entry = _entry()
    resolved = preview_approval.resolve_command(ws, entry)
    assert resolved.resolvable is False
    with pytest.raises(preview_approval.PreviewApprovalError, match="allow_always"):
        preview_approval.record_approval(ws, entry, "allow_always")
    decision = preview_approval.record_approval(ws, entry, "allow_once")
    assert decision.status == "approved"
    assert decision.allow_always_permitted is False
    assert preview_approval.consume_once_approval(ws, entry) is True
    after = preview_approval.check_approval(ws, entry)
    assert after.status == "needs_approval"


def test_missing_script_is_unresolvable(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_package(ws, {"build": "tsc"})
    resolved = preview_approval.resolve_command(ws, _entry())
    assert resolved.resolvable is False
    decision = preview_approval.check_approval(ws, _entry())
    assert decision.allow_always_permitted is False


def test_reapproval_reasons_for_cwd_env_and_env_files(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    (ws / "app").mkdir()
    (ws / ".env.local").write_text("A=1\n", encoding="utf-8")
    _write_package(ws, {"dev": "vite"})
    (ws / "app" / "package.json").write_text(
        json.dumps({"scripts": {"dev": "vite"}}), encoding="utf-8",
    )
    entry = _entry(env={"PORT": "1"}, env_files=[".env.local"])
    preview_approval.record_approval(ws, entry, "allow_always")

    cwd_changed = preview_approval.check_approval(ws, _entry(
        cwd="app", env={"PORT": "1"}, env_files=[".env.local"],
    ))
    assert cwd_changed.status == "needs_approval"
    assert "cwd changed" in cwd_changed.changes

    env_changed = preview_approval.check_approval(ws, _entry(
        env={"PORT": "2"}, env_files=[".env.local"],
    ))
    assert "env changed" in env_changed.changes

    (ws / ".env.local").write_text("A=2\n", encoding="utf-8")
    file_changed = preview_approval.check_approval(ws, entry)
    assert "env file '.env.local' changed" in file_changed.changes


def test_deny_keeps_server_unapproved_until_command_changes(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_package(ws, {"dev": "vite"})
    preview_approval.record_approval(ws, _entry(), "deny")
    denied = preview_approval.check_approval(ws, _entry())
    assert denied.status == "denied"
    mutated = preview_approval.check_approval(
        ws, _entry(command=["npm", "run", "dev", "--", "--host"]),
    )
    assert mutated.status == "needs_approval"
    assert "argv changed" in mutated.changes


def test_permissions_policy_change_requires_reapproval(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_package(ws, {"dev": "vite"})
    entry = _entry(permissions_policy={"camera": "self"})
    preview_approval.record_approval(ws, entry, "allow_always")
    changed = preview_approval.check_approval(
        ws, _entry(permissions_policy={"camera": "*"}),
    )
    assert changed.status == "needs_approval"
    assert "permissions_policy changed" in changed.changes


def test_allow_once_does_not_persist_as_always(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    _write_package(ws, {"dev": "vite"})
    preview_approval.record_approval(ws, _entry(), "allow_once")
    assert preview_approval.check_approval(ws, _entry()).status == "approved"
    assert preview_approval.consume_once_approval(ws, _entry()) is True
    assert preview_approval.check_approval(ws, _entry()).status == "needs_approval"
    store = json.loads(preview_approval.approvals_path(ws).read_text(encoding="utf-8"))
    assert store["servers"] == {}
