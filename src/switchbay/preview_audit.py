"""Append-only Live Preview command audit log.

Records live at ``statedir.state_root() / "preview" / "audit.jsonl"``.
Each line is one JSON object written with ``O_APPEND``. Environment
values are never written; callers may record environment key names.
An optional sink receives each row after it is appended so an
organization log collector can forward the same record.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import statedir
from .federation import secure

log = logging.getLogger("switchbay.preview_audit")

AUDIT_EVENTS = frozenset({
    "declared",
    "approved",
    "denied",
    "started",
    "restarted",
    "stopped",
})


class PreviewAuditError(OSError):
    """Raised when an enterprise preview audit write fails."""

_lock = threading.Lock()
_sinks: list[Callable[[dict[str, Any]], None]] = []


def audit_path() -> Path:
    """Machine-local append-only preview audit log."""
    return statedir.state_root() / "preview" / "audit.jsonl"


def add_sink(sink: Callable[[dict[str, Any]], None]) -> None:
    """Register a collector called with each appended row."""
    with _lock:
        _sinks.append(sink)


def clear_sinks() -> None:
    """Drop registered collectors. Tests only."""
    with _lock:
        _sinks.clear()


def record_server_event(
    workspace: Path,
    entry: dict[str, Any],
    event: str,
    *,
    actor: str | None = None,
    thread_id: str | None = None,
    policy_decision: str | None = None,
    reason: str | None = None,
) -> dict[str, Any] | None:
    """Append one preview command lifecycle event.

    Call this before the matching side effect. Under the enterprise
    profile a failed write raises ``PreviewAuditError`` so the caller
    can refuse the effect. Under the open profile the failure is logged
    and the caller continues.
    """
    if event not in AUDIT_EVENTS:
        raise ValueError(f"unknown preview audit event: {event!r}")
    facts = _safe_facts(workspace, entry)
    row = {
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "event": event,
        "workspace": str(Path(workspace).expanduser().resolve()),
        "server_id": str(entry.get("id") or "").strip(),
        "argv": facts["argv"],
        "cwd": facts["cwd"],
        "script_hashes": facts["script_hashes"],
        "fingerprint": facts["fingerprint"],
        "resolved": facts["resolved"],
        "env_keys": facts["env_keys"],
        "actor": (actor or "local").strip() or "local",
        "thread_id": thread_id if thread_id is not None else facts["thread_id"],
        "policy_decision": policy_decision,
        "reason": reason if reason is not None else policy_decision,
    }
    try:
        _append(row)
    except OSError as exc:
        from . import admin_policy
        if admin_policy.profile() == "enterprise":
            raise PreviewAuditError(f"preview audit write failed: {exc}") from exc
        log.warning("preview audit write failed: %s", exc)
        return None
    _notify(row)
    return row


def read_events() -> list[dict[str, Any]]:
    """Return every well-formed audit row, oldest first."""
    path = audit_path()
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            row = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _safe_facts(workspace: Path, entry: dict[str, Any]) -> dict[str, Any]:
    argv = _argv(entry)
    cwd = str(entry.get("cwd") or ".")
    hashes: dict[str, str] = {}
    env_keys = _env_keys(entry)
    fingerprint = ""
    resolved_ok = False
    try:
        from . import preview_approval
        resolved = preview_approval.resolve_command(workspace, entry)
        argv = list(resolved.argv)
        cwd = resolved.cwd
        hashes = dict(resolved.script_hashes)
        env_keys = sorted(resolved.env)
        fingerprint = resolved.fingerprint
        resolved_ok = True
    except Exception:  # noqa: BLE001 — audit must not depend on a resolvable command
        log.info("preview audit could not resolve command for %s", entry.get("id"))
    return {
        "argv": argv,
        "cwd": cwd,
        "script_hashes": hashes,
        "fingerprint": fingerprint,
        "resolved": resolved_ok,
        "env_keys": env_keys,
        "thread_id": _thread_id(entry),
    }


def _argv(entry: dict[str, Any]) -> list[str]:
    raw = entry.get("command")
    if not isinstance(raw, list):
        return []
    return [part for part in raw if isinstance(part, str)]


def _env_keys(entry: dict[str, Any]) -> list[str]:
    raw = entry.get("env")
    if not isinstance(raw, dict):
        return []
    return sorted(str(key) for key in raw)


def _thread_id(entry: dict[str, Any]) -> str | None:
    declared = entry.get("declared_by")
    if not isinstance(declared, dict):
        return None
    thread_id = declared.get("thread_id")
    if isinstance(thread_id, str) and thread_id.strip():
        return thread_id.strip()
    return None


def _append(row: dict[str, Any]) -> None:
    path = audit_path()
    secure.owner_dir(path.parent)
    line = (json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY
    with _lock:
        fd = os.open(path, flags, 0o600)
        try:
            view = memoryview(line)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            path.chmod(0o600)
        except OSError:
            pass


def _notify(row: dict[str, Any]) -> None:
    with _lock:
        sinks = list(_sinks)
    for sink in sinks:
        try:
            sink(dict(row))
        except Exception:  # noqa: BLE001 — a collector must not fail the command
            log.exception("preview audit sink failed")
