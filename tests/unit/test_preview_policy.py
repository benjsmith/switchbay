"""Enterprise preview command policy: allow, deny, and user approvals."""

from __future__ import annotations

import json
from pathlib import Path

from switchbay import admin_policy, preview_approval


def _ws(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "package.json").write_text(
        json.dumps({"name": "app", "scripts": {"dev": "vite", "danger": "rm -rf ."}}),
        encoding="utf-8",
    )
    return ws


def _entry(**overrides) -> dict:
    row = {
        "id": "web",
        "command": ["npm", "run", "dev"],
        "cwd": ".",
    }
    row.update(overrides)
    return row


def _write_policy(tmp_path: Path, preview: dict, monkeypatch) -> None:
    path = tmp_path / "admin.json"
    path.write_text(
        json.dumps({"profile": "enterprise", "preview": preview}),
        encoding="utf-8",
    )
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(path))
    admin_policy.reset_cache()


def _allow_rule(ws: Path, entry: dict) -> dict:
    resolved = preview_approval.resolve_command(ws, entry)
    return {
        "argv": list(resolved.argv),
        "cwd": ".",
        "script_hashes": dict(resolved.script_hashes),
    }


def test_org_allowlist_starts_without_user_approval(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    ws = _ws(tmp_path)
    entry = _entry()
    _write_policy(
        tmp_path,
        {
            "allow_user_approvals": True,
            "allowed_commands": [_allow_rule(ws, entry)],
            "denied_commands": [],
        },
        monkeypatch,
    )
    decision = preview_approval.check_approval(ws, entry)
    assert decision.status == "approved"
    assert decision.policy_decision == "org_allow"
    assert decision.reason == "org_allow"


def test_org_allowlist_invalidated_when_script_hash_changes(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    ws = _ws(tmp_path)
    entry = _entry()
    _write_policy(
        tmp_path,
        {
            "allow_user_approvals": True,
            "allowed_commands": [_allow_rule(ws, entry)],
            "denied_commands": [],
        },
        monkeypatch,
    )
    assert preview_approval.check_approval(ws, entry).status == "approved"
    (ws / "package.json").write_text(
        json.dumps({"name": "app", "scripts": {"dev": "vite --host", "danger": "rm -rf ."}}),
        encoding="utf-8",
    )
    decision = preview_approval.check_approval(ws, entry)
    assert decision.status == "needs_approval"
    assert decision.policy_decision != "org_allow"


def test_org_allow_rejects_undeclared_env_env_files_and_permissions(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    ws = _ws(tmp_path)
    (ws / ".env").write_text("TOKEN=from-file\n", encoding="utf-8")
    entry = _entry()
    _write_policy(
        tmp_path,
        {
            "allow_user_approvals": True,
            "allowed_commands": [_allow_rule(ws, entry)],
            "denied_commands": [],
        },
        monkeypatch,
    )
    assert preview_approval.check_approval(ws, entry).policy_decision == "org_allow"

    with_env = _entry(env={"NODE_OPTIONS": "--require ./evil.js"})
    env_decision = preview_approval.check_approval(ws, with_env)
    assert env_decision.status != "approved"
    assert env_decision.policy_decision != "org_allow"

    with_file = _entry(env_files=[".env"])
    file_decision = preview_approval.check_approval(ws, with_file)
    assert file_decision.status != "approved"
    assert file_decision.policy_decision != "org_allow"

    with_policy = _entry(permissions_policy={"camera": "*"})
    policy_decision = preview_approval.check_approval(ws, with_policy)
    assert policy_decision.status != "approved"
    assert policy_decision.policy_decision != "org_allow"


def test_org_allow_matches_pinned_env_hash(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    ws = _ws(tmp_path)
    entry = _entry(env={"NODE_ENV": "development"})
    resolved = preview_approval.resolve_command(ws, entry)
    rule = _allow_rule(ws, entry)
    rule["env"] = {"NODE_ENV": "development"}
    _write_policy(
        tmp_path,
        {
            "allow_user_approvals": True,
            "allowed_commands": [rule],
            "denied_commands": [],
        },
        monkeypatch,
    )
    decision = preview_approval.check_approval(ws, entry)
    assert decision.status == "approved"
    assert decision.policy_decision == "org_allow"
    assert decision.fingerprint == resolved.fingerprint
    changed = preview_approval.check_approval(
        ws, _entry(env={"NODE_ENV": "production"}),
    )
    assert changed.policy_decision != "org_allow"


def test_org_allow_rule_without_script_hashes_does_not_match(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    ws = _ws(tmp_path)
    entry = _entry()
    _write_policy(
        tmp_path,
        {
            "allow_user_approvals": True,
            "allowed_commands": [{"argv": ["npm", "run", "dev"], "cwd": "."}],
            "denied_commands": [],
        },
        monkeypatch,
    )
    decision = preview_approval.check_approval(ws, entry)
    assert decision.status == "needs_approval"
    assert decision.policy_decision is None


def test_org_denylist_overrides_existing_local_approval(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    ws = _ws(tmp_path)
    entry = _entry()
    preview_approval.record_approval(ws, entry, "allow_always")
    assert preview_approval.check_approval(ws, entry).status == "approved"
    resolved = preview_approval.resolve_command(ws, entry)
    _write_policy(
        tmp_path,
        {
            "allow_user_approvals": True,
            "allowed_commands": [],
            "denied_commands": [{
                "argv": list(resolved.argv),
                "cwd": ".",
                "script_hashes": dict(resolved.script_hashes),
            }],
        },
        monkeypatch,
    )
    decision = preview_approval.check_approval(ws, entry)
    assert decision.status == "denied"
    assert decision.policy_decision == "org_deny"
    store = json.loads(preview_approval.approvals_path(ws).read_text(encoding="utf-8"))
    assert store["servers"]["web"]["decision"] == "allow_always"


def test_org_denylist_without_hashes_survives_script_mutation(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    ws = _ws(tmp_path)
    entry = _entry()
    preview_approval.record_approval(ws, entry, "allow_always")
    _write_policy(
        tmp_path,
        {
            "allow_user_approvals": True,
            "allowed_commands": [],
            "denied_commands": [{"argv": ["npm", "run", "dev"], "cwd": "."}],
        },
        monkeypatch,
    )
    (ws / "package.json").write_text(
        json.dumps({"name": "app", "scripts": {"dev": "vite --host"}}),
        encoding="utf-8",
    )
    decision = preview_approval.check_approval(ws, entry)
    assert decision.status == "denied"
    assert decision.policy_decision == "org_deny"


def test_deny_wins_over_allow_for_the_same_command(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    ws = _ws(tmp_path)
    entry = _entry()
    rule = _allow_rule(ws, entry)
    _write_policy(
        tmp_path,
        {
            "allow_user_approvals": True,
            "allowed_commands": [rule],
            "denied_commands": [rule],
        },
        monkeypatch,
    )
    decision = preview_approval.check_approval(ws, entry)
    assert decision.status == "denied"
    assert decision.policy_decision == "org_deny"


def test_allow_user_approvals_false_blocks_adhoc_commands(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    ws = _ws(tmp_path)
    entry = _entry()
    preview_approval.record_approval(ws, entry, "allow_always")
    _write_policy(
        tmp_path,
        {
            "allow_user_approvals": False,
            "allowed_commands": [],
            "denied_commands": [],
        },
        monkeypatch,
    )
    decision = preview_approval.check_approval(ws, entry)
    assert decision.status == "denied"
    assert decision.policy_decision == "org_deny"
    fresh = preview_approval.check_approval(ws, _entry(id="other"))
    assert fresh.status == "denied"


def test_allow_user_approvals_false_still_honors_org_allowlist(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    ws = _ws(tmp_path)
    entry = _entry()
    _write_policy(
        tmp_path,
        {
            "allow_user_approvals": False,
            "allowed_commands": [_allow_rule(ws, entry)],
            "denied_commands": [],
        },
        monkeypatch,
    )
    decision = preview_approval.check_approval(ws, entry)
    assert decision.status == "approved"
    assert decision.policy_decision == "org_allow"


def test_open_profile_ignores_org_preview_rules(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    ws = _ws(tmp_path)
    entry = _entry()
    resolved = preview_approval.resolve_command(ws, entry)
    _write_policy(
        tmp_path,
        {
            "allow_user_approvals": False,
            "allowed_commands": [],
            "denied_commands": [{
                "argv": list(resolved.argv),
                "cwd": ".",
                "script_hashes": dict(resolved.script_hashes),
            }],
        },
        monkeypatch,
    )
    before = preview_approval.check_approval(ws, entry)
    assert before.status == "needs_approval"
    assert before.policy_decision is None
    preview_approval.record_approval(ws, entry, "allow_always")
    approved = preview_approval.check_approval(ws, entry)
    assert approved.status == "approved"
    assert approved.policy_decision == "user_allow_always"


def test_enterprise_without_preview_rules_keeps_user_approval(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    monkeypatch.delenv("SWITCHBAY_ADMIN_POLICY", raising=False)
    admin_policy.reset_cache()
    ws = _ws(tmp_path)
    entry = _entry()
    assert preview_approval.check_approval(ws, entry).status == "needs_approval"
    preview_approval.record_approval(ws, entry, "allow_always")
    decision = preview_approval.check_approval(ws, entry)
    assert decision.status == "approved"
    assert decision.policy_decision == "user_allow_always"


def test_policy_loader_drops_env_values(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    secret = "super-secret-value"
    _write_policy(
        tmp_path,
        {
            "allow_user_approvals": True,
            "allowed_commands": [{
                "argv": ["npm", "run", "dev"],
                "cwd": ".",
                "script_hashes": {"pkg:x": "abc"},
                "env": {"API_TOKEN": secret},
            }],
            "denied_commands": [],
        },
        monkeypatch,
    )
    loaded = admin_policy.preview_commands()
    blob = json.dumps(loaded)
    assert secret not in blob
    assert "API_TOKEN" not in blob
    assert loaded["allowed_commands"][0]["argv"] == ["npm", "run", "dev"]


def test_baked_preview_policy_can_only_tighten(tmp_path: Path, monkeypatch) -> None:
    baked = tmp_path / "install" / "admin.baked.json"
    baked.parent.mkdir()
    baked.write_text(json.dumps({
        "profile": "enterprise",
        "allow_profile_override": False,
        "preview": {
            "allow_user_approvals": False,
            "allowed_commands": [{
                "argv": ["npm", "run", "dev"],
                "cwd": ".",
                "script_hashes": {"pkg:x": "abc"},
            }],
            "denied_commands": [{"argv": ["npm", "run", "danger"], "cwd": "."}],
        },
    }), encoding="utf-8")
    overlay = tmp_path / "overlay.json"
    overlay.write_text(json.dumps({
        "preview": {
            "allow_user_approvals": True,
            "allowed_commands": [
                {
                    "argv": ["npm", "run", "dev"],
                    "cwd": ".",
                    "script_hashes": {"pkg:x": "abc"},
                },
                {
                    "argv": ["npm", "run", "other"],
                    "cwd": ".",
                    "script_hashes": {"pkg:y": "def"},
                },
            ],
            "denied_commands": [{"argv": ["python", "serve.py"], "cwd": "."}],
        },
    }), encoding="utf-8")
    monkeypatch.setenv("SWITCHBAY_INSTALL_ROOT", str(baked.parent))
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(overlay))
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    admin_policy.reset_cache()
    loaded = admin_policy.preview_commands()
    assert admin_policy.profile() == "enterprise"
    assert loaded["allow_user_approvals"] is False
    assert [rule["argv"] for rule in loaded["allowed_commands"]] == [["npm", "run", "dev"]]
    denied = [rule["argv"] for rule in loaded["denied_commands"]]
    assert ["npm", "run", "danger"] in denied
    assert ["python", "serve.py"] in denied
