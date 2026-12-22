"""Companion project-intelligence knowledge graph shared across git worktrees.

A coding workspace can enable Wiki without writing wiki files into the
code repository. The companion store lives outside git, keyed by a
canonical repository identity so parallel ``git worktree`` checkouts and
branch checkouts of the same repo share one graph.

Preview origins stay keyed by workspace path (see ``preview_labels``),
so two worktrees of the same repo can still serve previews side by side.

The companion graph holds institutional context — why decisions were
made, rejected alternatives, commercial and organisational background,
stakeholder relationships, and project history. It does not replicate
commit metrics, sprint boards, epics, or issue trackers.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import threading
import time
import weakref
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any, Iterator
from urllib.parse import unquote, urlparse

from . import atomicio
from . import gitinfo
from . import modestore
from . import statedir

STORE_STATE = "state"
STORE_REPO = "repo"
STORE_MODES = frozenset({STORE_STATE, STORE_REPO})

_LOCK_NAME = ".project-kg.lock"
_ENTRIES_NAME = "entries.jsonl"
_HASH_LEN = 12
_GIT_TIMEOUT_S = 10.0

_SCHEME_RE = re.compile(r"^(https?|ssh|git)://", re.IGNORECASE)
_FILE_SCHEME_RE = re.compile(r"^file:", re.IGNORECASE)
_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
_SCP_RE = re.compile(
    r"^(?:(?P<user>[^@/]+)@)?(?P<host>[^:/]+):(?P<path>.+)$",
)

_THREAD_LOCKS: weakref.WeakValueDictionary[str, threading.RLock] = (
    weakref.WeakValueDictionary()
)
_THREAD_LOCKS_GUARD = threading.Lock()


class ProjectKgError(ValueError):
    """Raised when companion-store configuration or identity is invalid."""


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


def _strip_git_suffix(path: str) -> str:
    cleaned = path.strip().strip("/")
    if cleaned.lower().endswith(".git"):
        cleaned = cleaned[:-4]
    return cleaned.strip("/")


def normalize_origin_url(url: str) -> str:
    """Canonical ``host/owner/repo`` form for an origin remote URL.

    Strips scheme, credentials, trailing ``.git`` and ``/``, and
    lowercases. SCP-style ``git@host:owner/repo`` and URL-style
    ``https://host/owner/repo.git`` collapse to the same string.
    """
    raw = str(url or "").strip()
    if not raw:
        raise ProjectKgError("origin URL is empty")
    if "\x00" in raw:
        raise ProjectKgError("origin URL is invalid")
    if (
        _FILE_SCHEME_RE.match(raw)
        or _DRIVE_PATH_RE.match(raw)
        or raw.startswith(("/", "./", "../", "~"))
        or raw.startswith("\\\\")
    ):
        raise ProjectKgError(f"origin URL is not a recognised git remote: {url!r}")

    host = ""
    path = ""
    if _SCHEME_RE.match(raw):
        parsed = urlparse(raw)
        host = (parsed.hostname or "").strip().lower()
        path = unquote(parsed.path or "")
        if not host:
            raise ProjectKgError(f"origin URL has no host: {url!r}")
    else:
        scp = _SCP_RE.match(raw)
        if scp is None:
            raise ProjectKgError(f"origin URL is not a recognised git remote: {url!r}")
        host = scp.group("host").strip().lower()
        path = scp.group("path")
        # Drop a numeric port accidentally written in SCP form only when
        # the remainder still looks like a path after the port.
        if path[:1].isdigit() and "/" in path:
            maybe_port, rest = path.split("/", 1)
            if maybe_port.isdigit():
                path = rest

    path = _strip_git_suffix(path.replace("\\", "/"))
    if not host or not path:
        raise ProjectKgError(f"origin URL is incomplete: {url!r}")
    return f"{host}/{path}".lower()


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def _git(workspace: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(workspace), *args],
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT_S,
        env=_git_env(),
        check=False,
    )


def origin_url(workspace: Path) -> str | None:
    """Return the configured ``origin`` remote URL, or None."""
    if gitinfo.git_dir(workspace) is None:
        return None
    try:
        proc = _git(workspace, "config", "--get", "remote.origin.url")
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    value = (proc.stdout or "").strip()
    return value or None


def root_commit_sha(workspace: Path) -> str | None:
    """Deterministic first root commit of HEAD, or None."""
    if gitinfo.git_dir(workspace) is None:
        return None
    try:
        proc = _git(workspace, "rev-list", "--max-parents=0", "HEAD")
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    roots = sorted(
        line.strip().lower()
        for line in (proc.stdout or "").splitlines()
        if line.strip()
    )
    return roots[0] if roots else None


def repo_key(workspace: Path) -> str:
    """Stable filesystem key for this workspace's companion graph.

    Worktrees and branch checkouts of the same repository share one
    key. Identity prefers the normalised ``origin`` URL, then the root
    commit SHA, then the canonical workspace path.
    """
    resolved = _resolve(workspace)
    remote = origin_url(resolved)
    if remote:
        try:
            canonical = normalize_origin_url(remote)
        except ProjectKgError:
            canonical = ""
        if canonical:
            hint = canonical.rsplit("/", 1)[-1]
            return _filesystem_key(f"origin:{canonical}", slug_hint=hint)
    root = root_commit_sha(resolved)
    if root:
        return _filesystem_key(f"root:{root}", slug_hint="repo")
    canonical_path = str(resolved)
    return _filesystem_key(
        f"path:{canonical_path}",
        slug_hint=resolved.name or "workspace",
    )


def is_in_repo_wiki_workspace(workspace: Path) -> bool:
    """True when this folder already keeps wiki files in the workspace."""
    return modestore.is_legacy_wiki_workspace(workspace)


def _companion_marker_paths(workspace: Path) -> list[Path]:
    """Candidate companion.json paths for this repo identity."""
    paths = [default_state_store(workspace) / "companion.json"]
    raw = modestore._read_raw(workspace)
    wiki = raw.get("wiki") if isinstance(raw, dict) else None
    configured = wiki.get("path") if isinstance(wiki, dict) else None
    if isinstance(configured, str) and configured.strip():
        extra = Path(configured).expanduser() / "companion.json"
        if extra not in paths:
            paths.append(extra)
    return paths


def read_companion_marker(workspace: Path) -> dict[str, Any] | None:
    """Return the shared companion marker, if one is readable."""
    for marker in _companion_marker_paths(workspace):
        if not marker.is_file():
            continue
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            return data
    return None


def shared_wiki_enabled(workspace: Path) -> bool:
    """True when the repo identity recorded a successful Wiki enable."""
    marker = read_companion_marker(workspace)
    return bool(marker and marker.get("wiki_enabled") is True)


def backfill_legacy_wiki_enabled(
    workspace: Path, data: dict[str, Any] | None = None,
) -> bool:
    """Write ``wiki_enabled: true`` onto a v0.43.0 marker that omitted the key.

    v0.43.0 wrote ``companion.json`` only after a successful Enable, but
    without the flag. A workspace whose own ``mode.json`` already has
    ``wiki.enabled: true`` is the upgrade signal. Folder existence is
    not used.
    """
    resolved = _resolve(workspace)
    if is_in_repo_wiki_workspace(resolved):
        return False
    raw = data if data is not None else modestore._read_raw(resolved)
    if modestore._explicit_wiki_enabled(raw) is not True:
        return False
    wrote = False
    for marker in _companion_marker_paths(resolved):
        if not marker.is_file():
            continue
        try:
            payload = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict) or "wiki_enabled" in payload:
            continue
        payload["wiki_enabled"] = True
        atomicio.write_json_atomic(marker, payload)
        wrote = True
    return wrote


def write_shared_wiki_enabled(workspace: Path, enabled: bool) -> None:
    """Persist the repo-level Wiki flag after a successful enable or disable.

    Health bookkeeping may create ``wiki/`` and a failed Enable may leave
    ``companion.json`` behind. Inheritance keys off this explicit flag,
    which is written only after Enable succeeds and cleared on disable.
    """
    resolved = _resolve(workspace)
    if is_in_repo_wiki_workspace(resolved):
        return
    targets: list[Path] = []
    for marker in _companion_marker_paths(resolved):
        if marker.is_file() or enabled:
            targets.append(marker)
    if not targets and enabled:
        targets.append(default_state_store(resolved) / "companion.json")
    seen: set[Path] = set()
    for marker in targets:
        if marker in seen:
            continue
        seen.add(marker)
        if not enabled and not marker.is_file():
            continue
        marker.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {}
        if marker.is_file():
            try:
                raw = json.loads(marker.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raw = None
            if isinstance(raw, dict):
                payload = dict(raw)
        payload.setdefault("repo_key", repo_key(resolved))
        payload["wiki_enabled"] = bool(enabled)
        atomicio.write_json_atomic(marker, payload)


def should_inherit_companion_wiki(
    workspace: Path, data: dict[str, Any] | None = None,
) -> bool:
    """True when a worktree should pick up an already-enabled companion wiki.

    A worktree with no explicit Wiki setting inherits the shared
    ``wiki_enabled`` flag for its canonical repo identity. Folder
    existence is not enough: health ticks and failed Enable attempts
    can leave store directories behind.
    """
    resolved = _resolve(workspace)
    if is_in_repo_wiki_workspace(resolved):
        return False
    raw = data if data is not None else modestore._read_raw(resolved)
    if modestore._explicit_wiki_enabled(raw) is not None:
        return False
    return shared_wiki_enabled(resolved)


def uses_companion_store(workspace: Path) -> bool:
    """True when Wiki is on and the graph lives outside the code tree."""
    if is_in_repo_wiki_workspace(workspace):
        return False
    return modestore.wiki_enabled(workspace)


def default_state_store(workspace: Path) -> Path:
    return statedir.state_root() / "project-kg" / repo_key(workspace)


def _wiki_config(workspace: Path) -> dict[str, Any]:
    raw = modestore.load(workspace).get("wiki")
    return dict(raw) if isinstance(raw, dict) else {}


def _reject_unsafe_path_text(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        raise ProjectKgError("wiki store path is empty")
    if "\x00" in text:
        raise ProjectKgError("wiki store path is invalid")
    parts = Path(text).parts
    if ".." in parts:
        raise ProjectKgError("wiki store path must not contain '..'")
    return text


def validate_store_config(
    workspace: Path,
    *,
    store: str | None = None,
    path: str | None = None,
) -> dict[str, str]:
    """Validate ``store`` / ``path`` and return a normalised config.

    ``store`` is ``state`` (default) or ``repo``. A ``repo`` store
    requires a path to a separate wiki checkout. Path traversal and
    paths inside the coding workspace are rejected.
    """
    cfg = _wiki_config(workspace)
    mode = str(store if store is not None else cfg.get("store") or STORE_STATE)
    mode = mode.strip().lower() or STORE_STATE
    if mode not in STORE_MODES:
        raise ProjectKgError(
            f"wiki store must be '{STORE_STATE}' or '{STORE_REPO}'",
        )
    if mode == STORE_STATE:
        return {"store": STORE_STATE, "path": str(default_state_store(workspace))}

    raw_path = path if path is not None else cfg.get("path")
    if not isinstance(raw_path, str):
        raise ProjectKgError("wiki store 'repo' requires a path")
    text = _reject_unsafe_path_text(raw_path)
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        raise ProjectKgError("wiki store 'repo' path must be absolute")
    resolved = _resolve(candidate)
    workspace_root = _resolve(workspace)
    try:
        resolved.relative_to(workspace_root)
    except ValueError:
        pass
    else:
        raise ProjectKgError(
            "wiki store path must be outside the coding workspace",
        )
    if resolved.exists() and not resolved.is_dir():
        raise ProjectKgError("wiki store path is not a directory")
    if resolved == Path(resolved.anchor):
        raise ProjectKgError("wiki store path is invalid")
    return {"store": STORE_REPO, "path": str(resolved)}


def store_path(
    workspace: Path,
    *,
    store: str | None = None,
    path: str | None = None,
) -> Path:
    cfg = validate_store_config(workspace, store=store, path=path)
    return Path(cfg["path"])


def ce_workspace(workspace: Path) -> Path:
    """Folder Curiosity Engine should treat as the wiki workspace.

    Idempotent: a companion store path (marked by ``companion.json``)
    is returned unchanged so later helpers can resolve again safely.
    """
    resolved = _resolve(workspace)
    if (resolved / "companion.json").is_file():
        return resolved
    if uses_companion_store(resolved):
        return store_path(resolved)
    return resolved


def wiki_root(workspace: Path) -> Path:
    return ce_workspace(workspace) / "wiki"


def vault_root(workspace: Path) -> Path:
    return ce_workspace(workspace) / "vault"


def allow_in_repo_wiki_writes(workspace: Path) -> bool:
    """True when wiki side-effects may write inside the workspace folder."""
    return modestore.wiki_enabled(workspace) and is_in_repo_wiki_workspace(workspace)


def resolve_wiki_markdown(workspace: Path, rel: str) -> Path | None:
    """Resolve a wiki markdown path against the active wiki root.

    Accepts ``wiki/concepts/foo.md`` or ``concepts/foo.md``. Rejects
    absolute paths, ``..`` traversal, and non-markdown files.
    """
    if not rel or rel.startswith("/") or not rel.endswith(".md"):
        return None
    if "\x00" in rel:
        return None
    parts = Path(rel).parts
    if ".." in parts:
        return None
    wiki_rel = rel[5:] if parts and parts[0] == "wiki" else rel
    if not wiki_rel or wiki_rel.endswith("/"):
        return None
    wiki = wiki_root(workspace)
    try:
        target = (wiki / wiki_rel).resolve()
        target.relative_to(wiki.resolve())
    except (OSError, ValueError):
        return None
    return target


def worktree_path(workspace: Path) -> str:
    return str(_resolve(workspace))


def provenance(workspace: Path) -> dict[str, str | None]:
    """Worktree, branch, and timestamp for an appended companion entry."""
    stamp = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    if stamp.endswith("+00:00"):
        stamp = stamp[:-6] + "Z"
    return {
        "worktree_path": worktree_path(workspace),
        "branch": gitinfo.current_branch(workspace),
        "timestamp": stamp,
    }


def public_status(workspace: Path) -> dict[str, Any]:
    """Inspectable companion-KG status for the UI and tools."""
    resolved = _resolve(workspace)
    enabled = modestore.wiki_enabled(resolved)
    companion = uses_companion_store(resolved)
    in_repo = is_in_repo_wiki_workspace(resolved)
    try:
        cfg = validate_store_config(resolved)
        store_mode = cfg["store"]
        resolved_store = cfg["path"]
        config_error = None
    except ProjectKgError as exc:
        store_mode = str(_wiki_config(resolved).get("store") or STORE_STATE)
        resolved_store = None
        config_error = str(exc)
    location = None
    if enabled:
        if companion and resolved_store:
            location = str(Path(resolved_store) / "wiki")
        elif in_repo:
            location = str(resolved / "wiki")
    payload: dict[str, Any] = {
        "enabled": enabled,
        "location": location,
        "companion": companion,
        "repo_key": repo_key(resolved),
        "store": store_mode if companion or not in_repo else "workspace",
        "path": resolved_store if companion or not in_repo else str(resolved),
        "worktree_path": worktree_path(resolved),
        "branch": gitinfo.current_branch(resolved),
        "preview_origin_key": "workspace_path",
    }
    if config_error:
        payload["config_error"] = config_error
    return payload


def _thread_lock(store: Path) -> threading.RLock:
    key = str(_resolve(store))
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _THREAD_LOCKS[key] = lock
        return lock


def _lock_handle(handle: IO[bytes]) -> None:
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
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise ProjectKgError("companion store is locked") from exc
                time.sleep(0.05)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)


def _unlock_handle(handle: IO[bytes]) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def store_lock(store: Path) -> Iterator[None]:
    """Exclusive cross-platform lock for writes to one companion store."""
    store = Path(store)
    store.mkdir(parents=True, exist_ok=True)
    lock_path = store / _LOCK_NAME
    thread_lock = _thread_lock(store)
    with thread_lock:
        handle = lock_path.open("a+b")
        locked = False
        try:
            _lock_handle(handle)
            locked = True
            yield
        finally:
            if locked:
                try:
                    _unlock_handle(handle)
                except OSError:
                    pass
            handle.close()


def prepare_store(
    workspace: Path,
    *,
    store: str | None = None,
    path: str | None = None,
) -> Path:
    """Create the companion store skeleton. Does not enable Wiki."""
    cfg = validate_store_config(workspace, store=store, path=path)
    target = Path(cfg["path"])
    with store_lock(target):
        (target / "wiki").mkdir(parents=True, exist_ok=True)
        (target / "vault").mkdir(parents=True, exist_ok=True)
        marker = target / "companion.json"
        if not marker.is_file():
            payload = {
                "repo_key": repo_key(workspace),
                "store": cfg["store"],
                "wiki_enabled": False,
                "created": provenance(workspace),
            }
            atomicio.write_json_atomic(marker, payload)
    return target


def record_wiki_store(
    workspace: Path,
    *,
    enabled: bool,
    store: str | None = None,
    path: str | None = None,
) -> dict[str, Any]:
    """Persist wiki enablement and companion store info in mode.json."""
    cfg = None
    if enabled and not is_in_repo_wiki_workspace(workspace):
        cfg = validate_store_config(workspace, store=store, path=path)
    modestore.set_wiki_enabled(workspace, enabled)
    write_shared_wiki_enabled(workspace, enabled)
    if cfg is None:
        return modestore.load(workspace)

    def mutate(current: dict[str, Any]) -> None:
        wiki = current.get("wiki")
        wiki_obj = dict(wiki) if isinstance(wiki, dict) else {}
        wiki_obj["enabled"] = True
        wiki_obj["store"] = cfg["store"]
        wiki_obj["path"] = cfg["path"]
        wiki_obj["repo_key"] = repo_key(workspace)
        current["wiki"] = wiki_obj

    modestore.update(workspace, mutate)
    return modestore.load(workspace)


def _ensure_trailing_newline(path: Path) -> None:
    """If a previous writer died mid-line, isolate the torn tail."""
    if not path.is_file() or path.stat().st_size == 0:
        return
    with path.open("rb") as handle:
        handle.seek(-1, os.SEEK_END)
        last = handle.read(1)
    if last != b"\n":
        with path.open("ab") as handle:
            handle.write(b"\n")
            handle.flush()
            os.fsync(handle.fileno())


def read_entries(workspace: Path) -> list[dict[str, Any]]:
    """Return parseable companion journal entries, skipping torn lines."""
    if is_in_repo_wiki_workspace(workspace):
        raise ProjectKgError("in-repo wiki workspaces do not use the companion store")
    path = store_path(workspace) / _ENTRIES_NAME
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProjectKgError(f"companion journal unreadable: {exc}") from exc
    for line in text.splitlines():
        raw = line.strip()
        if not raw:
            continue
        try:
            item = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def append_entry(workspace: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """Append one companion-graph entry with worktree provenance."""
    if not isinstance(entry, dict):
        raise ProjectKgError("companion entry must be an object")
    if is_in_repo_wiki_workspace(workspace):
        raise ProjectKgError("in-repo wiki workspaces do not use the companion store")
    target = store_path(workspace)
    record = dict(entry)
    record["provenance"] = provenance(workspace)
    line = json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n"
    with store_lock(target):
        entries = target / _ENTRIES_NAME
        _ensure_trailing_newline(entries)
        with entries.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
    return record
