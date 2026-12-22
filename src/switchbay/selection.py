"""Cross-tab selection layer.

A "selection" is the user's current focal item — initially a wiki
`page`, eventually also `file`, `rows` (DuckDB), `range` (Univer), etc.
Sidebar/Graph clicks write into it; tabs subscribe (via WS broadcast)
and re-render. Classic workspaces persist to
`<workspace>/.workbench/state/selection.json`. Plain folders and git
repos without an in-repo `.workbench/` directory persist the same file
under Switch Bay's machine-local workspace state dir so it survives
daemon restarts without dirtying git.

The shape is duck-typed (a free dict with `kind` + payload) — protocol
.py owns the canonical TypedDict declarations; this module just
serialises them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from . import atomicio
from . import statedir

_SELECTION_NAME = "selection.json"


def _path(workspace: Path) -> Path:
    return statedir.workspace_ui_state_dir(workspace) / _SELECTION_NAME


def load(workspace: Path) -> dict[str, Any] | None:
    for p in statedir.workspace_ui_state_read_paths(workspace, _SELECTION_NAME):
        if not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            return data
    return None


def save(workspace: Path, selection: dict[str, Any] | None) -> None:
    p = _path(workspace)
    p.parent.mkdir(parents=True, exist_ok=True)
    if selection is None:
        p.unlink(missing_ok=True)
        return
    atomicio.write_json_atomic(p, selection)
