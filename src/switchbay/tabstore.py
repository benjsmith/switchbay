"""User-tab metadata + soft-disable state.

Core tabs come from `modestore.DEFAULT_MODE`; pack tabs come from
`packstore.pack_tabs_for(...)`. Anything else in mode.json is a
"user" tab — typically agent-added via "+ New…" or hand-edited.

This module:
  * classifies each tab in `mode.json` as core / pack / user,
  * persists a per-tab enable/disable bit (so users can hide an
    experimental tab without deleting it from mode.json),
  * filters disabled user tabs out of the composed mode.

State file: `<workspace>/.workbench/tabs-state.json`
   { "<tab-id>": false }   # only explicit false entries are recorded
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any

from . import modestore
from . import atomicio


_STATE_FILE = "tabs-state.json"
log = logging.getLogger(__name__)


def _mutate_mode(
    workspace: Path,
    mutator,
    *,
    create: bool,
    missing,
):
    """Run a mode.json mutation under modestore.update().

    Unreadable files and a missing file with ``create=False`` return
    ``missing`` so existing tabstore callers keep their None/False/[]
    contracts.
    """
    try:
        result = modestore.update(workspace, mutator, create=create)
    except modestore.ModeFileUnreadable as exc:
        log.warning("mode.json unreadable at %s", exc.path)
        return missing
    if result is modestore.MISSING:
        return missing
    return result


# ── Core-id detection ──────────────────────────────────────────────


def _core_ids() -> set[str]:
    ids = {
        str(t.get("id"))
        for t in modestore.DEFAULT_MODE.get("tabs", [])
        if isinstance(t, dict) and t.get("id")
    }
    ids.update(
        str(t.get("id"))
        for t in modestore.PLAIN_DEFAULT_MODE.get("tabs", [])
        if isinstance(t, dict) and t.get("id")
    )
    return ids


def classify_source(tab: dict[str, Any]) -> str:
    """Return 'core' | 'pack' | 'user' | 'system' for one tab dict.
    Honours an explicit `source` if set; otherwise falls back to
    checking against DEFAULT_MODE's ids. `system` pins a tab to the
    right of the strip, past core/pack/user groups."""
    src = str(tab.get("source") or "").strip()
    if src in ("core", "pack", "user", "system"):
        return src
    return "core" if str(tab.get("id", "")) in _core_ids() else "user"


# ── State persistence ──────────────────────────────────────────────


def _state_path(workspace: Path) -> Path:
    return workspace / ".workbench" / _STATE_FILE


def _load_state(workspace: Path) -> dict[str, bool]:
    p = _state_path(workspace)
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): bool(v) for k, v in raw.items()}


def _save_state(workspace: Path, state: dict[str, bool]) -> None:
    p = _state_path(workspace)
    p.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_json_atomic(p, state)


def is_enabled(workspace: Path, tab_id: str) -> bool:
    state = _load_state(workspace)
    if tab_id in state:
        return state[tab_id]
    return True


def set_enabled(workspace: Path, tab_id: str, enabled: bool) -> None:
    state = _load_state(workspace)
    state[tab_id] = bool(enabled)
    _save_state(workspace, state)


# ── Thread scoping (control surface v1) ───────────────────────────
# A USER tab may carry `"thread": "<thread_id>"` in mode.json: the
# frontend shows it only while that thread is focused, so ad-hoc tabs
# built for one investigation stop crowding every other thread's view.
# Core / pack / system tabs are inherently workspace-level. The field
# flows through _compose_mode untouched (tab dicts pass whole);
# STATE-sync is the eventual richer home for shared tab state.


def set_thread_scope(
    workspace: Path, tab_id: str, thread_id: str | None,
) -> bool:
    """Scope a user tab to a thread, or back to workspace-wide with
    None. Edits mode.json in place. False when the tab is missing or
    isn't user-source."""
    def mutate(data: dict[str, Any]):
        tabs = data.get("tabs") if isinstance(data, dict) else None
        if not isinstance(tabs, list):
            return modestore.SkipWrite(False)
        for t in tabs:
            if isinstance(t, dict) and str(t.get("id") or "") == tab_id:
                if classify_source(t) != "user":
                    return modestore.SkipWrite(False)
                if thread_id:
                    t["thread"] = thread_id
                else:
                    t.pop("thread", None)
                return True
        return modestore.SkipWrite(False)

    return bool(_mutate_mode(workspace, mutate, create=False, missing=False))


