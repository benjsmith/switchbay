"""Append-only companion journal for wiki-health page changes.

The companion store already keeps ``entries.jsonl``. Health-pass updates
append ``wiki_page_change`` lines there. Writes are LF bytes, recover a
torn tail, and fsync before returning.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from switchbay.project_kg_health_store import ensure_store, entries_path

CHANGE_KIND = "wiki_page_change"


def _page_key(page: str) -> str:
    raw = str(page or "").strip().replace("\\", "/")
    if raw.startswith("wiki/"):
        raw = raw[5:]
    return raw


def _ensure_trailing_newline(path: Path) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        return
    with path.open("rb") as handle:
        handle.seek(-1, os.SEEK_END)
        last = handle.read(1)
    if last != b"\n":
        flags = os.O_WRONLY | os.O_APPEND
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        fd = os.open(str(path), flags)
        try:
            os.write(fd, b"\n")
            os.fsync(fd)
        finally:
            os.close(fd)


def append_change_unlocked(workspace: Path, record: dict[str, Any]) -> dict[str, Any]:
    """Append one journal line. Caller must already hold the store lock."""
    ensure_store(workspace)
    path = entries_path(workspace)
    payload = dict(record)
    payload.setdefault("kind", CHANGE_KIND)
    line = json.dumps(payload, sort_keys=True, ensure_ascii=False) + "\n"
    data = line.encode("utf-8")
    _ensure_trailing_newline(path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(str(path), flags, 0o644)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    return payload


def read_change_log(workspace: Path, page: str | None = None) -> list[dict[str, Any]]:
    path = entries_path(workspace)
    if not path.is_file():
        return []
    wanted = _page_key(page) if page else None
    out: list[dict[str, Any]] = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict):
            continue
        if item.get("kind") != CHANGE_KIND:
            continue
        if wanted and _page_key(str(item.get("page") or "")) != wanted:
            continue
        out.append(item)
    return out


def change_already_logged(
    workspace: Path,
    *,
    page: str,
    old_text: str,
    new_text: str,
    commit_from: str = "",
    commit_to: str = "",
    reason: str = "",
) -> bool:
    for item in read_change_log(workspace, page):
        if str(item.get("old_text") or "") != old_text:
            continue
        if str(item.get("new_text") or "") != new_text:
            continue
        if commit_from and str(item.get("commit_from") or "") != commit_from:
            continue
        if commit_to and str(item.get("commit_to") or "") != commit_to:
            continue
        if reason and str(item.get("reason") or "") != reason:
            continue
        return True
    return False


def build_change_record(
    *,
    page: str,
    old_text: str,
    new_text: str,
    date: str,
    commit_from: str = "",
    commit_to: str = "",
    pr: int | None = None,
    branch: str = "",
    worktree: str = "",
    timestamp: str = "",
    reason: str = "health_pass",
) -> dict[str, Any]:
    stamp = timestamp or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    commit_range = ""
    if commit_from and commit_to:
        commit_range = f"{commit_from}..{commit_to}"
    elif commit_to:
        commit_range = commit_to
    elif commit_from:
        commit_range = commit_from
    record: dict[str, Any] = {
        "kind": CHANGE_KIND,
        "page": page,
        "old_text": old_text,
        "new_text": new_text,
        "date": date,
        "commit": commit_to or commit_from,
        "commit_from": commit_from,
        "commit_to": commit_to,
        "commit_range": commit_range,
        "branch": branch,
        "worktree": worktree,
        "timestamp": stamp,
        "reason": reason,
        "provenance": {
            "worktree_path": worktree,
            "branch": branch,
            "timestamp": stamp,
        },
    }
    if pr is not None:
        record["pr"] = int(pr)
    return record
