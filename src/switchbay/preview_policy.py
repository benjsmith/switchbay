"""Enterprise preview-command policy: deny, allow, then user approval.

Under the ``enterprise`` profile, organization rules override the
workspace approval store:

    denied_commands > allowed_commands > allow_user_approvals
    > workspace approval

The open profile ignores these rules and keeps the existing per-user
approval behavior. Allow rules match the exact argv, resolved cwd,
static directory, script hashes, env hash, env-file hashes, and
permissions policy produced by ``preview_approval``. An omitted env,
env-file list, or permissions policy matches only the empty value.
A changed script hash or an undeclared env value no longer matches an
allow rule. Deny rules match argv, cwd, and static directory; when a
deny rule also pins ``script_hashes``, those hashes must match too.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from . import admin_policy, preview_manifest
from .preview_approval import ApprovalDecision, ResolvedCommand


def apply_org_policy(
    workspace: Path,
    resolved: ResolvedCommand,
    local: ApprovalDecision,
    *,
    local_decision: str | None,
) -> ApprovalDecision:
    """Return the effective approval after organization policy."""
    if admin_policy.profile() != "enterprise":
        return _with_decision(local, local.status, local_decision, local.changes)

    policy = admin_policy.preview_commands()
    if _matches_any(workspace, resolved, policy["denied_commands"], kind="deny"):
        return _with_decision(
            local,
            "denied",
            "org_deny",
            ["denied by organization policy"],
        )
    if _matches_any(workspace, resolved, policy["allowed_commands"], kind="allow"):
        return _with_decision(local, "approved", "org_allow", [])
    if not policy["allow_user_approvals"]:
        return _with_decision(
            local,
            "denied",
            "org_deny",
            ["user approvals are disabled by organization policy"],
        )
    return _with_decision(local, local.status, local_decision, local.changes)


def _with_decision(
    local: ApprovalDecision,
    status: str,
    policy_decision: str | None,
    changes: list[str],
) -> ApprovalDecision:
    return ApprovalDecision(
        status=status,  # type: ignore[arg-type]
        changes=list(changes),
        resolved_scripts=dict(local.resolved_scripts),
        resolvable=local.resolvable,
        fingerprint=local.fingerprint,
        policy_decision=policy_decision,
        reason=policy_decision,
    )


def _matches_any(
    workspace: Path,
    resolved: ResolvedCommand,
    rules: list[dict[str, Any]],
    *,
    kind: str,
) -> bool:
    for rule in rules:
        if _rule_matches(workspace, resolved, rule, kind=kind):
            return True
    return False


def _rule_matches(
    workspace: Path,
    resolved: ResolvedCommand,
    rule: dict[str, Any],
    *,
    kind: str,
) -> bool:
    argv = rule.get("argv")
    if not isinstance(argv, list) or list(argv) != list(resolved.argv):
        return False
    rule_cwd = _resolved_cwd(workspace, str(rule.get("cwd") or "."))
    if rule_cwd is None or rule_cwd != resolved.cwd:
        return False
    rule_static = rule.get("static_dir")
    rule_static_text = str(rule_static) if isinstance(rule_static, str) and rule_static else None
    if rule_static_text != resolved.static_dir:
        return False
    hashes = rule.get("script_hashes")
    if kind == "allow":
        if not isinstance(hashes, dict):
            return False
        if _hash_map(hashes) != dict(resolved.script_hashes):
            return False
        if str(rule.get("env_hash") or "") != _env_hash(resolved.env):
            return False
        if list(rule.get("env_files") or []) != list(resolved.env_files):
            return False
        if dict(rule.get("permissions_policy") or {}) != dict(resolved.permissions_policy):
            return False
        return True
    if hashes is None:
        return True
    if not isinstance(hashes, dict):
        return False
    return _hash_map(hashes) == dict(resolved.script_hashes)


def _resolved_cwd(workspace: Path, cwd: str) -> str | None:
    try:
        return str(
            preview_manifest.resolve_inside_workspace(
                workspace, cwd, allow_root=True,
            )
        )
    except preview_manifest.PreviewManifestError:
        return None


def _hash_map(raw: dict[str, Any]) -> dict[str, str]:
    return {str(key): str(value) for key, value in raw.items()}


def _env_hash(env: dict[str, str]) -> str:
    blob = json.dumps(dict(env), sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()