def strip_thread_scopes(workspace: Path) -> int:
    """Unscope every thread-scoped tab. Used by /clear-rail-history —
    the wipe deletes all threads, and reverting tabs to workspace-wide
    beats orphaning them behind ids that can never focus again.
    Returns how many tabs were unscoped."""
    def mutate(data: dict[str, Any]):
        tabs = data.get("tabs") if isinstance(data, dict) else None
        if not isinstance(tabs, list):
            return modestore.SkipWrite(0)
        n = 0
        for t in tabs:
            if isinstance(t, dict) and "thread" in t:
                t.pop("thread", None)
                n += 1
        if not n:
            return modestore.SkipWrite(0)
        return n

    return int(_mutate_mode(workspace, mutate, create=False, missing=0) or 0)


# ── Terminal tabs (popped-out PTY threads) ─────────────────────────
# A terminal tab is a USER tab of kind "terminal" whose
# `payload.thread_id` names an `interactive-pty` thread. There is no
# standing Terminal tab kind in DEFAULT_MODE — each tab exists only
# because the user deliberately popped that terminal out of the rail
# (multi-terminal setups; room for coding-agent TUIs). NOT the same as
# the `thread` scope field: a terminal tab stays visible across thread
# switches — being switchable-to from anywhere is the point.

TERMINAL_TAB_KIND = "terminal"
REPORT_TAB_KIND = "report"
REPORT_TAB_ID = "report"
COMMS_TAB_KIND = "comms"
COMMS_TAB_ID = "comms"
REPORT_DOC_TAB_KIND = "report-doc"
REPORT_DOC_TAB_ID = "report-doc"
LIBRARY_TAB_KIND = "library"
LIBRARY_TAB_ID = "library"
HTML_DECK_TAB_KIND = "html-deck"
HTML_DECK_TAB_ID = "html-deck"
INTRO_TAB_KIND = "intro"
INTRO_TAB_ID = "intro"
HISTORY_TAB_KIND = "history"
HISTORY_TAB_ID = "thread-history"
MARKDOWN_TAB_KIND = "markdown"
# Easter egg: Settings → "fire thrusters?" opens a temporary Hopper tab
# hosting the bundled Mars Hopper game (static/mars-hopper/).
THRUSTERS_TAB_KIND = "thrusters"
THRUSTERS_TAB_ID = "thrusters"


def add_intro_tab(
    workspace: Path, *, pin_first: bool = False,
) -> dict[str, Any] | None:
    """Ensure the single Intro tab exists — it hosts the bundled
    intro-and-benchmark deck (served at `/api/intro`) in a sandboxed
    iframe. Idempotent. `pin_first` inserts it leftmost (used to greet
    on first install); `/intro` re-adds it (appended) after a close.
    Returns the tab dict, or None when mode.json is unreadable."""
    def mutate(data: dict[str, Any]):
        tabs = data.setdefault("tabs", [])
        if not isinstance(tabs, list):
            return modestore.SkipWrite(None)
        for t in tabs:
            if isinstance(t, dict) and t.get("kind") == INTRO_TAB_KIND:
                return modestore.SkipWrite(t)
        tab = {"id": INTRO_TAB_ID, "title": "Intro", "kind": INTRO_TAB_KIND,
               "source": "user", "payload": {}}
        if pin_first:
            tabs.insert(0, tab)
        else:
            tabs.append(tab)
        return tab

    return _mutate_mode(workspace, mutate, create=True, missing=None)


