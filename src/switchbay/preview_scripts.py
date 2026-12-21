"""Resolve Live Preview argv into namespaced script hashes.

Only explicitly recognized and hashed commands are ``resolvable``.
Unknown runners (``npx``, ``vite``, ``deno``, …) fail closed so
``allow_always`` cannot be granted for an unhashed binary. A path that
resolves to a file inside the workspace is hashed like ``bash <file>``.

Hash keys are namespaced so two different artifacts never overwrite
each other:

    pkg:<resolved-package.json>:<script>
    make:<resolved-makefile>:<target>
    file:<resolved-path>
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import preview_make

SCRIPT_RECURSION_LIMIT = 8
_DYNAMIC_RE = re.compile(r"[$`]|\$\(|\$\{")
_PYTHON_RE = re.compile(r"^python(?:3(?:\.\d+)?)?$")
_WIN_RUNNER_SUFFIX = re.compile(r"\.(?:exe|cmd|bat)$", re.IGNORECASE)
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
_NPM_VALUE_FLAGS = frozenset({
    "--prefix", "--workspace", "-w", "--userconfig", "--cache", "--script-shell",
})
_PNPM_VALUE_FLAGS = frozenset({
    "--dir", "-C", "--filter", "-F", "--workspace-dir",
})
_YARN_VALUE_FLAGS = frozenset({"--cwd", "--mutex", "--cache-folder"})
_BUN_VALUE_FLAGS = frozenset({"--cwd", "--config"})
_MAKE_VALUE_FLAGS = frozenset({"-f", "--file", "-C", "--directory", "-I", "--include-dir"})
_NODE_VALUE_FLAGS = frozenset({
    "-r", "--require", "--import", "--loader", "--experimental-loader",
    "--conditions", "-C", "--input-type", "--inspect-port", "--title",
    "--redirect-warnings", "--trace-event-categories",
})
_NODE_INLINE_FLAGS = frozenset({"-e", "--eval", "-p", "--print"})
_PYTHON_VALUE_FLAGS = frozenset({"-W", "-X", "--check-hash-based-pycs"})
_PYTHON_INLINE_FLAGS = frozenset({"-c", "-m"})
_SHELL_VALUE_FLAGS = frozenset({"-O", "+O", "--rcfile", "--init-file"})
_SHELL_INLINE_FLAGS = frozenset({"-c"})
_CWD_FLAGS = {
    "npm": frozenset({"--prefix"}),
    "pnpm": frozenset({"--dir", "-C"}),
    "yarn": frozenset({"--cwd"}),
    "bun": frozenset({"--cwd"}),
}


@dataclass(frozen=True)
class PackageScript:
    manager: str
    script: str
    workdir: Path


@dataclass(frozen=True)
class MakeTarget:
    target: str | None
    workdir: Path
    makefile: Path | None


@dataclass(frozen=True)
class ScriptFiles:
    paths: tuple[str, ...]
    workdir: Path


@dataclass(frozen=True)
class WorkspaceExecutable:
    path: str
    workdir: Path


@dataclass(frozen=True)
class Unresolvable:
    reason: str


Invocation = PackageScript | MakeTarget | ScriptFiles | WorkspaceExecutable | Unresolvable


@dataclass
class ScriptResolution:
    hashes: dict[str, str] = field(default_factory=dict)
    display: dict[str, str] = field(default_factory=dict)
    resolvable: bool = True


def resolve_argv_scripts(
    workspace: Path,
    cwd: Path,
    argv: list[str],
) -> ScriptResolution:
    """Classify ``argv`` and hash every resolved script artifact."""
    result = ScriptResolution()
    invocation = classify_argv(workspace, cwd, argv)
    ok = _apply_invocation(workspace, invocation, result, depth=0, stack=())
    result.resolvable = ok
    return result


def runner_name(argv0: str) -> str:
    """Runner basename used for matching, without a Windows suffix.

    ``python.exe``, ``PYTHON.EXE``, and ``npm.cmd`` compare as
    ``python`` and ``npm``. The suffix strip is case-insensitive and
    only removes one trailing ``.exe``, ``.cmd``, or ``.bat``.
    """
    raw = str(argv0 or "").replace("\\", "/")
    name = Path(raw).name
    stripped = _WIN_RUNNER_SUFFIX.sub("", name)
    return stripped.casefold()


def classify_argv(workspace: Path, cwd: Path, argv: list[str]) -> Invocation:
    if not argv:
        return Unresolvable("empty argv")
    runner = runner_name(argv[0])
    if runner == "npm":
        return _classify_npm(workspace, cwd, argv)
    if runner == "pnpm":
        return _classify_pnpm_yarn(workspace, cwd, argv, manager="pnpm", builtins=_PNPM_BUILTINS)
    if runner == "yarn":
        return _classify_pnpm_yarn(workspace, cwd, argv, manager="yarn", builtins=_YARN_BUILTINS)
    if runner == "bun":
        return _classify_bun(workspace, cwd, argv)
    if runner == "make":
        return _classify_make(workspace, cwd, argv)
    if runner == "node" or runner == "bash" or runner == "sh" or _PYTHON_RE.match(runner):
        return _classify_file_runner(workspace, cwd, argv, runner)
    return _classify_workspace_executable(workspace, cwd, argv[0])


def pkg_key(package_json: Path, script: str) -> str:
    return f"pkg:{package_json.resolve()}:{script}"


def make_key(makefile: Path, target: str) -> str:
    return f"make:{makefile.resolve()}:{target}"


def file_key(path: Path) -> str:
    return f"file:{path.resolve()}"


def _apply_invocation(
    workspace: Path,
    invocation: Invocation,
    result: ScriptResolution,
    *,
    depth: int,
    stack: tuple[str, ...],
) -> bool:
    if isinstance(invocation, Unresolvable):
        return False
    if isinstance(invocation, PackageScript):
        return _hash_package_script(
            workspace, invocation.workdir, invocation.script, result,
            depth=depth, stack=stack,
        )
    if isinstance(invocation, MakeTarget):
        return _hash_make_target(
            workspace, invocation, result, depth=depth, stack=stack,
        )
    if isinstance(invocation, ScriptFiles):
        ok = True
        for raw in invocation.paths:
            if not _hash_script_file(workspace, invocation.workdir, raw, result):
                ok = False
        return ok
    if isinstance(invocation, WorkspaceExecutable):
        return _hash_script_file(workspace, invocation.workdir, invocation.path, result)
    return False


def _classify_npm(workspace: Path, cwd: Path, argv: list[str]) -> Invocation:
    parsed = _parse_manager_args(workspace, cwd, argv, "npm", _NPM_VALUE_FLAGS)
    if isinstance(parsed, Unresolvable):
        return parsed
    workdir, rest = parsed
    if not rest or rest[0] not in {"run", "run-script"}:
        return Unresolvable("npm command is not a named script")
    rest = rest[1:]
    i, _opts = _consume_options(rest, 0, _NPM_VALUE_FLAGS)
    if i >= len(rest) or rest[i] == "--" or _DYNAMIC_RE.search(rest[i]):
        return Unresolvable("npm script name is missing or dynamic")
    return PackageScript(manager="npm", script=rest[i], workdir=workdir)


def _classify_pnpm_yarn(
    workspace: Path,
    cwd: Path,
    argv: list[str],
    *,
    manager: str,
    builtins: frozenset[str],
) -> Invocation:
    flags = _PNPM_VALUE_FLAGS if manager == "pnpm" else _YARN_VALUE_FLAGS
    parsed = _parse_manager_args(workspace, cwd, argv, manager, flags)
    if isinstance(parsed, Unresolvable):
        return parsed
    workdir, rest = parsed
    saw_run = False
    if rest and rest[0] == "run":
        saw_run = True
        rest = rest[1:]
        i, _opts = _consume_options(rest, 0, flags)
        rest = rest[i:]
    if not rest or rest[0] == "--" or _DYNAMIC_RE.search(rest[0]):
        return Unresolvable(f"{manager} script name is missing or dynamic")
    script = rest[0]
    if not saw_run and script in builtins:
        return Unresolvable(f"{manager} builtin {script!r} is not a package script")
    return PackageScript(manager=manager, script=script, workdir=workdir)


def _classify_bun(workspace: Path, cwd: Path, argv: list[str]) -> Invocation:
    parsed = _parse_manager_args(workspace, cwd, argv, "bun", _BUN_VALUE_FLAGS)
    if isinstance(parsed, Unresolvable):
        return parsed
    workdir, rest = parsed
    if not rest:
        return Unresolvable("bun command is missing a script")
    if rest[0] == "run":
        rest = rest[1:]
        i, _opts = _consume_options(rest, 0, _BUN_VALUE_FLAGS)
        rest = rest[i:]
        if not rest or rest[0] == "--" or _DYNAMIC_RE.search(rest[0]):
            return Unresolvable("bun script name is missing or dynamic")
        return PackageScript(manager="bun", script=rest[0], workdir=workdir)
    return _classify_file_runner(workspace, workdir, ["bun", *rest], "bun")


def _classify_make(workspace: Path, cwd: Path, argv: list[str]) -> Invocation:
    i = 1
    workdir = cwd
    makefile: Path | None = None
    target: str | None = None
    while i < len(argv):
        part = argv[i]
        if part == "--":
            i += 1
            break
        if part in _MAKE_VALUE_FLAGS:
            if i + 1 >= len(argv):
                return Unresolvable(f"make flag {part} is missing a value")
            value = argv[i + 1]
            if part in {"-C", "--directory"}:
                resolved = _resolve_workdir(workspace, cwd, value)
                if resolved is None:
                    return Unresolvable("make -C directory escapes the workspace")
                workdir = resolved
            elif part in {"-f", "--file"}:
                makefile = _resolve_file(workspace, workdir, value)
                if makefile is None:
                    return Unresolvable("make -f file escapes the workspace")
            i += 2
            continue
        if part.startswith("-") and part != "-":
            i += 1
            continue
        if "=" in part and not part.startswith("-"):
            i += 1
            continue
        if _DYNAMIC_RE.search(part):
            return Unresolvable("make target is dynamic")
        target = part
        break
    return MakeTarget(target=target, workdir=workdir, makefile=makefile)


def _classify_file_runner(
    workspace: Path,
    cwd: Path,
    argv: list[str],
    runner: str,
) -> Invocation:
    value_flags, inline_flags = _runner_flags(runner)
    paths: list[str] = []
    i = 1
    while i < len(argv):
        part = argv[i]
        if part == "--":
            i += 1
            break
        if part in inline_flags:
            return Unresolvable(f"{runner} inline code cannot be hashed")
        if part in value_flags:
            if i + 1 >= len(argv):
                return Unresolvable(f"{runner} flag {part} is missing a value")
            value = argv[i + 1]
            if _looks_like_path(value):
                paths.append(value)
            i += 2
            continue
        if part.startswith("-") and part != "-":
            if "=" in part:
                _flag, value = part.split("=", 1)
                if _looks_like_path(value):
                    paths.append(value)
            i += 1
            continue
        break
    rest = argv[i:]
    if not rest:
        return Unresolvable(f"{runner} is missing a script file")
    entry = rest[0]
    if _DYNAMIC_RE.search(entry):
        return Unresolvable("script path is dynamic")
    paths.append(entry)
    for extra in rest[1:]:
        if extra.startswith("-"):
            continue
        if _existing_workspace_file(workspace, cwd, extra):
            paths.append(extra)
    # Deduplicate while preserving order.
    unique: list[str] = []
    for path in paths:
        if path not in unique:
            unique.append(path)
    return ScriptFiles(paths=tuple(unique), workdir=cwd)


def _classify_workspace_executable(
    workspace: Path,
    cwd: Path,
    raw: str,
) -> Invocation:
    if _DYNAMIC_RE.search(raw):
        return Unresolvable("executable path is dynamic")
    resolved = _resolve_file(workspace, cwd, raw)
    if resolved is None or not resolved.is_file():
        return Unresolvable(f"unrecognized runner {raw!r}")
    return WorkspaceExecutable(path=raw, workdir=cwd)


def _parse_manager_args(
    workspace: Path,
    cwd: Path,
    argv: list[str],
    manager: str,
    value_flags: frozenset[str],
) -> tuple[Path, list[str]] | Unresolvable:
    i, opts = _consume_options(argv, 1, value_flags)
    workdir = cwd
    for flag in _CWD_FLAGS.get(manager, ()):
        if flag in opts:
            resolved = _resolve_workdir(workspace, cwd, opts[flag])
            if resolved is None:
                return Unresolvable(f"{manager} {flag} escapes the workspace")
            workdir = resolved
    return workdir, argv[i:]


def _consume_options(
    argv: list[str],
    start: int,
    value_flags: frozenset[str],
) -> tuple[int, dict[str, str]]:
    i = start
    opts: dict[str, str] = {}
    while i < len(argv):
        part = argv[i]
        if part == "--":
            return i + 1, opts
        if not part.startswith("-") or part == "-":
            return i, opts
        if part.startswith("--") and "=" in part:
            flag, value = part.split("=", 1)
            if flag in value_flags:
                opts[flag] = value
            i += 1
            continue
        if part in value_flags:
            if i + 1 >= len(argv):
                return len(argv), opts
            opts[part] = argv[i + 1]
            i += 2
            continue
        i += 1
    return i, opts


def _runner_flags(runner: str) -> tuple[frozenset[str], frozenset[str]]:
    if runner == "node" or runner == "bun":
        return _NODE_VALUE_FLAGS, _NODE_INLINE_FLAGS
    if _PYTHON_RE.match(runner):
        return _PYTHON_VALUE_FLAGS, _PYTHON_INLINE_FLAGS
    return _SHELL_VALUE_FLAGS, _SHELL_INLINE_FLAGS


def _looks_like_path(value: str) -> bool:
    if not value or value.startswith("-"):
        return False
    return "/" in value or "\\" in value or "." in Path(value).name


def _resolve_workdir(workspace: Path, cwd: Path, raw: str) -> Path | None:
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = cwd / candidate
    try:
        resolved = candidate.resolve()
        resolved.relative_to(Path(workspace).resolve())
    except (OSError, ValueError):
        return None
    return resolved


def _resolve_file(workspace: Path, cwd: Path, raw: str) -> Path | None:
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = cwd / candidate
    try:
        resolved = candidate.resolve()
        resolved.relative_to(Path(workspace).resolve())
    except (OSError, ValueError):
        return None
    return resolved


def _existing_workspace_file(workspace: Path, cwd: Path, raw: str) -> bool:
    resolved = _resolve_file(workspace, cwd, raw)
    return resolved is not None and resolved.is_file()


def _hash_package_script(
    workspace: Path,
    cwd: Path,
    script: str,
    result: ScriptResolution,
    *,
    depth: int,
    stack: tuple[str, ...],
) -> bool:
    if depth > SCRIPT_RECURSION_LIMIT:
        return False
    package_path = (cwd / "package.json").resolve()
    key = pkg_key(package_path, script)
    if key in stack:
        return True
    scripts = _read_package_scripts(package_path)
    if scripts is None:
        return False
    body = scripts.get(script)
    if not isinstance(body, str):
        return False
    result.hashes[key] = _sha256_text(body)
    result.display[key] = body
    ok = True
    next_stack = stack + (key,)
    for hook in (f"pre{script}", f"post{script}"):
        if hook in scripts and isinstance(scripts.get(hook), str):
            if not _hash_package_script(
                workspace, cwd, hook, result, depth=depth + 1, stack=next_stack,
            ):
                ok = False
    if not _hash_script_body(
        workspace, cwd, body, result, depth=depth + 1, stack=next_stack,
        allow_dollar=False,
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
    result: ScriptResolution,
    *,
    depth: int,
    stack: tuple[str, ...],
    allow_dollar: bool,
) -> bool:
    if depth > SCRIPT_RECURSION_LIMIT:
        return False
    if not allow_dollar and _DYNAMIC_RE.search(body):
        return False
    ok = True
    for nested in _nested_package_scripts(body):
        if not _hash_package_script(
            workspace, cwd, nested, result, depth=depth, stack=stack,
        ):
            ok = False
    for nested_argv in _nested_commands(body):
        nested = resolve_argv_scripts(workspace, cwd, nested_argv)
        result.hashes.update(nested.hashes)
        result.display.update(nested.display)
        if not nested.resolvable:
            ok = False
    return ok


def _nested_package_scripts(body: str) -> list[str]:
    found: list[str] = []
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
        text = match.group(0)
        if runner == "pnpm" and nested in _PNPM_BUILTINS and " run " not in text:
            continue
        if runner == "yarn" and nested in _YARN_BUILTINS and " run " not in text:
            continue
        found.append(nested)
    return found


def _nested_commands(body: str) -> list[list[str]]:
    found: list[list[str]] = []
    try:
        tokens = shlex.split(body, posix=True)
    except ValueError:
        return found
    i = 0
    while i < len(tokens):
        token = tokens[i]
        name = runner_name(token)
        starts = (
            name in {"make", "node", "bash", "sh", "npm", "pnpm", "yarn", "bun"}
            or bool(_PYTHON_RE.match(name))
            or token.startswith("./")
            or token.startswith("../")
        )
        # Package-manager script calls are handled by _nested_package_scripts.
        if name in {"npm", "pnpm", "yarn", "bun"}:
            i += 1
            continue
        if starts:
            chunk = [token]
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
    invocation: MakeTarget,
    result: ScriptResolution,
    *,
    depth: int,
    stack: tuple[str, ...],
) -> bool:
    if depth > SCRIPT_RECURSION_LIMIT:
        return False
    makefile = invocation.makefile or preview_make.find_makefile(invocation.workdir)
    if makefile is None or not makefile.is_file():
        return False
    try:
        makefile.resolve().relative_to(Path(workspace).resolve())
    except (OSError, ValueError):
        return False
    try:
        text = makefile.read_text(encoding="utf-8")
    except OSError:
        return False
    rules = preview_make.parse_makefile(text)
    name = invocation.target or preview_make.default_make_target(rules)
    if not name or name not in rules:
        return False
    key = make_key(makefile, name)
    if key in stack:
        return True
    rule = rules[name]
    body = str(rule["recipe"])
    prereqs = list(rule["prereqs"])
    material = body + "\n# prereqs: " + " ".join(prereqs)
    result.hashes[key] = _sha256_text(material)
    result.display[key] = body if body else material
    ok = True
    next_stack = stack + (key,)
    for prereq in prereqs:
        if prereq in rules and preview_make.is_simple_prereq(prereq):
            nested = MakeTarget(
                target=prereq, workdir=invocation.workdir, makefile=makefile,
            )
            if not _hash_make_target(
                workspace, nested, result, depth=depth + 1, stack=next_stack,
            ):
                ok = False
    if body and not _hash_script_body(
        workspace, invocation.workdir, body, result,
        depth=depth + 1, stack=next_stack, allow_dollar=True,
    ):
        ok = False
    return ok


def _hash_script_file(
    workspace: Path,
    cwd: Path,
    raw_path: str,
    result: ScriptResolution,
) -> bool:
    resolved = _resolve_file(workspace, cwd, raw_path)
    if resolved is None or not resolved.is_file():
        return False
    try:
        data = resolved.read_bytes()
    except OSError:
        return False
    digest = hashlib.sha256(data).hexdigest()
    key = file_key(resolved)
    result.hashes[key] = digest
    try:
        result.display[key] = data.decode("utf-8")
    except UnicodeDecodeError:
        result.display[key] = digest
    return True


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
