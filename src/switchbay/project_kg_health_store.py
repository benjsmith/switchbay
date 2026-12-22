"""Companion store location, health state, and cross-process lock.

The store lives outside the code repo:
``statedir.state_root() / "project-kg" / <repo-key>``.
When ``switchbay.project_kg`` is present, its store path and lock are used.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import threading
import time
import weakref
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote, urlparse

from switchbay import atomicio, statedir
from switchbay.project_kg_health_git import origin_url, root_commit_sha

log = logging.getLogger("switchbay.project_kg_health")

DEFAULT_COMMIT_THRESHOLD = 20
DEFAULT_QUIET_MINUTES = 10
_LOCK_NAME = ".project-kg-health.lock"
_HASH_LEN = 12

_THREAD_LOCKS: weakref.WeakValueDictionary[str, threading.RLock] = (
    weakref.WeakValueDictionary()
)
_THREAD_LOCKS_GUARD = threading.Lock()
_LOCK_DEPTH: dict[str, int] = {}


@dataclass(frozen=True)
class HealthState:
    watermark: str = ""
    due: bool = False
    due_reason: str = ""
    last_tip: str = ""
    last_pass_at: str = ""
    commit_threshold: int = DEFAULT_COMMIT_THRESHOLD
    quiet_minutes: int = DEFAULT_QUIET_MINUTES
    repo: str = ""
    branch: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def replace(self, **changes: Any) -> HealthState:
        data = self.to_dict()
        data.update(changes)
        return health_state_from_dict(data)


def health_state_from_dict(raw: dict[str, Any] | None) -> HealthState:
    data = dict(raw or {})
    try:
        threshold = max(1, int(data.get("commit_threshold") or DEFAULT_COMMIT_THRESHOLD))
    except (TypeError, ValueError):
        threshold = DEFAULT_COMMIT_THRESHOLD
    try:
        quiet = data.get("quiet_minutes")
        quiet_minutes = DEFAULT_QUIET_MINUTES if quiet is None else max(0, int(quiet))
    except (TypeError, ValueError):
        quiet_minutes = DEFAULT_QUIET_MINUTES
    return HealthState(
        watermark=str(data.get("watermark") or ""),
        due=bool(data.get("due")),
        due_reason=str(data.get("due_reason") or ""),
        last_tip=str(data.get("last_tip") or ""),
        last_pass_at=str(data.get("last_pass_at") or ""),
        commit_threshold=threshold,
        quiet_minutes=quiet_minutes,
        repo=str(data.get("repo") or ""),
        branch=str(data.get("branch") or ""),
    )


def _resolve(path: Path) -> Path:
    try:
        return Path(path).expanduser().resolve()
    except OSError:
        return Path(path).expanduser()


def _slug(name: str) -> str:
    keep = [c if (c.isalnum() or c in "-_") else "-" for c in name]
    slug = "".join(keep).strip("-").lower()[:40]
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug.strip("-")


def _filesystem_key(canonical: str, *, slug_hint: str) -> str:
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:_HASH_LEN]
    slug = _slug(slug_hint) or "repo"
    return f"{slug}-{digest}"


def _normalize_origin(url: str) -> str:
    raw = str(url or "").strip()
    host = ""
    path = ""
    if "://" in raw:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").strip().lower()
        path = unquote(parsed.path or "")
    elif ":" in raw and "@" in raw.split(":", 1)[0]:
        host_part, path = raw.split(":", 1)
        host = host_part.rsplit("@", 1)[-1].strip().lower()
    path = path.strip().strip("/")
    if path.lower().endswith(".git"):
        path = path[:-4]
    if not host or not path:
        return ""
    return f"{host}/{path}".lower()


def repo_key(workspace: Path, repo: Path | None = None) -> str:
    """Stable key so worktrees of the same repo share one store."""
    try:
        from switchbay import project_kg
        return project_kg.repo_key(workspace)
    except ImportError:
        pass
    target = repo or workspace
    remote = origin_url(target) if (target / ".git").exists() or target.exists() else None
    if remote:
        canonical = _normalize_origin(remote)
        if canonical:
            return _filesystem_key(f"origin:{canonical}", slug_hint=canonical.rsplit("/", 1)[-1])
    root = root_commit_sha(target) if target.exists() else None
    if root:
        return _filesystem_key(f"root:{root}", slug_hint="repo")
    resolved = _resolve(workspace)
    return _filesystem_key(f"path:{resolved}", slug_hint=resolved.name or "workspace")


def store_dir(workspace: Path, repo: Path | None = None) -> Path:
    try:
        from switchbay import project_kg
        return project_kg.store_path(workspace)
    except ImportError:
        pass
    return statedir.state_root() / "project-kg" / repo_key(workspace, repo)


def pages_dir(workspace: Path) -> Path:
    try:
        from switchbay import project_kg
        return project_kg.wiki_root(workspace)
    except ImportError:
        pass
    return store_dir(workspace) / "wiki"


def health_path(workspace: Path) -> Path:
    return store_dir(workspace) / "health.json"


def current_state_json_path(workspace: Path) -> Path:
    return store_dir(workspace) / "current-state.json"


def current_state_md_path(workspace: Path) -> Path:
    return store_dir(workspace) / "current-state.md"


def decisions_path(workspace: Path) -> Path:
    return store_dir(workspace) / "decisions.md"


def ensure_store(workspace: Path) -> Path:
    root = store_dir(workspace)
    pages_dir(workspace).mkdir(parents=True, exist_ok=True)
    return root


def load_health_state(workspace: Path) -> HealthState:
    path = health_path(workspace)
    if not path.is_file():
        return HealthState()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return HealthState()
    if not isinstance(raw, dict):
        return HealthState()
    return health_state_from_dict(raw)


def save_health_state(workspace: Path, state: HealthState) -> None:
    ensure_store(workspace)
    atomicio.write_json_atomic(health_path(workspace), state.to_dict())


def configure_workspace(
    workspace: Path,
    *,
    repo: str | Path | None = None,
    branch: str | None = None,
    commit_threshold: int | None = None,
    quiet_minutes: int | None = None,
) -> HealthState:
    state = load_health_state(workspace)
    changes: dict[str, Any] = {}
    if repo is not None:
        changes["repo"] = str(repo)
    if branch is not None:
        changes["branch"] = str(branch)
    if commit_threshold is not None:
        changes["commit_threshold"] = max(1, int(commit_threshold))
    if quiet_minutes is not None:
        changes["quiet_minutes"] = max(0, int(quiet_minutes))
    state = state.replace(**changes) if changes else state
    save_health_state(workspace, state)
    return state


def resolve_repo(workspace: Path, state: HealthState | None = None) -> Path | None:
    state = state or load_health_state(workspace)
    configured = state.repo.strip()
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            path = (_resolve(workspace) / path)
        return path if path.exists() else None
    root = Path(workspace)
    if (root / ".git").exists():
        return root
    return None


def _thread_lock(store: Path) -> threading.RLock:
    key = str(_resolve(store))
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _THREAD_LOCKS[key] = lock
        return lock


def _lock_handle(handle) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0, os.SEEK_END)
        if handle.tell() < 1:
            handle.write(b"\0")
            handle.flush()
        deadline = time.monotonic() + 30.0
        while True:
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                    return
                time.sleep(0.05)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)


def _unlock_handle(handle) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def store_lock(workspace: Path) -> Iterator[None]:
    """Exclusive cross-process lock for one companion store."""
    try:
        from switchbay import project_kg
        with project_kg.store_lock(store_dir(workspace)):
            yield
        return
    except ImportError:
        pass
    store = store_dir(workspace)
    store.mkdir(parents=True, exist_ok=True)
    key = str(_resolve(store))
    lock_path = store / _LOCK_NAME
    thread_lock = _thread_lock(store)
    with thread_lock:
        depth = _LOCK_DEPTH.get(key, 0)
        handle = None
        locked = False
        try:
            if depth == 0:
                handle = lock_path.open("a+b")
                _lock_handle(handle)
                locked = True
            _LOCK_DEPTH[key] = depth + 1
            yield
        finally:
            _LOCK_DEPTH[key] = max(0, _LOCK_DEPTH.get(key, 1) - 1)
            if locked and handle is not None:
                try:
                    _unlock_handle(handle)
                except OSError:
                    pass
                handle.close()