def add_history_tab(workspace: Path) -> dict[str, Any] | None:
    """Ensure the transient History tab exists. Idempotent; appends."""
    def mutate(data: dict[str, Any]):
        tabs = data.setdefault("tabs", [])
        if not isinstance(tabs, list):
            return modestore.SkipWrite(None)
        for t in tabs:
            if isinstance(t, dict) and t.get("kind") == HISTORY_TAB_KIND:
                return modestore.SkipWrite(t)
        tab = {
            "id": HISTORY_TAB_ID,
            "title": "History",
            "kind": HISTORY_TAB_KIND,
            "source": "user",
            "payload": {},
        }
        tabs.append(tab)
        return tab

    return _mutate_mode(workspace, mutate, create=True, missing=None)


def remove_history_tab(workspace: Path) -> bool:
    """Drop the transient History tab from mode.json."""
    def mutate(data: dict[str, Any]):
        tabs = data.get("tabs") if isinstance(data, dict) else None
        if not isinstance(tabs, list):
            return modestore.SkipWrite(False)
        kept = [
            t for t in tabs
            if not (isinstance(t, dict) and t.get("kind") == HISTORY_TAB_KIND)
        ]
        if len(kept) == len(tabs):
            return modestore.SkipWrite(False)
        data["tabs"] = kept
        return True

    return bool(_mutate_mode(workspace, mutate, create=False, missing=False))


def remove_intro_tab(workspace: Path) -> bool:
    """Drop the Intro tab from mode.json (the tab's own ✕ close).
    Returns True if a tab was removed. The global first-install marker
    stays set, so it won't reappear on the next boot — `/intro` is how
    you bring it back."""
    def mutate(data: dict[str, Any]):
        tabs = data.get("tabs") if isinstance(data, dict) else None
        if not isinstance(tabs, list):
            return modestore.SkipWrite(False)
        kept = [
            t for t in tabs
            if not (isinstance(t, dict) and t.get("kind") == INTRO_TAB_KIND)
        ]
        if len(kept) == len(tabs):
            return modestore.SkipWrite(False)
        data["tabs"] = kept
        return True

    return bool(_mutate_mode(workspace, mutate, create=False, missing=False))


def thrusters_tab_present(workspace: Path) -> bool:
    """True if the Mars Hopper easter-egg tab is in mode.json."""
    mode = modestore.load(workspace)
    for t in mode.get("tabs") or []:
        if isinstance(t, dict) and t.get("kind") == THRUSTERS_TAB_KIND:
            return True
    return False


def add_thrusters_tab(workspace: Path) -> dict[str, Any] | None:
    """Ensure the temporary Hopper tab exists (Settings easter egg).
    Idempotent; appends. Returns the tab dict, or None on unreadable
    mode.json."""
    def mutate(data: dict[str, Any]):
        tabs = data.setdefault("tabs", [])
        if not isinstance(tabs, list):
            return modestore.SkipWrite(None)
        for t in tabs:
            if isinstance(t, dict) and t.get("kind") == THRUSTERS_TAB_KIND:
                return modestore.SkipWrite(t)
        # source "user" so it is closable/ephemeral; kind is filtered out of
        # the Settings → User tabs list so the only on-ramp stays the egg.
        tab = {
            "id": THRUSTERS_TAB_ID,
            "title": "Hopper",
            "kind": THRUSTERS_TAB_KIND,
            "source": "user",
            "payload": {},
        }
        tabs.append(tab)
        return tab

    return _mutate_mode(workspace, mutate, create=True, missing=None)


def remove_thrusters_tab(workspace: Path) -> bool:
    """Drop the Hopper easter-egg tab. Returns True if removed."""
    def mutate(data: dict[str, Any]):
        tabs = data.get("tabs") if isinstance(data, dict) else None
        if not isinstance(tabs, list):
            return modestore.SkipWrite(False)
        kept = [
            t for t in tabs
            if not (isinstance(t, dict) and t.get("kind") == THRUSTERS_TAB_KIND)
        ]
        if len(kept) == len(tabs):
            return modestore.SkipWrite(False)
        data["tabs"] = kept
        return True

    return bool(_mutate_mode(workspace, mutate, create=False, missing=False))


