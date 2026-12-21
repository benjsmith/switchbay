"""Load workspace UI config (`mode.json`).

A mode declares what the workbench shows: pinned center tabs, nav roots,
agent presets, model ladder, default chat agent, workspace kind, and
whether the Curiosity Engine wiki is enabled.

Config location
---------------
By default, `mode.json` lives in the machine-local state dir:

    statedir.workspace_state_dir(workspace) / "config" / "mode.json"

so opening a plain folder never writes untracked files inside the
repository. Workspaces that already have `<workspace>/.workbench/mode.json`
keep reading and writing that legacy file.

If `mode.json` is missing, `load()` returns the default for the resolved
workspace kind so the UI degrades gracefully on any folder.

Workspace kind
--------------
`workspace_kind` is `"plain"` or `"wiki"`. `"wiki": {"enabled": bool}`
mirrors that. When those fields are absent:

  * a folder with `wiki/` or a legacy `.workbench/mode.json` is a wiki
    workspace (`wiki.enabled: true`);
  * any other folder is plain (`wiki.enabled: false`).

Model ladder
------------
The model ladder is a **CE-curation construct** (2026-07-24 reframe):
it configures the models used by CE actions (curate / ingest) and their
fan-out. Three roles:

  · `hard`    → the curate **orchestrator** — defaults to the picker
    selection when unset (an unset rung means "use the picker"); pin it
    only to run curation on a *different* model than the rail.
  · `normal`  → CE fan-out **workers**.
  · `trivial` → cheap CE **sub-calls**.

Ordinary rail chat always uses the picker, never the ladder. Micro-edits
have their OWN fast-model setting (`micro_edits.models`), also decoupled
from this ladder. See `routing_status` for how these surface in the UI.

The optional `model_ladder` field maps difficulty → `{provider, model, effort?}`:

    "model_ladder": {
        "trivial": {"provider": "anthropic", "model": "claude-haiku-4-5-20251001", "effort": "low"},
        "normal":  {"provider": "anthropic", "model": "claude-sonnet-4-6"},
        "hard":    {"provider": "anthropic", "model": "claude-opus-4-7", "effort": "high"}
    }

`effort` is optional. Same model + lower effort is a valid cheaper
rung (no need to pick a weaker model). Unset effort inherits the
picker / pair default via `routing_status.effort_for`.

Each rung names its own provider so a ladder can MIX providers — e.g.
trivial → a small local Ollama model for cheapness, normal → a hosted
Sonnet, hard → Opus for the heavy lifts. Provider-monomorphic ladders
work too: when a provider only exposes one model (some Ollama configs,
a single-model local setup) all three rungs point to
the same (provider, model) and the planner's difficulty rating
becomes a pure annotation.

Missing rung: falls back to the active default provider + its
effective model. Missing ladder entirely: every difficulty falls
back the same way. Workers from `_dispatch_fanout` call
`resolve_for_difficulty(...)` to pick.
"""

from __future__ import annotations

import copy
import json
import threading
from pathlib import Path
from typing import Any

from . import atomicio
from . import statedir


DIFFICULTIES = ("trivial", "normal", "hard")

WORKSPACE_KIND_PLAIN = "plain"
WORKSPACE_KIND_WIKI = "wiki"
WORKSPACE_KINDS = frozenset({WORKSPACE_KIND_PLAIN, WORKSPACE_KIND_WIKI})

# Wiki-oriented core tabs. Plain workspaces leave these unpinned unless
# the user pins them back.
WIKI_ORIENTED_TAB_IDS = frozenset({
    "graph", "editor", "table", "spreadsheet", "plot", "sketch", "library",
})


DEFAULT_MODE: dict[str, Any] = {
    "name": "default",
    "tabs": [
        {"id": "graph", "title": "Graph", "kind": "graph"},
        {"id": "editor", "title": "Editor", "kind": "markdown"},
        {"id": "table", "title": "Table", "kind": "duckdb"},
        {"id": "spreadsheet", "title": "Sheet", "kind": "univer"},
        {"id": "plot", "title": "Plot", "kind": "vega"},
        {"id": "sketch", "title": "Sketch", "kind": "sketch"},
        {"id": "library", "title": "Library", "kind": "library"},
        {"id": "projects", "title": "Projects", "kind": "projects"},
        # Last core tab, before pack/user tabs. Schedules live on this
        # dashboard rather than as their own strip entry.
        {"id": "agents", "title": "Agents", "kind": "agents"},
    ],
    # No default ladder — without one, all difficulties resolve to the
    # active provider's effective model and the user-visible behaviour
    # is identical to pre-ladder. Users opt in by populating mode.json
    # or via the Settings panel.
    "model_ladder": {},
}

