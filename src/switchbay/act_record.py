"""Limits, the hash-chained step log, and recordings.

Screenshots of reversible changes and commits are kept for 30 days.
The history purge removes a conversation's records and screenshots.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any

_PASSWORD_NAME = re.compile(r"password|passwd|passcode", re.IGNORECASE)

STEPS_PER_SECOND = 10
COMMIT_CARDS_PER_HOUR = 20
COMMITS_PER_SITE_PER_DAY = 5
SHOT_RETENTION_S = 30 * 24 * 3600
_steps: dict[str, list[float]] = {}
_steps_lock = threading.Lock()

def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _user_hosts(workspace: Path) -> set[str]:
    """Hosts the user listed. A model-supplied list is not read."""
    data = _read_json(workspace / ".workbench" / "act" / "allowed-domains.json")
    raw = data.get("hosts")
    if not isinstance(raw, list):
        return set()
    return {str(item).strip().lower() for item in raw if str(item).strip()}


def _site_policy(workspace: Path) -> dict[str, Any]:
    return _read_json(workspace / ".workbench" / "act" / "site-policy.json")


# ── Limits, audit, recordings ───────────────────────────────────────


def _limits_path(workspace: Path) -> Path:
    return workspace / ".workbench" / "act" / "limits.json"


_limits_guard = threading.RLock()


def _read_limits(workspace: Path) -> dict[str, Any]:
    data = _read_json(_limits_path(workspace))
    cards = data.get("cards") if isinstance(data.get("cards"), list) else []
    commits = data.get("commits") if isinstance(data.get("commits"), list) else []
    return {"cards": cards, "commits": commits}


def _write_limits(workspace: Path, data: dict[str, Any]) -> None:
    path = _limits_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    from . import atomicio
    atomicio.write_json_atomic(path, data)


@contextlib.contextmanager
def _limits_lock(workspace: Path):
    """One lock for this process and for other processes sharing the file."""
    path = workspace / ".workbench" / "act" / "limits.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+")
    with _limits_guard:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            handle.close()


def _load_limits(workspace: Path) -> dict[str, Any]:
    with _limits_lock(workspace):
        return _read_limits(workspace)


def _save_limits(workspace: Path, data: dict[str, Any]) -> None:
    with _limits_lock(workspace):
        _write_limits(workspace, data)


def _prune_limits(data: dict[str, Any], now: float) -> dict[str, Any]:
    hour = now - 3600
    day = now - 86400
    data["cards"] = [row for row in data["cards"] if float(row.get("t") or 0) >= hour]
    data["commits"] = [row for row in data["commits"] if float(row.get("t") or 0) >= day]
    return data


def too_fast(seat: str) -> bool:
    now = time.monotonic()
    with _steps_lock:
        window = [t for t in _steps.get(seat, []) if now - t < 1.0]
        _steps[seat] = window
        return len(window) >= STEPS_PER_SECOND


def mark_step(seat: str) -> None:
    now = time.monotonic()
    with _steps_lock:
        window = [t for t in _steps.get(seat, []) if now - t < 1.0]
        window.append(now)
        _steps[seat] = window


def cards_this_hour(workspace: Path, now: float | None = None) -> int:
    data = _prune_limits(_load_limits(workspace), now if now is not None else time.time())
    return len(data["cards"])


def note_card(workspace: Path, now: float | None = None) -> None:
    moment = now if now is not None else time.time()
    with _limits_lock(workspace):
        data = _prune_limits(_read_limits(workspace), moment)
        data["cards"].append({"t": moment})
        _write_limits(workspace, data)


def commits_today(workspace: Path, host: str, now: float | None = None) -> int:
    moment = now if now is not None else time.time()
    data = _prune_limits(_load_limits(workspace), moment)
    return sum(1 for row in data["commits"] if row.get("host") == host)


def note_commit(workspace: Path, host: str, now: float | None = None) -> None:
    moment = now if now is not None else time.time()
    with _limits_lock(workspace):
        data = _prune_limits(_read_limits(workspace), moment)
        data["commits"].append({"t": moment, "host": host})
        _write_limits(workspace, data)


def _last_hash(path: Path) -> str:
    try:
        size = path.stat().st_size
    except OSError:
        return ""
    try:
        with path.open("rb") as handle:
            handle.seek(max(0, size - 8192))
            raw = handle.read().decode("utf-8", "replace")
    except OSError:
        return ""
    lines = raw.splitlines()
    if size > 8192 and lines:
        lines = lines[1:]
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            return str(json.loads(line).get("hash") or "")
        except json.JSONDecodeError:
            return ""
    return ""


def audit(workspace: Path, row: dict[str, Any]) -> None:
    """Hash-chained metadata. No page text and no secret values."""
    path = workspace / ".workbench" / "act" / "audit.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    prev = _last_hash(path)
    body = {"prev": prev, **row}
    canon = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(canon.encode("utf-8")).hexdigest()
    body["hash"] = digest
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(body, sort_keys=True) + "\n")


def _public_key(key: dict[str, Any]) -> dict[str, Any]:
    out = {
        k: key.get(k)
        for k in ("verb", "origin", "path", "role", "name", "form", "sibling")
    }
    values = key.get("values") or {}
    if values:
        blob = json.dumps(values, sort_keys=True, default=str).encode("utf-8")
        out["values_hash"] = hashlib.sha256(blob).hexdigest()[:16]
    return out


def mask_tree(tree: list[dict[str, Any]]) -> list[dict[str, Any]]:
    masked: list[dict[str, Any]] = []
    for node in tree:
        item = {k: v for k, v in node.items() if k != "value" or not node.get("password")}
        if node.get("password") or _PASSWORD_NAME.search(str(node.get("name") or "")):
            item["password"] = True
            item["value"] = ""
        masked.append(item)
    return masked


def tree_diff(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def ident(node: dict[str, Any]) -> tuple[Any, ...]:
        return (node.get("role"), node.get("name"), node.get("sibling"))

    old = {ident(node): node for node in before}
    new = {ident(node): node for node in after}
    out: list[dict[str, Any]] = []
    for key, node in new.items():
        if key not in old:
            out.append({"change": "added", "role": node.get("role"), "name": node.get("name")})
        elif not node.get("password") and (node.get("value") or "") != (old[key].get("value") or ""):
            out.append({"change": "value", "role": node.get("role"), "name": node.get("name")})
    for key, node in old.items():
        if key not in new:
            out.append({"change": "removed", "role": node.get("role"), "name": node.get("name")})
    return out[:40]


def _thread_dir(workspace: Path, kind: str, thread_id: str) -> Path:
    return workspace / ".workbench" / "act" / kind / (thread_id or "none")


def write_recording(
    workspace: Path,
    thread_id: str,
    n: int,
    row: dict[str, Any],
) -> None:
    path = _thread_dir(workspace, "recordings", thread_id) / f"{n}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row, sort_keys=True), encoding="utf-8")


def shot_path(workspace: Path, thread_id: str, n: int) -> Path:
    path = _thread_dir(workspace, "shots", thread_id) / f"{n}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def expire_shots(workspace: Path, now: float | None = None) -> int:
    moment = now if now is not None else time.time()
    root = workspace / ".workbench" / "act" / "shots"
    if not root.is_dir():
        return 0
    removed = 0
    for path in root.rglob("*.png"):
        try:
            if moment - path.stat().st_mtime > SHOT_RETENTION_S:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def purge_recordings(workspace: Path, thread_ids: list[str]) -> None:
    """Drop snapshot diffs and screenshots for purged threads, and
    drop screenshots older than 30 days."""
    for thread_id in thread_ids:
        for kind in ("recordings", "shots"):
            shutil.rmtree(_thread_dir(workspace, kind, thread_id), ignore_errors=True)
    expire_shots(workspace)


# ── Gate ────────────────────────────────────────────────────────────


