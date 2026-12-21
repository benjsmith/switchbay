"""Exact-command approval for Live Preview servers.

Approvals live strictly outside the workspace:

    statedir.workspace_state_dir(workspace) / "preview" / "approvals.json"

A cloned repository or a checked-in team manifest therefore cannot
approve its own commands. The fingerprint is the exact argv template
(``{port}`` and ``{base_path}`` kept verbatim — never a prefix match),
the resolved cwd, explicit env keys and values, sha256 of every
referenced env file, permissions-policy overrides, and resolved script
hashes when argv invokes a known runner.

If a script cannot be resolved, ``allow_always`` is refused; the user
may still ``allow_once``.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from . import atomicio, preview_manifest, statedir

ApprovalStatus = Literal["approved", "needs_approval", "denied"]
ApprovalDecisionName = Literal["allow_once", "allow_always", "deny"]

SCRIPT_RECURSION_LIMIT = 8
_MAKEFILES = ("GNUmakefile", "makefile", "Makefile")
_DYNAMIC_RE = re.compile(r"[$`]|\$\(|\$\{")
_SCRIPT_CALL_RE = re.compile(
    r"""
    (?:^|[\s;&|()])
    (?:
        (?P<npm>npm)\s+run(?:-script)?\s+(?P<npm_script>[A-Za-z0-9:_-]+)
      | (?P<pnpm>pnpm)\s+(?:run\s+)?(?P<pnpm_script>[A-Za-z0-9:_-]+)
      | (?P<yarn>yarn)\s+(?:run\s+)?(?P<yarn_script>[A-Za-z0-9:_-]+)
      | (?P<bun>bun)\s+run\s+(?P<bun_script>[A-Za-z0-9:_-]+)
    )
    """,
    re.VERBOSE,
)
_YARN_BUILTINS = frozenset({
    "install", "add", "remove", "upgrade", "init", "publish", "pack",
    "version", "info", "why", "bin", "cache", "config", "global",
    "licenses", "list", "outdated", "link", "unlink", "login", "logout",
    "workspace", "workspaces", "node", "npm", "help",
})
_PNPM_BUILTINS = frozenset({
    "install", "add", "remove", "update", "import", "rebuild", "prune",
    "fetch", "publish", "pack", "init", "exec", "dlx", "create", "store",
    "root", "bin", "list", "outdated", "why", "link", "unlink", "patch",
    "config", "help",
})

_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[str, threading.RLock] = {}


class PreviewApprovalError(ValueError):
    """Raised when an approval decision cannot be recorded."""


@dataclass
class ApprovalDecision:
    """Result of ``check_approval`` for one declared server."""

    status: ApprovalStatus
    changes: list[str] = field(default_factory=list)
    resolved_scripts: dict[str, str] = field(default_factory=dict)
    resolvable: bool = True
    fingerprint: str = ""
    allow_always_permitted: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "changes": list(self.changes),
            "resolved_scripts": dict(self.resolved_scripts),
            "resolvable": self.resolvable,
            "fingerprint": self.fingerprint,
            "allow_always_permitted": self.allow_always_permitted,
        }


@dataclass
class ResolvedCommand:
    """Fingerprint inputs derived from a server entry."""

    argv: list[str]
    cwd: str
    env: dict[str, str]
    env_files: list[dict[str, str]]
    permissions_policy: dict[str, str]
    static_dir: str | None
    script_hashes: dict[str, str]
    resolved_scripts: dict[str, str]
    resolvable: bool
    fingerprint: str


def approvals_path(workspace: Path) -> Path:
    """Machine-local approval store, outside the workspace tree."""
    return statedir.workspace_state_dir(workspace) / "preview" / "approvals.json"


def resolve_command(workspace: Path, server_entry: dict[str, Any]) -> ResolvedCommand:
    """Build the exact-command fingerprint inputs for ``server_entry``."""
    workspace = Path(workspace)
    argv = _argv_of(server_entry)
    cwd_raw = str(server_entry.get("cwd") or ".")
    try:
        cwd_path = preview_manifest.resolve_inside_workspace(
            workspace, cwd_raw, allow_root=True,
        )
    except preview_manifest.PreviewManifestError as exc:
        raise PreviewApprovalError(str(exc)) from exc
    env = _env_of(server_entry)
    env_files = _hash_env_files(workspace, server_entry.get("env_files") or [])
    policy = _policy_of(server_entry)
    static_dir = server_entry.get("static_dir")
    static_text = str(static_dir) if isinstance(static_dir, str) and static_dir else None

    resolved_scripts: dict[str, str] = {}
    script_hashes: dict[str, str] = {}
    resolvable = True
    if argv:
        hashes, display, ok = _resolve_argv_scripts(workspace, cwd_path, argv)
        script_hashes.update(hashes)
        resolved_scripts.update(display)
        resolvable = ok

    payload = {
        "argv": argv,
        "cwd": str(cwd_path),
        "env": env,
        "env_files": env_files,
        "permissions_policy": policy,
        "static_dir": static_text,
        "script_hashes": script_hashes,
        "resolvable": resolvable,
    }
    fingerprint = _sha256_json(payload)
    return ResolvedCommand(
        argv=argv,
        cwd=str(cwd_path),
        env=env,
        env_files=env_files,
        permissions_policy=policy,
        static_dir=static_text,
        script_hashes=script_hashes,
        resolved_scripts=resolved_scripts,
        resolvable=resolvable,
        fingerprint=fingerprint,
    )


def check_approval(workspace: Path, server_entry: dict[str, Any]) -> ApprovalDecision:
    """Return approved / needs_approval / denied for this exact command."""
    workspace = Path(workspace)
    resolved = resolve_command(workspace, server_entry)
    server_id = str(server_entry.get("id") or "").strip()
    store = _read_store(workspace)
    record = _server_record(store, server_id)
    once = _once_record(store, server_id)

    changes: list[str] = []
    status: ApprovalStatus = "needs_approval"

    if once and once.get("fingerprint") == resolved.fingerprint and not once.get("consumed"):
        status = "approved"
    elif record:
        previous_fp = str(record.get("fingerprint") or "")
        previous_decision = str(record.get("decision") or "")
        if previous_fp == resolved.fingerprint:
            if previous_decision == "deny":
                status = "denied"
            elif previous_decision == "allow_always":
                status = "approved"
            else:
                status = "needs_approval"
        else:
            changes = _diff_snapshots(record.get("snapshot") or {}, resolved)
            if previous_decision == "deny":
                # A mutated command is a new decision, not a standing deny.
                status = "needs_approval"
            else:
                status = "needs_approval"
    return ApprovalDecision(
        status=status,
        changes=changes,
        resolved_scripts=dict(resolved.resolved_scripts),
        resolvable=resolved.resolvable,
        fingerprint=resolved.fingerprint,
        allow_always_permitted=resolved.resolvable,
    )


def record_approval(
    workspace: Path,
    server_entry: dict[str, Any],
    decision: ApprovalDecisionName,
    *,
    actor: str = "user",
) -> ApprovalDecision:
    """Persist allow_once, allow_always, or deny for this exact command."""
    if decision not in ("allow_once", "allow_always", "deny"):
        raise PreviewApprovalError(
            "decision must be allow_once, allow_always, or deny",
        )
    workspace = Path(workspace)
    resolved = resolve_command(workspace, server_entry)
    if decision == "allow_always" and not resolved.resolvable:
        raise PreviewApprovalError(
            "allow_always is refused because the command script cannot be resolved",
        )
    server_id = str(server_entry.get("id") or "").strip()
    if not server_id:
        raise PreviewApprovalError("server entry requires an id")

    snapshot = _snapshot_of(resolved)
    with _lock_for(workspace):
        store = _read_store(workspace)
        servers = store.setdefault("servers", {})
        once_map = store.setdefault("once", {})
        now = time.time()
        if decision == "allow_once":
            once_map[server_id] = {
                "fingerprint": resolved.fingerprint,
                "token": uuid.uuid4().hex,
                "consumed": False,
                "actor": actor,
                "recorded_at": now,
                "snapshot": snapshot,
            }
        elif decision == "allow_always":
            servers[server_id] = {
                "fingerprint": resolved.fingerprint,
                "decision": "allow_always",
                "actor": actor,
                "recorded_at": now,
                "snapshot": snapshot,
            }
            once_map.pop(server_id, None)
        else:
            servers[server_id] = {
                "fingerprint": resolved.fingerprint,
                "decision": "deny",
                "actor": actor,
                "recorded_at": now,
                "snapshot": snapshot,
            }
            once_map.pop(server_id, None)
        _write_store(workspace, store)
    return check_approval(workspace, server_entry)


def consume_once_approval(workspace: Path, server_entry: dict[str, Any]) -> bool:
    """Consume a pending allow_once token. True if a matching token was used."""
    workspace = Path(workspace)
    resolved = resolve_command(workspace, server_entry)
    server_id = str(server_entry.get("id") or "").strip()
    with _lock_for(workspace):
        store = _read_store(workspace)
        once = _once_record(store, server_id)
        if not once:
            return False
        if once.get("consumed"):
            return False
        if once.get("fingerprint") != resolved.fingerprint:
            return False
        once["consumed"] = True
        store.setdefault("once", {})[server_id] = once
        _write_store(workspace, store)
        return True


# ── Fingerprint helpers ──────────────────────────────────────────────


def _argv_of(server_entry: dict[str, Any]) -> list[str]:
    raw = server_entry.get("command")
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(part, str) for part in raw):
        raise PreviewApprovalError("command must be a list of strings")
    return list(raw)


def _env_of(server_entry: dict[str, Any]) -> dict[str, str]:
    raw = server_entry.get("env") or {}
    if not isinstance(raw, dict):
        raise PreviewApprovalError("env must be an object of strings")
    out: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise PreviewApprovalError("env must be an object of strings")
        out[key] = value
    return dict(sorted(out.items()))


def _policy_of(server_entry: dict[str, Any]) -> dict[str, str]:
    raw = server_entry.get("permissions_policy") or {}
    if not isinstance(raw, dict):
        raise PreviewApprovalError("permissions_policy must be an object of strings")
    out: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise PreviewApprovalError("permissions_policy must be an object of strings")
        out[key] = value
    return dict(sorted(out.items()))


def _hash_env_files(workspace: Path, raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        raise PreviewApprovalError("env_files must be a list of paths")
    out: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise PreviewApprovalError("env_files must be a list of paths")
        rel = item.strip()
        try:
            path = preview_manifest.resolve_inside_workspace(
                workspace, rel, allow_root=False,
            )
        except preview_manifest.PreviewManifestError as exc:
            raise PreviewApprovalError(str(exc)) from exc
        digest = _hash_file_or_missing(path)
        out.append({"path": rel, "sha256": digest})
    return out


def _hash_file_or_missing(path: Path) -> str:
    if not path.is_file():
        return "missing"
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise PreviewApprovalError(f"cannot read {path}: {exc}") from exc
    return hashlib.sha256(data).hexdigest()


def _sha256_json(payload: Any) -> str:
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _snapshot_of(resolved: ResolvedCommand) -> dict[str, Any]:
    return {
        "argv": list(resolved.argv),
        "cwd": resolved.cwd,
        "env": dict(resolved.env),
        "env_files": list(resolved.env_files),
        "permissions_policy": dict(resolved.permissions_policy),
        "static_dir": resolved.static_dir,
        "script_hashes": dict(resolved.script_hashes),
        "resolvable": resolved.resolvable,
    }


def _diff_snapshots(previous: dict[str, Any], current: ResolvedCommand) -> list[str]:
    changes: list[str] = []
    if list(previous.get("argv") or []) != list(current.argv):
        changes.append("argv changed")
    if str(previous.get("cwd") or "") != current.cwd:
        changes.append("cwd changed")
    if dict(previous.get("env") or {}) != dict(current.env):
        changes.append("env changed")
    prev_files = {
        str(row.get("path")): str(row.get("sha256"))
        for row in (previous.get("env_files") or [])
        if isinstance(row, dict)
    }
    curr_files = {row["path"]: row["sha256"] for row in current.env_files}
    for path in sorted(set(prev_files) | set(curr_files)):
        if prev_files.get(path) != curr_files.get(path):
            changes.append(f"env file '{path}' changed")
    if dict(previous.get("permissions_policy") or {}) != dict(current.permissions_policy):
        changes.append("permissions_policy changed")
    if previous.get("static_dir") != current.static_dir:
        changes.append("static_dir changed")
    prev_scripts = dict(previous.get("script_hashes") or {})
    curr_scripts = dict(current.script_hashes)
    for name in sorted(set(prev_scripts) | set(curr_scripts)):
        if prev_scripts.get(name) != curr_scripts.get(name):
            changes.append(f"script '{name}' hash changed")
    if bool(previous.get("resolvable", True)) != current.resolvable:
        changes.append("script resolvability changed")
    if not changes:
        changes.append("command fingerprint changed")
    return changes


# ── Script resolution ────────────────────────────────────────────────


def _resolve_argv_scripts(
    workspace: Path,
    cwd: Path,
    argv: list[str],
) -> tuple[dict[str, str], dict[str, str], bool]:
    hashes: dict[str, str] = {}
    display: dict[str, str] = {}
    invocation = _classify_argv(argv)
    if invocation is None:
        return hashes, display, True
    kind = invocation["kind"]
    if kind == "not_script":
        return hashes, display, True
    if kind == "unresolvable":
        return hashes, display, False
    if kind == "package_script":
        ok = _hash_package_script(
            workspace, cwd, invocation["script"], hashes, display,
            depth=0, stack=(),
        )
        return hashes, display, ok
    if kind == "make":
        ok = _hash_make_target(
            workspace, cwd, invocation.get("target"), hashes, display,
            depth=0, stack=(),
        )
        return hashes, display, ok
    if kind == "file":
        ok = _hash_script_file(
            workspace, cwd, invocation["path"], hashes, display,
        )
        return hashes, display, ok
    return hashes, display, False


def _classify_argv(argv: list[str]) -> dict[str, str] | None:
    if not argv:
        return None
    runner = Path(argv[0]).name
    if runner == "npm":
        return _classify_npm(argv)
    if runner == "pnpm":
        return _classify_pnpm_yarn(argv, builtins=_PNPM_BUILTINS)
    if runner == "yarn":
        return _classify_pnpm_yarn(argv, builtins=_YARN_BUILTINS)
    if runner == "bun":
        return _classify_bun(argv)
    if runner == "make":
        return _classify_make(argv)
    if runner in {"node", "python", "python3", "bash", "sh"}:
        return _classify_file_runner(argv)
    return None


def _classify_npm(argv: list[str]) -> dict[str, str]:
    # npm run <script> / npm run-script <script>
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        i += 1
    if i >= len(argv) or argv[i] not in {"run", "run-script"}:
        return {"kind": "unresolvable"}
    i += 1
    while i < len(argv) and argv[i].startswith("-"):
        i += 1
    if i >= len(argv) or argv[i] == "--":
        return {"kind": "unresolvable"}
    script = argv[i]
    if _DYNAMIC_RE.search(script):
        return {"kind": "unresolvable"}
    return {"kind": "package_script", "script": script}


def _classify_pnpm_yarn(
    argv: list[str],
    *,
    builtins: frozenset[str],
) -> dict[str, str]:
    i = 1
    saw_run = False
    while i < len(argv) and argv[i].startswith("-"):
        i += 1
    if i < len(argv) and argv[i] == "run":
        saw_run = True
        i += 1
        while i < len(argv) and argv[i].startswith("-"):
            i += 1
    if i >= len(argv) or argv[i] == "--":
        return {"kind": "unresolvable"}
    script = argv[i]
    if _DYNAMIC_RE.search(script):
        return {"kind": "unresolvable"}
    if not saw_run and script in builtins:
        return {"kind": "not_script"}
    return {"kind": "package_script", "script": script}


def _classify_bun(argv: list[str]) -> dict[str, str]:
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        i += 1
    if i >= len(argv):
        return {"kind": "unresolvable"}
    if argv[i] == "run":
        i += 1
        while i < len(argv) and argv[i].startswith("-"):
            i += 1
        if i >= len(argv) or argv[i] == "--":
            return {"kind": "unresolvable"}
        script = argv[i]
        if _DYNAMIC_RE.search(script):
            return {"kind": "unresolvable"}
        return {"kind": "package_script", "script": script}
    # bun <file>
    return _classify_file_runner(["bun"] + argv[i:])


def _classify_make(argv: list[str]) -> dict[str, str]:
    target = None
    i = 1
    while i < len(argv):
        part = argv[i]
        if part == "--":
            i += 1
            break
        if part.startswith("-"):
            # -f Makefile consumes the next arg; treat as unresolvable
            # unless it is a simple flag without a path we cannot hash.
            if part in {"-f", "--file", "-C", "--directory"}:
                return {"kind": "unresolvable"}
            i += 1
            continue
        if "=" in part:
            i += 1
            continue
        target = part
        break
    if target is not None and _DYNAMIC_RE.search(target):
        return {"kind": "unresolvable"}
    out: dict[str, str] = {"kind": "make"}
    if target:
        out["target"] = target
    return out


def _classify_file_runner(argv: list[str]) -> dict[str, str]:
    i = 1
    while i < len(argv):
        part = argv[i]
        if part in {"-c", "-e", "--eval", "-m", "--command"}:
            return {"kind": "unresolvable"}
        if part == "--":
            i += 1
            break
        if part.startswith("-"):
            i += 1
            continue
        break
    if i >= len(argv):
        return {"kind": "unresolvable"}
    path = argv[i]
    if _DYNAMIC_RE.search(path):
        return {"kind": "unresolvable"}
    return {"kind": "file", "path": path}


def _hash_package_script(
    workspace: Path,
    cwd: Path,
    script: str,
    hashes: dict[str, str],
    display: dict[str, str],
    *,
    depth: int,
    stack: tuple[str, ...],
) -> bool:
    if depth > SCRIPT_RECURSION_LIMIT:
        return False
    key = script
    if key in stack:
        return True
    package_path = cwd / "package.json"
    scripts = _read_package_scripts(package_path)
    if scripts is None:
        return False
    body = scripts.get(script)
    if not isinstance(body, str):
        return False
    hashes[key] = _sha256_text(body)
    display[key] = body
    ok = True
    next_stack = stack + (key,)
    for hook in (f"pre{script}", f"post{script}"):
        if hook in scripts and isinstance(scripts.get(hook), str):
            if not _hash_package_script(
                workspace, cwd, hook, hashes, display,
                depth=depth + 1, stack=next_stack,
            ):
                ok = False
    if not _hash_script_body(
        workspace, cwd, body, hashes, display,
        depth=depth + 1, stack=next_stack,
    ):
        ok = False
    return ok


def _read_package_scripts(package_path: Path) -> dict[str, Any] | None:
    if not package_path.is_file():
        return None
    try:
        data = json.loads(package_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    scripts = data.get("scripts")
    if not isinstance(scripts, dict):
        return None
    return scripts


def _hash_script_body(
    workspace: Path,
    cwd: Path,
    body: str,
    hashes: dict[str, str],
    display: dict[str, str],
    *,
    depth: int,
    stack: tuple[str, ...],
) -> bool:
    if depth > SCRIPT_RECURSION_LIMIT:
        return False
    if _DYNAMIC_RE.search(body):
        # Dynamic expansion means we cannot know what will run.
        return False
    ok = True
    for match in _SCRIPT_CALL_RE.finditer(body):
        nested = (
            match.group("npm_script")
            or match.group("pnpm_script")
            or match.group("yarn_script")
            or match.group("bun_script")
        )
        runner = (
            match.group("npm")
            or match.group("pnpm")
            or match.group("yarn")
            or match.group("bun")
        )
        if not nested:
            continue
        if runner == "pnpm" and nested in _PNPM_BUILTINS and " run " not in match.group(0):
            continue
        if runner == "yarn" and nested in _YARN_BUILTINS and " run " not in match.group(0):
            continue
        if not _hash_package_script(
            workspace, cwd, nested, hashes, display,
            depth=depth, stack=stack,
        ):
            ok = False
    for nested_argv in _nested_file_or_make(body):
        nested_hashes, nested_display, nested_ok = _resolve_argv_scripts(
            workspace, cwd, nested_argv,
        )
        hashes.update(nested_hashes)
        display.update(nested_display)
        if not nested_ok:
            ok = False
    return ok


def _nested_file_or_make(body: str) -> list[list[str]]:
    found: list[list[str]] = []
    try:
        tokens = shlex.split(body, posix=True)
    except ValueError:
        return found
    i = 0
    while i < len(tokens):
        name = Path(tokens[i]).name
        if name in {"make", "node", "python", "python3", "bash", "sh"}:
            chunk = [tokens[i]]
            i += 1
            while i < len(tokens) and tokens[i] not in {"&&", "||", ";", "|"}:
                chunk.append(tokens[i])
                i += 1
            found.append(chunk)
            continue
        i += 1
    return found


def _hash_make_target(
    workspace: Path,
    cwd: Path,
    target: str | None,
    hashes: dict[str, str],
    display: dict[str, str],
    *,
    depth: int,
    stack: tuple[str, ...],
) -> bool:
    if depth > SCRIPT_RECURSION_LIMIT:
        return False
    makefile = _find_makefile(cwd)
    if makefile is None:
        return False
    try:
        text = makefile.read_text(encoding="utf-8")
    except OSError:
        return False
    rules = _parse_makefile(text)
    name = target or _default_make_target(rules)
    if not name or name not in rules:
        return False
    key = f"make:{name}"
    if key in stack:
        return True
    rule = rules[name]
    body = rule["recipe"]
    prereqs = rule["prereqs"]
    material = body + "\n# prereqs: " + " ".join(prereqs)
    hashes[name] = _sha256_text(material)
    display[name] = body if body else material
    ok = True
    next_stack = stack + (key,)
    for prereq in prereqs:
        if prereq in rules and _is_simple_prereq(prereq):
            if not _hash_make_target(
                workspace, cwd, prereq, hashes, display,
                depth=depth + 1, stack=next_stack,
            ):
                ok = False
    # Makefile recipes commonly contain `$` expansions. Hash the rule
    # body as written; nested runner resolution is best-effort and does
    # not mark the target unresolvable solely because of `$`.
    if body:
        _hash_make_recipe_nested(
            workspace, cwd, body, hashes, display,
            depth=depth + 1, stack=next_stack,
        )
    return ok


def _hash_make_recipe_nested(
    workspace: Path,
    cwd: Path,
    body: str,
    hashes: dict[str, str],
    display: dict[str, str],
    *,
    depth: int,
    stack: tuple[str, ...],
) -> None:
    if depth > SCRIPT_RECURSION_LIMIT:
        return
    for match in _SCRIPT_CALL_RE.finditer(body):
        nested = (
            match.group("npm_script")
            or match.group("pnpm_script")
            or match.group("yarn_script")
            or match.group("bun_script")
        )
        if nested:
            _hash_package_script(
                workspace, cwd, nested, hashes, display,
                depth=depth, stack=stack,
            )
    for nested_argv in _nested_file_or_make(body):
        nested_hashes, nested_display, _ok = _resolve_argv_scripts(
            workspace, cwd, nested_argv,
        )
        hashes.update(nested_hashes)
        display.update(nested_display)


def _find_makefile(cwd: Path) -> Path | None:
    for name in _MAKEFILES:
        path = cwd / name
        if path.is_file():
            return path
    return None


def _parse_makefile(text: str) -> dict[str, dict[str, Any]]:
    rules: dict[str, dict[str, Any]] = {}
    current: str | None = None
    recipe_lines: list[str] = []

    def flush() -> None:
        nonlocal current, recipe_lines
        if current is None:
            return
        existing = rules.get(current)
        recipe = "\n".join(recipe_lines)
        if existing:
            existing["recipe"] = (existing["recipe"] + "\n" + recipe).strip("\n")
        else:
            rules[current] = {"prereqs": [], "recipe": recipe}
        current = None
        recipe_lines = []

    for raw_line in text.splitlines():
        if raw_line.startswith("\t") and current is not None:
            recipe_lines.append(raw_line[1:])
            continue
        flush()
        line = raw_line.split("#", 1)[0].rstrip()
        if not line or line.startswith("\t"):
            continue
        if ":" not in line or line.startswith(" ") or "=" in line.split(":", 1)[0]:
            continue
        target, rest = line.split(":", 1)
        target = target.strip()
        if not target or target.startswith("."):
            current = None
            continue
        prereqs = [p for p in rest.split() if p]
        rules[target] = {"prereqs": prereqs, "recipe": ""}
        current = target
        recipe_lines = []
    flush()
    return rules


def _default_make_target(rules: dict[str, dict[str, Any]]) -> str | None:
    for name in rules:
        if not name.startswith("."):
            return name
    return None


def _is_simple_prereq(name: str) -> bool:
    return bool(name) and "$" not in name and "%" not in name and "/" not in name


def _hash_script_file(
    workspace: Path,
    cwd: Path,
    raw_path: str,
    hashes: dict[str, str],
    display: dict[str, str],
) -> bool:
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = cwd / candidate
    try:
        resolved = candidate.resolve()
        resolved.relative_to(Path(workspace).resolve())
    except (OSError, ValueError):
        return False
    if not resolved.is_file():
        return False
    try:
        data = resolved.read_bytes()
    except OSError:
        return False
    digest = hashlib.sha256(data).hexdigest()
    key = resolved.name
    hashes[key] = digest
    try:
        display[key] = data.decode("utf-8")
    except UnicodeDecodeError:
        display[key] = digest
    return True


# ── Store ────────────────────────────────────────────────────────────


def _lock_for(workspace: Path) -> threading.RLock:
    try:
        key = str(Path(workspace).resolve())
    except OSError:
        key = str(workspace)
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _LOCKS[key] = lock
        return lock


def _read_store(workspace: Path) -> dict[str, Any]:
    path = approvals_path(workspace)
    if not path.is_file():
        return {"servers": {}, "once": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PreviewApprovalError(f"approvals.json is unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise PreviewApprovalError("approvals.json must be a JSON object")
    data.setdefault("servers", {})
    data.setdefault("once", {})
    if not isinstance(data["servers"], dict) or not isinstance(data["once"], dict):
        raise PreviewApprovalError("approvals.json has an invalid shape")
    return data


def _write_store(workspace: Path, store: dict[str, Any]) -> None:
    path = approvals_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_json_atomic(path, store)


def _server_record(store: dict[str, Any], server_id: str) -> dict[str, Any] | None:
    raw = store.get("servers", {}).get(server_id)
    return raw if isinstance(raw, dict) else None


def _once_record(store: dict[str, Any], server_id: str) -> dict[str, Any] | None:
    raw = store.get("once", {}).get(server_id)
    return raw if isinstance(raw, dict) else None