PLAIN_DEFAULT_MODE: dict[str, Any] = {
    "name": "default",
    "tabs": [
        {"id": "projects", "title": "Projects", "kind": "projects"},
        {"id": "agents", "title": "Agents", "kind": "agents"},
    ],
    "model_ladder": {},
}


_MODE_LOCKS: dict[str, threading.Lock] = {}
_MODE_LOCKS_GUARD = threading.Lock()


def _workspace_key(workspace: Path) -> str:
    try:
        return str(Path(workspace).expanduser().resolve())
    except OSError:
        return str(Path(workspace).expanduser())


def mode_lock(workspace: Path) -> threading.Lock:
    """Per-workspace lock for mode.json read-modify-write."""
    key = _workspace_key(workspace)
    with _MODE_LOCKS_GUARD:
        lock = _MODE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _MODE_LOCKS[key] = lock
        return lock


def legacy_mode_path(workspace: Path) -> Path:
    """In-repo config used by workspaces created before this change."""
    return Path(workspace) / ".workbench" / "mode.json"


def state_mode_path(workspace: Path) -> Path:
    """Default machine-local config path (outside the git repo)."""
    return statedir.workspace_state_dir(workspace) / "config" / "mode.json"


def existing_mode_path(workspace: Path) -> Path | None:
    """Path of the mode.json that currently exists, if any.

    Legacy in-repo file wins so existing workspaces keep working
    without a move.
    """
    legacy = legacy_mode_path(workspace)
    if legacy.is_file():
        return legacy
    state = state_mode_path(workspace)
    if state.is_file():
        return state
    return None


def mode_write_path(workspace: Path) -> Path:
    """Where a save should land.

    Existing legacy files keep being written in place. Every other
    workspace writes to the machine-local state dir.
    """
    legacy = legacy_mode_path(workspace)
    if legacy.is_file():
        return legacy
    return state_mode_path(workspace)


def has_wiki_dir(workspace: Path) -> bool:
    return (Path(workspace) / "wiki").is_dir()


def is_legacy_wiki_workspace(workspace: Path) -> bool:
    """True when this folder already looks like a wiki workspace."""
    return has_wiki_dir(workspace) or legacy_mode_path(workspace).is_file()


def _explicit_wiki_enabled(data: dict[str, Any] | None) -> bool | None:
    if not isinstance(data, dict):
        return None
    wiki = data.get("wiki")
    if isinstance(wiki, dict) and "enabled" in wiki:
        return bool(wiki.get("enabled"))
    if "wiki_enabled" in data:
        return bool(data.get("wiki_enabled"))
    return None


def _explicit_workspace_kind(data: dict[str, Any] | None) -> str | None:
    if not isinstance(data, dict):
        return None
    kind = str(data.get("workspace_kind") or "").strip().lower()
    if kind in WORKSPACE_KINDS:
        return kind
    return None


def resolve_workspace_kind(
    workspace: Path, data: dict[str, Any] | None = None,
) -> tuple[str, bool]:
    """Return ``(workspace_kind, wiki_enabled)`` for this folder.

    Explicit settings win. Otherwise a `wiki/` directory or a legacy
    `.workbench/mode.json` means wiki; anything else is plain.
    """
    enabled = _explicit_wiki_enabled(data)
    kind = _explicit_workspace_kind(data)
    if enabled is not None:
        return (WORKSPACE_KIND_WIKI if enabled else WORKSPACE_KIND_PLAIN), enabled
    if kind is not None:
        return kind, kind == WORKSPACE_KIND_WIKI
    if is_legacy_wiki_workspace(workspace):
        return WORKSPACE_KIND_WIKI, True
    return WORKSPACE_KIND_PLAIN, False


def wiki_enabled(workspace: Path) -> bool:
    return resolve_workspace_kind(workspace, _read_raw(workspace))[1]


def workspace_kind(workspace: Path) -> str:
    return resolve_workspace_kind(workspace, _read_raw(workspace))[0]