def add_comms_tab(workspace: Path) -> dict[str, Any] | None:
    """Ensure the Comms review tab exists (email/Teams/Slack queue)."""
    def mutate(data: dict[str, Any]):
        tabs = data.setdefault("tabs", [])
        if not isinstance(tabs, list):
            return modestore.SkipWrite(None)
        for t in tabs:
            if isinstance(t, dict) and t.get("kind") == COMMS_TAB_KIND:
                return modestore.SkipWrite(t)
        tab = {
            "id": COMMS_TAB_ID, "title": "Comms", "kind": COMMS_TAB_KIND,
            "source": "user", "payload": {},
        }
        tabs.append(tab)
        return tab

    return _mutate_mode(workspace, mutate, create=True, missing=None)


def remove_comms_tab(workspace: Path) -> bool:
    def mutate(data: dict[str, Any]):
        tabs = data.get("tabs") if isinstance(data, dict) else None
        if not isinstance(tabs, list):
            return modestore.SkipWrite(False)
        kept = [
            t for t in tabs
            if not (isinstance(t, dict) and t.get("kind") == COMMS_TAB_KIND)
        ]
        if len(kept) == len(tabs):
            return modestore.SkipWrite(False)
        data["tabs"] = kept
        return True

    return bool(_mutate_mode(workspace, mutate, create=False, missing=False))


def add_report_tab(workspace: Path) -> dict[str, Any] | None:
    """Ensure the single, reusable Report tab exists (a capable model's
    `create_report` output renders here). Idempotent — one tab hosts
    whatever report the latest `open_report` points at. Returns the tab
    dict, or None when mode.json is unreadable."""
    def mutate(data: dict[str, Any]):
        tabs = data.setdefault("tabs", [])
        if not isinstance(tabs, list):
            return modestore.SkipWrite(None)
        for t in tabs:
            if isinstance(t, dict) and t.get("kind") == REPORT_TAB_KIND:
                if t.get("title") != "Reviews":
                    t["title"] = "Reviews"
                    return t
                return modestore.SkipWrite(t)
        tab = {"id": REPORT_TAB_ID, "title": "Reviews", "kind": REPORT_TAB_KIND,
               "source": "user", "payload": {}}
        tabs.append(tab)
        return tab

    return _mutate_mode(workspace, mutate, create=True, missing=None)


def remove_report_tab(workspace: Path) -> bool:
    """Drop the Reviews tab from mode.json (the tab's own ✕ close)."""
    def mutate(data: dict[str, Any]):
        tabs = data.get("tabs") if isinstance(data, dict) else None
        if not isinstance(tabs, list):
            return modestore.SkipWrite(False)
        kept = [
            t for t in tabs
            if not (isinstance(t, dict) and t.get("kind") == REPORT_TAB_KIND)
        ]
        if len(kept) == len(tabs):
            return modestore.SkipWrite(False)
        data["tabs"] = kept
        return True

    return bool(_mutate_mode(workspace, mutate, create=False, missing=False))


def add_html_deck_tab(workspace: Path) -> dict[str, Any] | None:
    """Ensure the reusable Slideshow tab exists (workspace
    ``slideshows/`` HTML presentations). Idempotent — one tab hosts
    whichever show the latest ``open_html_deck`` points at."""
    def mutate(data: dict[str, Any]):
        tabs = data.setdefault("tabs", [])
        if not isinstance(tabs, list):
            return modestore.SkipWrite(None)
        for t in tabs:
            if isinstance(t, dict) and t.get("kind") == HTML_DECK_TAB_KIND:
                return modestore.SkipWrite(t)
        tab = {
            "id": HTML_DECK_TAB_ID,
            "title": "Slideshow",
            "kind": HTML_DECK_TAB_KIND,
            "source": "user",
            "payload": {},
        }
        tabs.append(tab)
        return tab

    return _mutate_mode(workspace, mutate, create=True, missing=None)


def remove_html_deck_tab(workspace: Path) -> bool:
    """Drop the Slideshow tab from mode.json (the tab's own ✕ close).
    Returns True if a tab was removed. Reopen via `/slideshow <slug>`
    or a ``[[slideshow:…]]`` link."""
    def mutate(data: dict[str, Any]):
        tabs = data.get("tabs") if isinstance(data, dict) else None
        if not isinstance(tabs, list):
            return modestore.SkipWrite(False)
        kept = [
            t for t in tabs
            if not (isinstance(t, dict) and t.get("kind") == HTML_DECK_TAB_KIND)
        ]
        if len(kept) == len(tabs):
            return modestore.SkipWrite(False)
        data["tabs"] = kept
        return True

    return bool(_mutate_mode(workspace, mutate, create=False, missing=False))


