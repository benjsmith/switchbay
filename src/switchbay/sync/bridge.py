"""Hook from the rail log into the sync queue.

``conversations.append_event`` calls :func:`note_local_message` after
its own transaction commits. Tool rows are ignored. Rows written with
``source="sync"`` are remote echoes and are not queued again.
"""

from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger("switchbay.sync.bridge")


def note_local_message(
    workspace: Path,
    thread_id: str,
    kind: str,
    summary: str,
    actor: str | None = None,
    payload: Any = None,
) -> None:
    if kind not in ("user", "assistant"):
        return
    try:
        from switchbay.sync.client import note_local_message as _enqueue
        _enqueue(workspace, thread_id, kind, summary, actor, payload=payload)
    except Exception:  # noqa: BLE001
        log.exception("thread sync enqueue failed")


def posting_blocked(workspace: Path | None, thread_id: str | None) -> str | None:
    if workspace is None or not thread_id:
        return None
    try:
        from switchbay.sync.client import ThreadSync
        return ThreadSync(workspace).posting_blocked(thread_id)
    except Exception:  # noqa: BLE001
        log.exception("thread sync role check failed")
        return None