def default_mode_for(workspace: Path, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """Default mode dict for this workspace's resolved kind."""
    _kind, enabled = resolve_workspace_kind(workspace, data)
    base = DEFAULT_MODE if enabled else PLAIN_DEFAULT_MODE
    return copy.deepcopy(base)


def wiki_oriented_tabs() -> list[dict[str, Any]]:
    return [
        copy.deepcopy(t)
        for t in DEFAULT_MODE.get("tabs", [])
        if isinstance(t, dict) and str(t.get("id") or "") in WIKI_ORIENTED_TAB_IDS
    ]


def _read_raw(workspace: Path) -> dict[str, Any] | None:
    path = existing_mode_path(workspace)
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _apply_kind_fields(workspace: Path, data: dict[str, Any]) -> dict[str, Any]:
    kind, enabled = resolve_workspace_kind(workspace, data)
    data["workspace_kind"] = kind
    wiki = data.get("wiki")
    wiki_obj = dict(wiki) if isinstance(wiki, dict) else {}
    wiki_obj["enabled"] = enabled
    data["wiki"] = wiki_obj
    return data


def load(workspace: Path) -> dict[str, Any]:
    raw = _read_raw(workspace)
    if raw is None:
        data = default_mode_for(workspace)
        return _apply_kind_fields(workspace, data)
    data = copy.deepcopy(raw)
    kind, enabled = resolve_workspace_kind(workspace, data)
    defaults = DEFAULT_MODE if enabled else PLAIN_DEFAULT_MODE
    if "tabs" not in data:
        # A file that names only a ladder (or a name) keeps what it names
        # and takes the default tabs for this workspace kind.
        data = {**copy.deepcopy(defaults), **data}
    # Older mode.json files may predate the ladder; fill the field so
    # consumers can read it unconditionally.
    data.setdefault("model_ladder", {})
    # Migration: the reveal "slides" tab was removed (the Sketch deck
    # carousel is the single deck surface). Drop any persisted slides
    # tab so existing workspaces don't render a now-unregistered kind.
    tabs = data.get("tabs")
    if isinstance(tabs, list):
        data["tabs"] = _normalize_tabs(tabs)
    data["workspace_kind"] = kind
    return _apply_kind_fields(workspace, data)


def save(workspace: Path, data: dict[str, Any]) -> Path:
    """Persist mode.json atomically under the workspace lock.

    Writes the legacy in-repo file when it already exists; otherwise
    writes to the machine-local state dir. Returns the path written.
    """
    if not isinstance(data, dict):
        raise TypeError("mode.json payload must be a dict")
    payload = copy.deepcopy(data)
    _apply_kind_fields(workspace, payload)
    path = mode_write_path(workspace)
    with mode_lock(workspace):
        path.parent.mkdir(parents=True, exist_ok=True)
        atomicio.write_json_atomic(path, payload)
    return path


def load_for_write(workspace: Path) -> dict[str, Any] | None:
    """Load a mutable mode dict for a write.

    Missing file → default for this workspace kind. Unreadable file →
    None so callers can refuse the write.
    """
    path = existing_mode_path(workspace)
    if path is None:
        return load(workspace)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if "tabs" not in data or not isinstance(data.get("tabs"), list):
        seeded = load(workspace)
        data = {**seeded, **data, "tabs": list(seeded.get("tabs") or [])}
    return data


_DROPPED_TAB_KINDS = frozenset({"slides", "schedules"})


def _core_tab_ids() -> set[str]:
    ids = {
        str(t.get("id"))
        for t in DEFAULT_MODE.get("tabs", [])
        if isinstance(t, dict) and t.get("id")
    }
    ids.update(
        str(t.get("id"))
        for t in PLAIN_DEFAULT_MODE.get("tabs", [])
        if isinstance(t, dict) and t.get("id")
    )
    return ids


def _normalize_tabs(tabs: list[Any]) -> list[Any]:
    """Drop retired kinds, promote Agents to last core tab.

    Older mode.json files had Agents as ``source: system`` (trailing
    strip group) and a standalone Schedules tab. Both are folded into
    the Agents dashboard now.
    """
    core_ids = _core_tab_ids()
    kept: list[Any] = []
    agents: dict[str, Any] | None = None
    for t in tabs:
        if not isinstance(t, dict):
            continue
        kind = str(t.get("kind") or "")
        if kind in _DROPPED_TAB_KINDS:
            continue
        if kind == "agents" or str(t.get("id") or "") == "agents":
            row = dict(t)
            row["id"] = str(row.get("id") or "agents")
            row["title"] = str(row.get("title") or "Agents")
            row["kind"] = "agents"
            row.pop("source", None)
            agents = row
            continue
        kept.append(t)
    if agents is None:
        agents = {"id": "agents", "title": "Agents", "kind": "agents"}
    last_core = -1
    for i, t in enumerate(kept):
        if str(t.get("id") or "") in core_ids:
            last_core = i
    insert_at = last_core + 1 if last_core >= 0 else len(kept)
    kept.insert(insert_at, agents)
    return kept


def sanitize_ladder(raw) -> dict[str, dict[str, str]]:
    """Drop anything that isn't a `{provider, model}` rung keyed by a
    known difficulty. Optional `effort` is kept when non-empty.
    Shared by the workspace and GLOBAL ladders."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for diff in DIFFICULTIES:
        rung = raw.get(diff)
        if not isinstance(rung, dict):
            continue
        provider = str(rung.get("provider") or "").strip()
        model = str(rung.get("model") or "").strip()
        if not provider or not model:
            continue
        row = {"provider": provider, "model": model}
        effort = str(rung.get("effort") or "").strip()
        if effort:
            row["effort"] = effort
        out[diff] = row
    return out


def get_ladder(workspace: Path) -> dict[str, dict[str, str]]:
    """This workspace's OWN ladder rungs (overrides only — see
    `effective_ladder` for what actually applies). Empty dict = no
    per-workspace overrides."""
    return sanitize_ladder(load(workspace).get("model_ladder"))


def global_ladder() -> dict[str, dict[str, str]]:
    """The app-level default ladder (2026-07-05 ruling: ladders apply
    GLOBALLY by default, adjustable per workspace — e.g. a software
    workspace overrides `hard` to a stronger model while a literature
    workspace keeps the defaults). Stored in settings.json."""
    from . import app_settings

    return sanitize_ladder(app_settings.load().get("model_ladder"))


def set_global_ladder(ladder) -> dict[str, dict[str, str]]:
    from . import app_settings

    sanitised = sanitize_ladder(ladder)
    data = app_settings.load()
    data["model_ladder"] = sanitised
    app_settings.save(data)
    return sanitised


def effective_ladder(workspace: Path) -> dict[str, dict[str, str]]:
    """What actually applies: global defaults, overridden RUNG BY RUNG
    by the workspace's own entries."""
    return {**global_ladder(), **get_ladder(workspace)}


