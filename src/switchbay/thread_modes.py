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
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any

from . import atomicio

FILE_NAME = "thread-modes.json"
_KEYS = ("web", "browser", "computer")

_current: ContextVar[str | None] = ContextVar("switchbay_thread_modes", default=None)


def bind(thread_id: str | None) -> Token[str | None]:
    """Remember which thread the current task is working for."""
    return _current.set(thread_id or None)


def unbind(token: Token[str | None]) -> None:
    _current.reset(token)


def current() -> str | None:
    return _current.get() or None


def _path(workspace: Path) -> Path:
    return workspace / ".workbench" / "state" / FILE_NAME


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
    store = _load(workspace)
    threads = dict(store.get("threads") or {})
    threads[thread_id] = stored
    store["threads"] = threads
    if update_last:
        store["last"] = dict(stored)
    _save(workspace, store)
    return stored


def stamp_new_thread(workspace: Path, thread_id: str) -> dict[str, bool]:
    """Give a new thread its starting switches.

    Off, when that Settings option is on. Otherwise the last thread on
    which the switches were set, or the workspace files when none has
    been set yet.
    """
    from . import act_policy, web_policy

    store = _load(workspace)
    if store.get("new_threads_start_off"):
        triple = {key: False for key in _KEYS}
    elif isinstance(store.get("last"), dict):
        triple = {key: bool(store["last"].get(key)) for key in _KEYS}
    else:
        act = act_policy.load(workspace)
        triple = {
            "web": bool(web_policy.is_enabled(workspace)),
            "browser": bool(act.get("browser")),
            "computer": bool(act.get("computer")),
        }
    return put(workspace, thread_id, triple, update_last=False)
