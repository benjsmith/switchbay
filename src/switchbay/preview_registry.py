"""Crash-safe preview server registry at ``state_root()/preview/servers.json``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import atomicio, statedir


def servers_registry_path() -> Path:
    """Crash-safe record of live preview servers."""
    return statedir.state_root() / "preview" / "servers.json"


def load_registry() -> list[dict[str, Any]]:
    path = servers_registry_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rows = raw.get("servers") if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        return []
    return [item for item in rows if isinstance(item, dict)]


def write_registry(rows: list[dict[str, Any]]) -> None:
    path = servers_registry_path()
    if not rows:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomicio.write_json_atomic(path, {"servers": []})
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_json_atomic(path, {"servers": rows})


def _record_key(workspace_key: str, server_id: str) -> tuple[str, str]:
    return (workspace_key, server_id)


def upsert_record(record: dict[str, Any]) -> None:
    rows = load_registry()
    key = _record_key(str(record.get("workspace_key") or ""), str(record.get("id") or ""))
    kept = [
        row
        for row in rows
        if _record_key(str(row.get("workspace_key") or ""), str(row.get("id") or ""))
        != key
    ]
    kept.append(record)
    write_registry(kept)


def parse_record(row: dict[str, Any]) -> tuple[int, int, str] | None:
    try:
        pid = int(row.get("pid") or 0)
        pgid = int(row.get("pgid") or pid)
    except (TypeError, ValueError):
        return None
    return pid, pgid, str(row.get("start_time") or "")


def remove_record(workspace_key: str, server_id: str) -> None:
    rows = load_registry()
    key = _record_key(workspace_key, server_id)
    kept = [
        row
        for row in rows
        if _record_key(str(row.get("workspace_key") or ""), str(row.get("id") or ""))
        != key
    ]
    if len(kept) != len(rows):
        write_registry(kept)
