"""Web, Browser use, and Computer use for one thread.

The three switches are not workspace-wide. Each thread keeps the values
it had when you left it. A new thread copies the last thread on which
they were set, unless Settings says new threads start with all three off.

Threads that have no record yet still read the workspace files
(``web-policy.json`` and ``act-policy.json``). That is how a workspace
that set the switches before they were per-thread keeps them.
"""

from __future__ import annotations

import json
import logging
import threading
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any

from . import atomicio

log = logging.getLogger("switchbay.thread_modes")

FILE_NAME = "thread-modes.json"
_KEYS = ("web", "browser", "computer")

_current: ContextVar[str | None] = ContextVar("switchbay_thread_modes", default=None)
_turn: ContextVar[str | None] = ContextVar("switchbay_thread_turn", default=None)
_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()


def bind(thread_id: str | None) -> Token[str | None]:
    """Remember which thread the current task is working for."""
    return _current.set(thread_id or None)


def unbind(token: Token[str | None]) -> None:
    _current.reset(token)


def current() -> str | None:
    bound = _current.get() or None
    if bound:
        return bound
    import os
    env = str(os.environ.get("CSWY_THREAD_ID") or "").strip()
    return env or None


def bind_turn(turn_id: str | None) -> Token[str | None]:
    """The daemon run id for the turn this task is in."""
    return _turn.set(turn_id or None)


def unbind_turn(token: Token[str | None]) -> None:
    _turn.reset(token)


def current_turn() -> str | None:
    """Daemon run id for this turn.

    The chat task sets it. A tool process spawned for that turn reads
    ``CSWY_RUN_ID``, the same id the daemon exported.
    """
    bound = _turn.get() or None
    if bound:
        return bound
    import os
    # CSWY_TURN_ID is the parent run when a node CLI has its own
    # CSWY_RUN_ID for the tool-call record. Chat sets them the same.
    for key in ("CSWY_TURN_ID", "CSWY_RUN_ID"):
        env = str(os.environ.get(key) or "").strip()
        if env:
            return env
    return None


def _lock_for(workspace: Path) -> threading.RLock:
    key = str(Path(workspace).resolve())
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _locks[key] = lock
        return lock


def _path(workspace: Path) -> Path:
    """Per-thread Web/Browser/Computer switches.

    Existing in-repo files stay in place. A plain workspace writes the
    machine-local state dir so opening a coding folder does not dirty
    git status.
    """
    legacy = Path(workspace) / ".workbench" / "state" / FILE_NAME
    if legacy.is_file():
        return legacy
    from . import modestore, statedir
    if not modestore.wiki_enabled(workspace):
        return statedir.workspace_state_dir(workspace) / "state" / FILE_NAME
    return legacy


def _triple(raw: Any) -> dict[str, bool] | None:
    if not isinstance(raw, dict):
        return None
    return {key: bool(raw.get(key)) for key in _KEYS}


def _load(workspace: Path) -> dict[str, Any]:
    p = _path(workspace)
    if not p.is_file():
        return {"new_threads_start_off": False, "last": None, "threads": {}}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"new_threads_start_off": False, "last": None, "threads": {}}
    if not isinstance(raw, dict):
        return {"new_threads_start_off": False, "last": None, "threads": {}}
    threads_raw = raw.get("threads")
    threads: dict[str, dict[str, bool]] = {}
    if isinstance(threads_raw, dict):
        for tid, rec in threads_raw.items():
            triple = _triple(rec)
            if isinstance(tid, str) and tid and triple is not None:
                threads[tid] = triple
    return {
        "new_threads_start_off": bool(raw.get("new_threads_start_off")),
        "last": _triple(raw.get("last")),
        "threads": threads,
    }


def _save(workspace: Path, store: dict[str, Any]) -> None:
    p = _path(workspace)
    p.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_json_atomic(p, {
        "new_threads_start_off": bool(store.get("new_threads_start_off")),
        "last": store.get("last"),
        "threads": store.get("threads") or {},
    })


def start_off(workspace: Path) -> bool:
    """True when new threads start with all three switches off.

    A missing file reads false and writes nothing.
    """
    return bool(_load(workspace).get("new_threads_start_off"))


def set_start_off(workspace: Path, enabled: bool) -> bool:
    with _lock_for(workspace):
        store = _load(workspace)
        store["new_threads_start_off"] = bool(enabled)
        _save(workspace, store)
    return bool(enabled)


def get(workspace: Path, thread_id: str | None) -> dict[str, bool] | None:
    """The thread's own three switches, or None when it has no record."""
    if not thread_id:
        return None
    rec = _load(workspace).get("threads", {}).get(thread_id)
    if rec is None:
        return None
    return dict(rec)


def put(
    workspace: Path,
    thread_id: str,
    triple: dict[str, bool],
    *,
    update_last: bool,
) -> dict[str, bool]:
    """Store this thread's three switches. Setting them updates ``last``."""
    stored = {key: bool(triple.get(key)) for key in _KEYS}
    shared = False
    try:
        from switchbay.sync.localstore import LocalStore, store_exists
        if store_exists(workspace):
            shared = LocalStore(workspace).thread_by_local(thread_id) is not None
    except Exception:  # noqa: BLE001
        log.exception("shared-thread switch lock failed")
        shared = True
    if shared:
        stored = {key: False for key in _KEYS}
        update_last = False
    with _lock_for(workspace):
        store = _load(workspace)
        threads = dict(store.get("threads") or {})
        threads[thread_id] = stored
        store["threads"] = threads
        if update_last:
            store["last"] = dict(stored)
        _save(workspace, store)
    return stored


def workspace_baseline(workspace: Path) -> dict[str, bool]:
    """The three switches stored on the workspace files.

    A thread with no record of its own still uses these.
    """
    from . import act_policy, web_policy

    act = act_policy.load(workspace)
    return {
        "web": bool(web_policy.is_enabled(workspace)),
        "browser": bool(act.get("browser")),
        "computer": bool(act.get("computer")),
    }


def effective_triple(workspace: Path, thread_id: str | None) -> dict[str, bool]:
    """This thread's three switches, or the workspace files when it has none."""
    owned = get(workspace, thread_id)
    if owned is not None:
        return owned
    return workspace_baseline(workspace)


def _starting_triple(workspace: Path) -> dict[str, bool]:
    store = _load(workspace)
    if store.get("new_threads_start_off"):
        return {key: False for key in _KEYS}
    last = store.get("last")
    if isinstance(last, dict):
        return {key: bool(last.get(key)) for key in _KEYS}
    return workspace_baseline(workspace)


def stamp_new_thread(workspace: Path, thread_id: str) -> dict[str, bool]:
    """Give a new thread its starting switches.

    Off, when that Settings option is on. Otherwise the last thread on
    which the switches were set, or the workspace files when none has
    been set yet. If reading those fails, the thread is stored off so
    it cannot inherit a workspace Web switch that New threads turned off.
    """
    try:
        triple = _starting_triple(workspace)
    except Exception:
        log.exception("thread switches fell back to off")
        triple = {key: False for key in _KEYS}
    return put(workspace, thread_id, triple, update_last=False)


def forget_threads(workspace: Path, thread_ids: list[str]) -> None:
    """Drop switches for threads that have been purged. ``last`` stays."""
    if not thread_ids:
        return
    with _lock_for(workspace):
        store = _load(workspace)
        threads = dict(store.get("threads") or {})
        changed = False
        for tid in thread_ids:
            if tid in threads:
                threads.pop(tid, None)
                changed = True
        if not changed:
            return
        store["threads"] = threads
        _save(workspace, store)