def add_report_doc_tab(workspace: Path) -> dict[str, Any] | None:
    """Ensure the durable report-doc viewer tab exists."""
    def mutate(data: dict[str, Any]):
        tabs = data.setdefault("tabs", [])
        if not isinstance(tabs, list):
            return modestore.SkipWrite(None)
        for t in tabs:
            if isinstance(t, dict) and t.get("kind") == REPORT_DOC_TAB_KIND:
                return modestore.SkipWrite(t)
        tab = {
            "id": REPORT_DOC_TAB_ID,
            "title": "Report doc",
            "kind": REPORT_DOC_TAB_KIND,
            "source": "user",
            "payload": {},
        }
        tabs.append(tab)
        return tab

    return _mutate_mode(workspace, mutate, create=True, missing=None)


def remove_report_doc_tab(workspace: Path) -> bool:
    def mutate(data: dict[str, Any]):
        tabs = data.get("tabs") if isinstance(data, dict) else None
        if not isinstance(tabs, list):
            return modestore.SkipWrite(False)
        kept = [
            t for t in tabs
            if not (isinstance(t, dict) and t.get("kind") == REPORT_DOC_TAB_KIND)
        ]
        if len(kept) == len(tabs):
            return modestore.SkipWrite(False)
        data["tabs"] = kept
        return True

    return bool(_mutate_mode(workspace, mutate, create=False, missing=False))


def add_library_tab(workspace: Path) -> dict[str, Any] | None:
    """Ensure Library tab exists (core in DEFAULT_MODE; idempotent add)."""
    def mutate(data: dict[str, Any]):
        tabs = data.setdefault("tabs", [])
        if not isinstance(tabs, list):
            return modestore.SkipWrite(None)
        for t in tabs:
            if isinstance(t, dict) and t.get("kind") == LIBRARY_TAB_KIND:
                return modestore.SkipWrite(t)
        tab = {
            "id": LIBRARY_TAB_ID,
            "title": "Library",
            "kind": LIBRARY_TAB_KIND,
            "source": "core",
            "payload": {},
        }
        idx = next(
            (i for i, t in enumerate(tabs)
             if isinstance(t, dict) and t.get("kind") == "projects"),
            len(tabs),
        )
        tabs.insert(idx, tab)
        return tab

    return _mutate_mode(workspace, mutate, create=True, missing=None)


def add_terminal_tab(
    workspace: Path, thread_id: str, title: str | None,
) -> dict[str, Any] | None:
    """Add a user tab hosting a pty thread. Idempotent by thread —
    popping the same terminal out twice returns the existing tab.
    Returns the tab dict, or None when mode.json is unreadable."""
    def mutate(data: dict[str, Any]):
        tabs = data.setdefault("tabs", [])
        if not isinstance(tabs, list):
            return modestore.SkipWrite(None)
        for t in tabs:
            if (
                isinstance(t, dict)
                and t.get("kind") == TERMINAL_TAB_KIND
                and (t.get("payload") or {}).get("thread_id") == thread_id
            ):
                return modestore.SkipWrite(t)
        tab: dict[str, Any] = {
            "id": f"term-{thread_id[:8]}",
            "title": (title or "Terminal").strip()[:24] or "Terminal",
            "kind": TERMINAL_TAB_KIND,
            "source": "user",
            "payload": {"thread_id": thread_id},
        }
        taken = {str(t.get("id")) for t in tabs if isinstance(t, dict)}
        if tab["id"] in taken:
            tab["id"] = f"term-{thread_id[:12]}"
        tabs.append(tab)
        return tab

    return _mutate_mode(workspace, mutate, create=True, missing=None)


