"""Companion store location, health state, and cross-process lock.

The store lives outside the code repo:
``statedir.state_root() / "project-kg" / <repo-key>``.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote, urlparse

from switchbay import atomicio, statedir
from switchbay.project_kg_health_git import origin_url, root_commit_sha

log = logging.getLogger("switchbay.project_kg_health")

DEFAULT_COMMIT_THRESHOLD = 20
DEFAULT_QUIET_MINUTES = 10
_HASH_LEN = 12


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
    return statedir.state_root() / "project-kg" / repo_key(workspace, repo)


def pages_dir(workspace: Path) -> Path:
    return store_dir(workspace) / "wiki"


def health_path(workspace: Path) -> Path:
    return store_dir(workspace) / "health.json"


def entries_path(workspace: Path) -> Path:
    """Append-only companion journal shared with project_kg writes."""
    return store_dir(workspace) / "entries.jsonl"


def current_state_json_path(workspace: Path) -> Path:
    return store_dir(workspace) / "current-state.json"


def current_state_md_path(workspace: Path) -> Path:
    return store_dir(workspace) / "current-state.md"


def decisions_path(workspace: Path) -> Path:
    return store_dir(workspace) / "decisions.md"


def ensure_store(workspace: Path) -> Path:
    root = store_dir(workspace)
    root.mkdir(parents=True, exist_ok=True)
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


@contextlib.contextmanager
def store_lock(workspace: Path) -> Iterator[None]:
    """Exclusive lock shared with companion KG writes.

    Health passes and ``project_kg`` journal writes take the same
    ``.project-kg.lock`` so they cannot mutate one store at once.
    Callers must not nest this lock.
    """
    from switchbay import project_kg

    store = store_dir(workspace)
    store.mkdir(parents=True, exist_ok=True)
    with project_kg.store_lock(store):
        yield
