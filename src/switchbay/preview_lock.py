"""Per-workspace reentrant locks for Live Preview state files."""

from __future__ import annotations

import threading
from pathlib import Path

_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[str, threading.RLock] = {}


def lock_for(workspace: Path) -> threading.RLock:
    """Return the process-wide lock for ``workspace`` preview state."""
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