# ── Vault-source Editor tabs ──────────────────────────────────────
# A dedicated USER markdown tab for one vault extracted source.
# CE wiki-view / the graph modal ask Switchbay to host
# `vault/<file>.extracted.md` here instead of handing the file to
# the OS default app. Idempotent by payload.path — re-opening the
# same source focuses the existing tab.

_VAULT_SCHEME_RE = re.compile(r"^vault:", re.I)
_VAULT_TAB_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def normalize_vault_source_path(raw: str) -> str | None:
    """Workspace-relative `vault/…md` path, or None if unusable.

    Accepts `vault:foo.extracted.md`, a bare basename, or an already
    prefixed `vault/…` path. Refuses escapes, absolute paths, and
    non-markdown targets — the Editor tab only hosts text.
    """
    p = (raw or "").strip()
    if not p or "\x00" in p:
        return None
    p = _VAULT_SCHEME_RE.sub("", p)
    p = p.replace("\\", "/").removeprefix("./")
    if p.startswith("/") or p.startswith("~") or re.match(r"^[A-Za-z]:/", p):
        return None
    parts = [seg for seg in p.split("/") if seg and seg != "."]
    if not parts or any(seg == ".." for seg in parts):
        return None
    # Bare basename (the usual cite) is assumed to live in vault/.
    # Any other top-level tree (wiki/, slideshows/, …) is not a
    # vault source — do not silently rewrite it.
    if parts[0] != "vault":
        if len(parts) != 1:
            return None
        parts = ["vault", *parts]
    out = "/".join(parts)
    if not out.endswith(".md"):
        return None
    return out


def _vault_doc_tab_id(path: str, taken: set[str]) -> str:
    name = path.rsplit("/", 1)[-1]
    stem = name.removesuffix(".extracted.md").removesuffix(".md")
    slug = _VAULT_TAB_SLUG_RE.sub("-", stem).strip("-.")[:48]
    if not slug:
        slug = hashlib.sha1(path.encode(), usedforsecurity=False).hexdigest()[:8]
    base = f"vault-{slug}"
    if base not in taken:
        return base
    extra = hashlib.sha1(path.encode(), usedforsecurity=False).hexdigest()[:6]
    cand = f"{base}-{extra}"
    n = 2
    while cand in taken:
        cand = f"{base}-{extra}{n}"
        n += 1
    return cand


def add_vault_doc_tab(
    workspace: Path, path: str, title: str | None = None,
) -> dict[str, Any] | None:
    """Ensure a user markdown tab exists for this vault source.
    Idempotent by payload.path. Returns the tab dict, or None when
    mode.json is unreadable / the path is not a vault markdown file."""
    rel = normalize_vault_source_path(path)
    if not rel:
        return None
    def mutate(data: dict[str, Any]):
        tabs = data.setdefault("tabs", [])
        if not isinstance(tabs, list):
            return modestore.SkipWrite(None)
        for t in tabs:
            if not isinstance(t, dict):
                continue
            if t.get("kind") != MARKDOWN_TAB_KIND:
                continue
            if classify_source(t) != "user":
                continue
            if (t.get("payload") or {}).get("path") == rel:
                return modestore.SkipWrite(t)
        basename = rel.rsplit("/", 1)[-1]
        tab_title = (title or basename).strip() or basename
        taken = {str(t.get("id")) for t in tabs if isinstance(t, dict)}
        tab: dict[str, Any] = {
            "id": _vault_doc_tab_id(rel, taken),
            "title": tab_title,
            "kind": MARKDOWN_TAB_KIND,
            "source": "user",
            "payload": {"path": rel},
        }
        tabs.append(tab)
        return tab

    return _mutate_mode(workspace, mutate, create=True, missing=None)


def remove_vault_doc_tab(workspace: Path, tab_id: str) -> bool:
    """Drop one dedicated vault-source Editor tab. True if removed."""
    def mutate(data: dict[str, Any]):
        tabs = data.get("tabs") if isinstance(data, dict) else None
        if not isinstance(tabs, list):
            return modestore.SkipWrite(False)
        kept: list[Any] = []
        removed = False
        for t in tabs:
            match = (
                isinstance(t, dict)
                and str(t.get("id") or "") == tab_id
                and t.get("kind") == MARKDOWN_TAB_KIND
                and classify_source(t) == "user"
            )
            if match:
                removed = True
            else:
                kept.append(t)
        if not removed:
            return modestore.SkipWrite(False)
        data["tabs"] = kept
        return True

    return bool(_mutate_mode(workspace, mutate, create=False, missing=False))


