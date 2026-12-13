"""Workspace scope for Pi tool calls.

Pi's curator has no shell, but a few tool inputs name files: a page
body file for ce_score_diff, a sweep JSON file, ce_run script
arguments. A model that cannot commit tends to reach for /tmp or
wiki/.git/config through them and retries when the tool fails in an
unclear way. This check refuses those inputs up front, with one clear
message, before the tool runs.

    reason = out_of_scope(tool, payload, workspace)   # None when in scope
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

# Input fields that name a file or directory.
PATH_FIELDS = ("page", "path", "new_text_file", "new_file", "json_file", "extraction", "cwd")

HINT = (
    " Stay inside this workspace: write wiki pages with ce_score_diff and commit "
    "with ce_wiki_commit, which sets the commit identity itself. Do not retry this call."
)


def _bad_path(value: str, workspace: Path) -> str | None:
    """Why a path-like value leaves the workspace, or None."""
    candidate = Path(value).expanduser()
    full = candidate if candidate.is_absolute() else workspace / candidate
    resolved = full.resolve(strict=False)
    if resolved != workspace and workspace not in resolved.parents:
        return f"{value!r} is outside the workspace"
    if ".git" in resolved.relative_to(workspace).parts:
        return f"{value!r} is inside a git directory"
    return None


def _run_args(raw: Any) -> list[str]:
    """ce_run args arrive as a JSON array string, a list, or a command line."""
    if isinstance(raw, list):
        return [str(a) for a in raw]
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, list):
        return [str(a) for a in parsed]
    try:
        return shlex.split(raw)
    except ValueError:
        return raw.split()


def _looks_like_path(arg: str) -> bool:
    return arg.startswith(("/", "~", "..")) or ".git" in Path(arg).parts or "/../" in arg


def out_of_scope(tool: str, payload: dict[str, Any], workspace: Path) -> str | None:
    for field in PATH_FIELDS:
        value = payload.get(field)
        if isinstance(value, str) and value.strip():
            bad = _bad_path(value.strip(), workspace)
            if bad:
                return f"{tool}.{field}: {bad}." + HINT
    if tool == "ce_run":
        for arg in _run_args(payload.get("args")):
            value = arg.split("=", 1)[1] if arg.startswith("--") and "=" in arg else arg
            if _looks_like_path(value):
                bad = _bad_path(value, workspace)
                if bad:
                    return f"ce_run argument {bad}." + HINT
    return None