def set_ladder(
    workspace: Path, ladder: dict[str, dict[str, str]],
) -> dict[str, dict[str, str]]:
    """Persist a (sanitised) ladder back to mode.json. Creates
    mode.json if it didn't exist (preserving the rest of DEFAULT_MODE).
    Returns the saved ladder so callers don't have to re-load."""
    sanitised = sanitize_ladder(ladder)
    current = load_for_write(workspace)
    if current is None:
        current = default_mode_for(workspace)
        current["model_ladder"] = {}
    current["model_ladder"] = sanitised
    save(workspace, current)
    return sanitised


def _tab_ids(tabs: list[Any]) -> set[str]:
    return {
        str(t.get("id"))
        for t in tabs
        if isinstance(t, dict) and t.get("id")
    }


def _ensure_wiki_default_tabs(tabs: list[Any]) -> list[Any]:
    """Put wiki-oriented core tabs back in DEFAULT_MODE order."""
    present = _tab_ids(tabs)
    out = list(tabs)
    for dt in DEFAULT_MODE.get("tabs", []):
        if not isinstance(dt, dict):
            continue
        tid = str(dt.get("id") or "")
        if not tid or tid in present:
            continue
        if tid not in WIKI_ORIENTED_TAB_IDS and tid not in {"projects", "agents"}:
            continue
        # Insert before the first later default tab that is present.
        insert_at = len(out)
        seen_self = False
        default_ids = [
            str(t.get("id"))
            for t in DEFAULT_MODE.get("tabs", [])
            if isinstance(t, dict) and t.get("id")
        ]
        later = set()
        for did in default_ids:
            if did == tid:
                seen_self = True
                continue
            if seen_self:
                later.add(did)
        for i, existing in enumerate(out):
            if isinstance(existing, dict) and str(existing.get("id") or "") in later:
                insert_at = i
                break
        out.insert(insert_at, copy.deepcopy(dt))
        present.add(tid)
    return _normalize_tabs(out)