def remove_terminal_tabs(
    workspace: Path,
    *,
    tab_id: str | None = None,
    thread_id: str | None = None,
) -> list[str]:
    """Remove terminal tab(s): by tab id (the pop-back-in button), by
    thread id (thread archived), or ALL when neither is given
    (/clear-rail-history — every thread is gone). Returns the removed
    tab ids ([] when nothing matched)."""
    def mutate(data: dict[str, Any]):
        tabs = data.get("tabs") if isinstance(data, dict) else None
        if not isinstance(tabs, list):
            return modestore.SkipWrite([])
        removed: list[str] = []
        kept: list[Any] = []
        for t in tabs:
            is_term = (
                isinstance(t, dict)
                and t.get("kind") == TERMINAL_TAB_KIND
                and classify_source(t) == "user"
            )
            match = is_term and (
                (tab_id is None and thread_id is None)
                or (tab_id is not None and str(t.get("id") or "") == tab_id)
                or (
                    thread_id is not None
                    and (t.get("payload") or {}).get("thread_id") == thread_id
                )
            )
            if match:
                removed.append(str(t.get("id") or ""))
            else:
                kept.append(t)
        if not removed:
            return modestore.SkipWrite([])
        data["tabs"] = kept
        return removed

    result = _mutate_mode(workspace, mutate, create=False, missing=[])
    return list(result or [])


# ── Custom tabs (typed target contract) ────────────────────────────
# Custom tabs bind to a preview server, a workspace file, or a
# report. Mutations go through modestore.update() so a corrupt
# mode.json is never overwritten. Legacy tabs without ``target``
# stay in place and load unbound.


def _custom_tab_id(title: str, taken: set[str]) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", (title or "custom").strip()).strip("-.")
    slug = (slug or "custom")[:48]
    base = f"custom-{slug}"
    if base not in taken:
        return base
    n = 2
    cand = f"{base}-{n}"
    while cand in taken:
        n += 1
        cand = f"{base}-{n}"
    return cand


def list_custom_tabs(workspace: Path) -> list[dict[str, Any]]:
    """Custom tabs from mode.json, including unbound legacy rows."""
    from . import tab_targets

    mode = modestore.load(workspace)
    out: list[dict[str, Any]] = []
    for t in mode.get("tabs") or []:
        if not isinstance(t, dict) or not tab_targets.is_custom_tab(t):
            continue
        tid = str(t.get("id") or "")
        if not tid:
            continue
        row = dict(t)
        row["target_status"] = tab_targets.resolve_target(workspace, t)
        out.append(row)
    from . import preview_manifest
    seen = {str(row.get("id") or "") for row in out}
    try:
        declared_tabs = preview_manifest.load_preview_manifest(workspace).tabs
    except Exception:  # noqa: BLE001
        declared_tabs = []
    for tab in declared_tabs:
        tid = str(tab.get("id") or "")
        if not tid or tid in seen:
            continue
        row = {
            "id": tid,
            "title": tab.get("title") or tid,
            "kind": "custom",
            "source": "user",
            "target": tab.get("target"),
        }
        row["target_status"] = tab_targets.resolve_target(workspace, row)
        out.append(row)
        seen.add(tid)
    return out


def add_custom_tab(
    workspace: Path,
    title: str,
    target: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append a custom tab. ``target`` is optional (unbound if omitted).

    Raises ``modestore.ModeFileUnreadable`` when mode.json is corrupt
    and ``tab_targets.TargetValidationError`` for a bad target.
    """
    from . import tab_targets

    parsed = tab_targets.parse_target(target) if target is not None else None
    label = (title or "Custom").strip()[:48] or "Custom"

    def mutate(data: dict[str, Any]):
        tabs = data.setdefault("tabs", [])
        if not isinstance(tabs, list):
            data["tabs"] = []
            tabs = data["tabs"]
        taken = {str(t.get("id")) for t in tabs if isinstance(t, dict)}
        tab: dict[str, Any] = {
            "id": _custom_tab_id(label, taken),
            "title": label,
            "kind": tab_targets.CUSTOM_TAB_KIND,
            "source": "user",
            "payload": {},
        }
        if parsed is not None:
            tab["target"] = parsed
        tabs.append(tab)
        return tab

    return modestore.update(workspace, mutate, create=True)


def bind_custom_tab_target(
    workspace: Path, tab_id: str, target: Any,
) -> dict[str, Any] | None:
    """Rebind a custom tab's ``target``. None when the tab is missing
    or is not a custom tab. Raises on corrupt mode.json or bad input."""
    from . import tab_targets

    parsed = tab_targets.parse_target(target)
    tid = str(tab_id or "").strip()
    if not tid:
        return None

    def mutate(data: dict[str, Any]):
        tabs = data.get("tabs") if isinstance(data, dict) else None
        if not isinstance(tabs, list):
            return modestore.SkipWrite(None)
        for t in tabs:
            if not isinstance(t, dict) or str(t.get("id") or "") != tid:
                continue
            if not tab_targets.is_custom_tab(t):
                return modestore.SkipWrite(None)
            t["target"] = parsed
            if str(t.get("kind") or "") != tab_targets.CUSTOM_TAB_KIND:
                t["kind"] = tab_targets.CUSTOM_TAB_KIND
            t["source"] = t.get("source") or "user"
            return dict(t)
        return modestore.SkipWrite(None)

    result = modestore.update(workspace, mutate, create=False)
    if result is modestore.MISSING:
        return None
    return result


def remove_custom_tab(workspace: Path, tab_id: str) -> bool:
    """Drop one custom tab. False when missing or not custom."""
    from . import tab_targets

    tid = str(tab_id or "").strip()
    if not tid:
        return False

    def mutate(data: dict[str, Any]):
        tabs = data.get("tabs") if isinstance(data, dict) else None
        if not isinstance(tabs, list):
            return modestore.SkipWrite(False)
        kept: list[Any] = []
        removed = False
        for t in tabs:
            match = (
                isinstance(t, dict)
                and str(t.get("id") or "") == tid
                and tab_targets.is_custom_tab(t)
            )
            if match:
                removed = True
            else:
                kept.append(t)
        if not removed:
            return modestore.SkipWrite(False)
        data["tabs"] = kept
        return True

    result = modestore.update(workspace, mutate, create=False)
    if result is modestore.MISSING:
        return False
    return bool(result)


# ── Listing ────────────────────────────────────────────────────────


def _describe(tab: dict[str, Any]) -> str:
    """Auto-generated one-liner for the Settings list. Best-effort:
    uses the tab kind + id; once tab-kinds carry their own
    descriptions we can pull from there."""
    kind = str(tab.get("kind") or "?")
    title = str(tab.get("title") or "(untitled)")
    tid = str(tab.get("id") or "?")
    return f"{title} · kind: {kind} · id: {tid}"


def list_user_tabs(workspace: Path) -> list[dict[str, Any]]:
    """User-source tabs from mode.json with enabled state +
    auto-generated description. Pack tabs are skipped (they're
    managed via the Packs panel)."""
    mode = modestore.load(workspace)
    tabs = mode.get("tabs") or []
    out: list[dict[str, Any]] = []
    for t in tabs:
        if not isinstance(t, dict):
            continue
        if classify_source(t) != "user":
            continue
        # Easter-egg Hopper tab is toggled only via Settings → fire thrusters?
        if t.get("kind") == THRUSTERS_TAB_KIND:
            continue
        tid = str(t.get("id") or "")
        if not tid:
            continue
        row = {
            "id": tid,
            "title": str(t.get("title") or ""),
            "kind": str(t.get("kind") or ""),
            "description": _describe(t),
            "enabled": is_enabled(workspace, tid),
        }
        if "target" in t:
            row["target"] = t.get("target")
        out.append(row)
    return out