def _strip_wiki_oriented_tabs(tabs: list[Any]) -> list[Any]:
    kept: list[Any] = []
    for t in tabs:
        if isinstance(t, dict) and str(t.get("id") or "") in WIKI_ORIENTED_TAB_IDS:
            continue
        kept.append(t)
    return kept


def set_wiki_enabled(workspace: Path, enabled: bool) -> dict[str, Any]:
    """Toggle wiki scaffolding surfaces for this workspace.

    Enabling sets ``wiki.enabled`` and ``workspace_kind: wiki`` and
    restores wiki-oriented default tabs. Disabling sets both to plain
    and unpins wiki-oriented tabs. Existing wiki files stay on disk.
    """
    current = load_for_write(workspace)
    if current is None:
        current = load(workspace)
    tabs = current.get("tabs")
    if not isinstance(tabs, list):
        tabs = list(default_mode_for(workspace, current).get("tabs") or [])
    if enabled:
        current["tabs"] = _ensure_wiki_default_tabs(tabs)
    else:
        current["tabs"] = _normalize_tabs(_strip_wiki_oriented_tabs(tabs))
    current["workspace_kind"] = (
        WORKSPACE_KIND_WIKI if enabled else WORKSPACE_KIND_PLAIN
    )
    wiki = current.get("wiki")
    wiki_obj = dict(wiki) if isinstance(wiki, dict) else {}
    wiki_obj["enabled"] = bool(enabled)
    current["wiki"] = wiki_obj
    save(workspace, current)
    return load(workspace)


def pin_core_tab(workspace: Path, tab_id: str) -> dict[str, Any] | None:
    """Pin a core tab (including wiki-oriented ones) into mode.json."""
    tid = str(tab_id or "").strip()
    spec = next(
        (
            t for t in DEFAULT_MODE.get("tabs", [])
            if isinstance(t, dict) and str(t.get("id") or "") == tid
        ),
        None,
    )
    if spec is None:
        return None
    current = load_for_write(workspace)
    if current is None:
        return None
    tabs = current.get("tabs")
    if not isinstance(tabs, list):
        tabs = []
    if tid in _tab_ids(tabs):
        current["tabs"] = tabs
        save(workspace, current)
        return copy.deepcopy(spec)
    tabs = list(tabs)
    tabs.append(copy.deepcopy(spec))
    current["tabs"] = _normalize_tabs(tabs)
    save(workspace, current)
    return copy.deepcopy(spec)


def unpin_core_tab(workspace: Path, tab_id: str) -> bool:
    """Unpin a wiki-oriented core tab. Wiki workspaces keep their
    default tabs via compose self-heal; this is for plain workspaces
    and explicit pin-back."""
    tid = str(tab_id or "").strip()
    if tid not in WIKI_ORIENTED_TAB_IDS:
        return False
    current = load_for_write(workspace)
    if current is None:
        return False
    tabs = current.get("tabs")
    if not isinstance(tabs, list):
        return False
    kept = [
        t for t in tabs
        if not (isinstance(t, dict) and str(t.get("id") or "") == tid)
    ]
    if len(kept) == len(tabs):
        return False
    current["tabs"] = kept
    save(workspace, current)
    return True


def resolve_for_difficulty(
    workspace: Path, difficulty: str | None,
) -> tuple[str | None, str | None]:
    """Map difficulty → (provider, model). Returns (None, None) when
    no ladder rung applies — caller falls back to the active default
    provider + its effective model. `difficulty=None` matches the
    "normal" rung (so non-fan-out callers can still consult the ladder
    as a default-model override if they want, though currently we
    only use it from fan-out workers)."""
    ladder = effective_ladder(workspace)
    key = difficulty if difficulty in DIFFICULTIES else "normal"
    rung = ladder.get(key)
    if rung is None:
        return None, None
    return rung["provider"], rung["model"]


def rung_effort(workspace: Path, difficulty: str | None) -> str | None:
    """Pinned reasoning effort on a ladder rung, or None to inherit."""
    ladder = effective_ladder(workspace)
    key = difficulty if difficulty in DIFFICULTIES else "normal"
    rung = ladder.get(key)
    if not rung:
        return None
    effort = str(rung.get("effort") or "").strip()
    return effort or None
