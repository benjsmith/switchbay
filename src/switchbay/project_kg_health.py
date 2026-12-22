"""Read-only wiki-health pass for the companion project KG.

Keeps companion wiki pages accurate without editing or deleting history.
The pass inspects the tracked git branch with read-only git commands,
appends dated errata blocks in the companion store, and rebuilds a
disposable Current State view.

The last verified commit SHA is an internal staleness watermark. It is
never returned as a commit-metrics or activity view.

Companion store layout (under ``<workspace>/.workbench/project-kg/``):

* ``pages/`` — immutable markdown pages; errata blocks are appended
* ``health.json`` — watermark, due/quiet bookkeeping, per-workspace settings
* ``current-state.json`` / ``current-state.md`` — derived Current State
* ``decisions.md`` — optional later decisions that supersede claims

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from aiohttp import web

from switchbay import atomicio

log = logging.getLogger("switchbay.project_kg_health")

STORE_REL = Path(".workbench") / "project-kg"
DEFAULT_COMMIT_THRESHOLD = 20
DEFAULT_QUIET_MINUTES = 10
TICK_S = 15.0
SHORT_SHA = 7

# Git subcommands this module may invoke. Anything that writes the
# working tree, index, refs, config, or hooks is absent on purpose.
_READ_ONLY_GIT = frozenset({
    "rev-parse",
    "rev-list",
    "log",
    "diff",
    "show",
    "status",
    "symbolic-ref",
    "merge-base",
    "cat-file",
    "name-rev",
})

_ERRATA_HEAD = re.compile(
    r"^> \*\*Errata, (?P<date>\d{1,2} [A-Z][a-z]{2} \d{4})\*\* \((?P<meta>[^)]*)\)\s*$"
)
_ERRATA_BODY = re.compile(
    r"^> (?P<superseded>.+?) Superseded: (?P<current>.+)\s*$"
)
_SENTENCE = re.compile(r"[^.!?\n]+(?:[.!?]+|$)")
_PR_REF = re.compile(
    r"(?:pull request #|#)(?P<num>\d+)",
    re.IGNORECASE,
)
_MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)
_DECISION_LINE = re.compile(
    r"^(?:[-*]\s+)?(?:\d{1,2} [A-Z][a-z]{2} \d{4}:\s+)?"
    r"(?P<current>.+?)\s+Supersedes:\s+(?P<superseded>.+?)\s*$"
)

_clock: Callable[[], float] = time.time
_utcnow: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
_pass_locks: dict[str, threading.Lock] = {}
_pass_locks_guard = threading.Lock()
_running: dict[str, bool] = {}
_bg_tasks: dict[str, asyncio.Task[Any]] = {}


def set_clock(fn: Callable[[], float] | None) -> None:
    """Override the wall clock. Tests use this for the quiet-period debounce."""
    global _clock
    _clock = fn or time.time


def set_utcnow(fn: Callable[[], datetime] | None) -> None:
    """Override UTC now. Tests pin the errata date with this."""
    global _utcnow
    _utcnow = fn or (lambda: datetime.now(timezone.utc))


def _now() -> float:
    return float(_clock())


# ── store paths ────────────────────────────────────────────────────


def store_dir(workspace: Path) -> Path:
    return Path(workspace) / STORE_REL


def pages_dir(workspace: Path) -> Path:
    return store_dir(workspace) / "pages"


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


def _workspace_key(workspace: Path) -> str:
    try:
        return str(Path(workspace).resolve())
    except OSError:
        return str(workspace)


def _lock_for(workspace: Path) -> threading.Lock:
    key = _workspace_key(workspace)
    with _pass_locks_guard:
        lock = _pass_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _pass_locks[key] = lock
        return lock


# ── settings / watermark (internal) ────────────────────────────────


def default_health_state() -> dict[str, Any]:
    return {
        "watermark": "",
        "due": False,
        "due_reason": "",
        "last_tip": "",
        "last_tip_seen_at": 0.0,
        "last_pass_at": "",
        "commit_threshold": DEFAULT_COMMIT_THRESHOLD,
        "quiet_minutes": DEFAULT_QUIET_MINUTES,
        "repo": "",
        "branch": "",
    }


def load_health_state(workspace: Path) -> dict[str, Any]:
    path = health_path(workspace)
    state = default_health_state()
    if not path.is_file():
        return state
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return state
    if not isinstance(raw, dict):
        return state
    state.update(raw)
    try:
        state["commit_threshold"] = max(1, int(state.get("commit_threshold") or DEFAULT_COMMIT_THRESHOLD))
    except (TypeError, ValueError):
        state["commit_threshold"] = DEFAULT_COMMIT_THRESHOLD
    try:
        state["quiet_minutes"] = max(0, int(state.get("quiet_minutes") if state.get("quiet_minutes") is not None else DEFAULT_QUIET_MINUTES))
    except (TypeError, ValueError):
        state["quiet_minutes"] = DEFAULT_QUIET_MINUTES
    state["watermark"] = str(state.get("watermark") or "")
    return state


def save_health_state(workspace: Path, state: dict[str, Any]) -> None:
    ensure_store(workspace)
    atomicio.write_json_atomic(health_path(workspace), state)


def configure_workspace(
    workspace: Path,
    *,
    repo: str | Path | None = None,
    branch: str | None = None,
    commit_threshold: int | None = None,
    quiet_minutes: int | None = None,
) -> dict[str, Any]:
    """Write per-workspace health settings into the companion store."""
    state = load_health_state(workspace)
    if repo is not None:
        state["repo"] = str(repo)
    if branch is not None:
        state["branch"] = str(branch)
    if commit_threshold is not None:
        state["commit_threshold"] = max(1, int(commit_threshold))
    if quiet_minutes is not None:
        state["quiet_minutes"] = max(0, int(quiet_minutes))
    save_health_state(workspace, state)
    return state


# ── read-only git ──────────────────────────────────────────────────


class GitReadError(RuntimeError):
    """A read-only git command failed."""


def git_readonly(repo: Path, *args: str, timeout_s: float = 30.0) -> str:
    """Run one allowlisted read-only git command and return stdout."""
    if not args:
        raise GitReadError("git command missing")
    verb = args[0]
    if verb not in _READ_ONLY_GIT:
        raise GitReadError(f"refusing non-read-only git command: {verb}")
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_PAGER"] = "cat"
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitReadError(str(exc)) from exc
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "git failed").strip()
        raise GitReadError(err)
    return proc.stdout


def resolve_repo(workspace: Path, state: dict[str, Any] | None = None) -> Path | None:
    """Tracked code repo: explicit setting, else the workspace when it is a git checkout."""
    state = state or load_health_state(workspace)
    configured = str(state.get("repo") or "").strip()
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            path = (Path(workspace) / path).resolve()
        return path if path.exists() else None
    root = Path(workspace)
    if (root / ".git").exists():
        return root
    return None


def resolve_branch(repo: Path, state: dict[str, Any] | None = None) -> str:
    configured = str((state or {}).get("branch") or "").strip()
    if configured:
        return configured
    try:
        name = git_readonly(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    except GitReadError:
        return "HEAD"
    return name or "HEAD"


def resolve_tip(repo: Path, branch: str) -> str:
    ref = branch if branch and branch != "HEAD" else "HEAD"
    return git_readonly(repo, "rev-parse", "--verify", ref).strip()


def commits_ahead(repo: Path, watermark: str, tip: str) -> int:
    if not watermark or watermark == tip:
        return 0
    out = git_readonly(repo, "rev-list", "--count", f"{watermark}..{tip}").strip()
    return int(out or "0")


def merge_commits_ahead(repo: Path, watermark: str, tip: str) -> int:
    if not watermark or watermark == tip:
        return 0
    out = git_readonly(repo, "rev-list", "--count", "--merges", f"{watermark}..{tip}").strip()
    return int(out or "0")


def last_commit_unix(repo: Path, tip: str) -> float:
    out = git_readonly(repo, "log", "-1", "--format=%ct", tip).strip()
    return float(out or "0")


def short_sha(sha: str) -> str:
    text = (sha or "").strip()
    return text[:SHORT_SHA] if text else ""


def repo_provenance(repo: Path, branch: str) -> dict[str, str]:
    worktree = ""
    try:
        worktree = git_readonly(repo, "rev-parse", "--show-toplevel").strip()
    except GitReadError:
        worktree = str(repo)
    return {"branch": branch, "worktree": worktree}


def hooks_fingerprint(repo: Path) -> dict[str, tuple[int, int]]:
    """Name → (mtime_ns, size) for files under the git hooks directory."""
    try:
        git_dir = git_readonly(repo, "rev-parse", "--git-dir").strip()
    except GitReadError:
        return {}
    hooks = Path(git_dir)
    if not hooks.is_absolute():
        hooks = (repo / hooks).resolve()
    hooks = hooks / "hooks"
    found: dict[str, tuple[int, int]] = {}
    if not hooks.is_dir():
        return found
    for path in sorted(hooks.iterdir()):
        if not path.is_file():
            continue
        st = path.stat()
        found[path.name] = (int(st.st_mtime_ns), int(st.st_size))
    return found


def porcelain_status(repo: Path) -> str:
    return git_readonly(repo, "status", "--porcelain")


# ── due trigger + quiet-period debounce ────────────────────────────


def pass_is_due(
    *,
    watermark: str,
    tip: str,
    ahead: int,
    merges: int,
    threshold: int = DEFAULT_COMMIT_THRESHOLD,
) -> tuple[bool, str]:
    """Due when the branch moved ``threshold`` commits past the watermark, or a merge landed."""
    if not tip:
        return False, ""
    if not watermark:
        return False, ""
    if tip == watermark:
        return False, ""
    if merges >= 1:
        return True, "merge"
    if ahead >= threshold:
        return True, "threshold"
    return False, ""


def quiet_period_elapsed(
    *,
    last_commit_at: float,
    now: float,
    quiet_minutes: int = DEFAULT_QUIET_MINUTES,
) -> bool:
    if quiet_minutes <= 0:
        return True
    if last_commit_at <= 0:
        return False
    return (now - last_commit_at) >= (quiet_minutes * 60.0)


def observe_branch(workspace: Path, *, now: float | None = None) -> dict[str, Any]:
    """Refresh due/quiet bookkeeping from the tracked branch. Does not run the pass."""
    now = _now() if now is None else now
    state = load_health_state(workspace)
    repo = resolve_repo(workspace, state)
    if repo is None:
        state["due"] = False
        state["due_reason"] = ""
        save_health_state(workspace, state)
        return state
    branch = resolve_branch(repo, state)
    try:
        tip = resolve_tip(repo, branch)
    except GitReadError:
        return state
    watermark = str(state.get("watermark") or "")
    if not watermark:
        state["watermark"] = tip
        state["due"] = False
        state["due_reason"] = ""
        state["last_tip"] = tip
        state["last_tip_seen_at"] = now
        save_health_state(workspace, state)
        return state
    if tip != state.get("last_tip"):
        state["last_tip"] = tip
        state["last_tip_seen_at"] = now
    try:
        ahead = commits_ahead(repo, watermark, tip)
        merges = merge_commits_ahead(repo, watermark, tip)
    except GitReadError:
        save_health_state(workspace, state)
        return state
    due, reason = pass_is_due(
        watermark=watermark,
        tip=tip,
        ahead=ahead,
        merges=merges,
        threshold=int(state["commit_threshold"]),
    )
    state["due"] = due
    state["due_reason"] = reason
    save_health_state(workspace, state)
    return state


def should_run_scheduled_pass(workspace: Path, *, now: float | None = None) -> bool:
    """True when a due pass has also sat through the quiet period."""
    now = _now() if now is None else now
    state = observe_branch(workspace, now=now)
    if not state.get("due"):
        return False
    repo = resolve_repo(workspace, state)
    if repo is None:
        return False
    branch = resolve_branch(repo, state)
    try:
        tip = resolve_tip(repo, branch)
        last_at = last_commit_unix(repo, tip)
    except GitReadError:
        return False
    return quiet_period_elapsed(
        last_commit_at=last_at,
        now=now,
        quiet_minutes=int(state["quiet_minutes"]),
    )


# ── pages, claims, errata ──────────────────────────────────────────


@dataclass
class ErrataBlock:
    date: str
    meta: str
    superseded: str
    current: str
    raw: str
    index: int

    @property
    def anchor(self) -> str:
        return f"errata-{self.index}"


@dataclass
class ParsedPage:
    rel: str
    original: str
    original_bytes: bytes
    blocks: list[ErrataBlock] = field(default_factory=list)
    full_bytes: bytes = b""


def format_errata_date(when: datetime | None = None) -> str:
    when = when or _utcnow()
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    when = when.astimezone(timezone.utc)
    return f"{when.day} {_MONTHS[when.month - 1]} {when.year}"


def format_errata_block(
    *,
    date: str,
    commit_from: str,
    commit_to: str,
    superseded: str,
    current: str,
    pr: int | None = None,
    branch: str = "",
    worktree: str = "",
) -> str:
    """Exact dated errata block appended beneath an immutable page."""
    meta_parts = [f"commits `{short_sha(commit_from)}..{short_sha(commit_to)}`"]
    if pr is not None:
        meta_parts.append(f"PR #{int(pr)}")
    if branch:
        meta_parts.append(f"branch `{branch}`")
    if worktree:
        meta_parts.append(f"worktree `{worktree}`")
    superseded = " ".join(superseded.split())
    current = " ".join(current.split())
    if superseded and superseded[-1] not in ".!?":
        superseded += "."
    return (
        f"> **Errata, {date}** ({', '.join(meta_parts)})\n"
        f"> {superseded} Superseded: {current}\n"
    )


def split_page(text: str, rel: str = "") -> ParsedPage:
    raw = text
    lines = raw.splitlines(keepends=True)
    cut = len(lines)
    i = 0
    while i < len(lines):
        if _ERRATA_HEAD.match(lines[i].rstrip("\n")):
            cut = i
            break
        i += 1
    original = "".join(lines[:cut])
    rest = lines[cut:]
    blocks: list[ErrataBlock] = []
    j = 0
    while j < len(rest):
        line = rest[j].rstrip("\n")
        if line.strip() == "":
            j += 1
            continue
        head = _ERRATA_HEAD.match(line)
        if not head:
            j += 1
            continue
        body_line = rest[j + 1].rstrip("\n") if j + 1 < len(rest) else ""
        body = _ERRATA_BODY.match(body_line)
        raw_block = rest[j] + (rest[j + 1] if j + 1 < len(rest) else "")
        if body:
            blocks.append(ErrataBlock(
                date=head.group("date"),
                meta=head.group("meta"),
                superseded=body.group("superseded").strip(),
                current=body.group("current").strip(),
                raw=raw_block if raw_block.endswith("\n") else raw_block + "\n",
                index=len(blocks) + 1,
            ))
            j += 2
        else:
            j += 1
    original_bytes = original.encode("utf-8")
    return ParsedPage(
        rel=rel,
        original=original,
        original_bytes=original_bytes,
        blocks=blocks,
        full_bytes=text.encode("utf-8"),
    )


def _strip_frontmatter(text: str) -> str:
    if not text.startswith("---"):
        return text
    end = text.find("\n---", 3)
    if end == -1:
        return text
    rest = text[end + 4:]
    return rest[1:] if rest.startswith("\n") else rest


def extract_claims(original: str) -> list[str]:
    """Claim sentences from the immutable page body, in document order."""
    body = _strip_frontmatter(original)
    claims: list[str] = []
    seen: set[str] = set()
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(">"):
            continue
        if line.startswith("```"):
            continue
        line = re.sub(r"^[-*+]\s+", "", line)
        for match in _SENTENCE.finditer(line):
            claim = " ".join(match.group(0).split()).strip()
            if len(claim) < 8:
                continue
            key = claim.casefold()
            if key in seen:
                continue
            seen.add(key)
            claims.append(claim)
    return claims


def page_rel(path: Path, workspace: Path) -> str:
    try:
        return path.resolve().relative_to(pages_dir(workspace).resolve()).as_posix()
    except ValueError:
        return path.name


def list_pages(workspace: Path) -> list[Path]:
    root = pages_dir(workspace)
    if not root.is_dir():
        return []
    return sorted(p for p in root.rglob("*.md") if p.is_file())


def read_page(workspace: Path, rel: str) -> ParsedPage | None:
    path = pages_dir(workspace) / rel
    if not path.is_file():
        # Allow a bare stem.
        matches = [p for p in list_pages(workspace) if p.name == rel or p.stem == Path(rel).stem]
        if len(matches) != 1:
            return None
        path = matches[0]
        rel = page_rel(path, workspace)
    text = path.read_text(encoding="utf-8")
    parsed = split_page(text, rel=rel)
    parsed.full_bytes = path.read_bytes()
    return parsed


def add_page(workspace: Path, rel: str, text: str) -> Path:
    """Write a new companion page and rebuild Current State. Does not edit existing pages."""
    ensure_store(workspace)
    path = pages_dir(workspace) / rel
    if path.exists():
        raise FileExistsError(f"companion page already exists: {rel}")
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = text if text.endswith("\n") else text + "\n"
    path.write_text(payload, encoding="utf-8")
    rebuild_current_state(workspace)
    return path


def append_errata_block(workspace: Path, rel: str, block: str) -> ParsedPage:
    """Append one errata block. Original page bytes stay a byte-for-byte prefix."""
    path = pages_dir(workspace) / rel
    before = path.read_bytes()
    parsed = split_page(before.decode("utf-8"), rel=rel)
    original = parsed.original_bytes
    if before[:len(original)] != original:
        raise RuntimeError(f"companion page prefix drifted before append: {rel}")
    addition = block if block.endswith("\n") else block + "\n"
    if before and not before.endswith(b"\n"):
        new = before + b"\n\n" + addition.encode("utf-8")
    elif before.endswith(b"\n\n") or not before:
        new = before + addition.encode("utf-8")
    else:
        new = before + b"\n" + addition.encode("utf-8")
    path.write_bytes(new)
    after = path.read_bytes()
    if after[:len(original)] != original:
        path.write_bytes(before)
        raise RuntimeError(f"refusing to keep a mutated companion page: {rel}")
    if after[:len(before)] != before:
        path.write_bytes(before)
        raise RuntimeError(f"errata append rewrote existing page bytes: {rel}")
    rebuild_current_state(workspace)
    return split_page(after.decode("utf-8"), rel=rel)


# ── diffs, decisions, stale claims ─────────────────────────────────


@dataclass
class DiffHunk:
    path: str
    removed: list[str]
    added: list[str]


def parse_unified_diff(diff_text: str) -> list[DiffHunk]:
    hunks: list[DiffHunk] = []
    path = ""
    removed: list[str] = []
    added: list[str] = []

    def flush() -> None:
        nonlocal removed, added
        if path and (removed or added):
            hunks.append(DiffHunk(path=path, removed=removed, added=added))
        removed, added = [], []

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            flush()
            path = ""
            continue
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target.startswith("b/"):
                target = target[2:]
            path = target
            continue
        if line.startswith("@@"):
            flush()
            continue
        if line.startswith("-") and not line.startswith("---"):
            removed.append(line[1:])
        elif line.startswith("+") and not line.startswith("+++"):
            added.append(line[1:])
    flush()
    return hunks


def _norm(text: str) -> str:
    return " ".join(text.split()).strip().casefold().rstrip(".!?")


def _claim_in_line(claim: str, line: str) -> bool:
    c = _norm(claim)
    l = _norm(line)
    if not c or not l:
        return False
    return c == l or c in l or l in c


def find_pr_number(repo: Path, watermark: str, tip: str) -> int | None:
    if not watermark or watermark == tip:
        return None
    try:
        log_text = git_readonly(
            repo, "log", "--format=%s%n%b", f"{watermark}..{tip}",
        )
    except GitReadError:
        return None
    found: int | None = None
    for match in _PR_REF.finditer(log_text):
        found = int(match.group("num"))
    return found


def load_decisions(workspace: Path) -> list[tuple[str, str]]:
    path = decisions_path(workspace)
    if not path.is_file():
        return []
    out: list[tuple[str, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = _DECISION_LINE.match(line.strip())
        if match:
            out.append((match.group("superseded").strip(), match.group("current").strip()))
    return out


def stale_claims_for_page(
    parsed: ParsedPage,
    hunks: list[DiffHunk],
    decisions: list[tuple[str, str]],
) -> list[tuple[str, str]]:
    """Return (superseded effective statement, current fact) pairs."""
    claims = extract_claims(parsed.original)
    effective = {claim: claim for claim in claims}
    for block in parsed.blocks:
        for claim in claims:
            if _norm(block.superseded) in {_norm(claim), _norm(effective[claim])}:
                effective[claim] = block.current
    stale: list[tuple[str, str]] = []
    seen: set[str] = set()
    for claim in claims:
        current_stmt = effective[claim]
        replacement = ""
        for hunk in hunks:
            hit = any(_claim_in_line(current_stmt, line) or _claim_in_line(claim, line) for line in hunk.removed)
            if not hit:
                continue
            added = [ln.strip() for ln in hunk.added if ln.strip() and not ln.strip().startswith("#")]
            if added:
                replacement = added[0]
                break
        if not replacement:
            for superseded, current in decisions:
                if _norm(superseded) in {_norm(current_stmt), _norm(claim)}:
                    replacement = current
                    break
        if not replacement:
            continue
        if _norm(replacement) == _norm(current_stmt):
            continue
        key = _norm(current_stmt)
        if key in seen:
            continue
        seen.add(key)
        stale.append((current_stmt, replacement))
    return stale


def range_start_for_page(parsed: ParsedPage, watermark: str) -> str:
    """Diff from the latest errata range end when present, else the watermark."""
    if parsed.blocks:
        meta = parsed.blocks[-1].meta
        match = re.search(r"commits `([0-9a-f]+)\.\.([0-9a-f]+)`", meta)
        if match:
            return match.group(2)
    return short_sha(watermark) if watermark else watermark


# ── Current State rebuild ──────────────────────────────────────────


def _page_link(rel: str) -> str:
    return f"pages/{rel}"


def build_current_state(workspace: Path) -> dict[str, Any]:
    pages_out: list[dict[str, Any]] = []
    for path in list_pages(workspace):
        rel = page_rel(path, workspace)
        parsed = split_page(path.read_text(encoding="utf-8"), rel=rel)
        claims = extract_claims(parsed.original)
        effective = {claim: claim for claim in claims}
        source = {claim: "" for claim in claims}
        for block in parsed.blocks:
            for claim in claims:
                if _norm(block.superseded) in {_norm(claim), _norm(effective[claim])}:
                    effective[claim] = block.current
                    source[claim] = f"{_page_link(rel)}#{block.anchor}"
        claim_rows = []
        for claim in claims:
            claim_rows.append({
                "claim": claim,
                "statement": effective[claim],
                "page": _page_link(rel),
                "errata": source[claim],
            })
        pages_out.append({
            "page": rel,
            "link": _page_link(rel),
            "errata_count": len(parsed.blocks),
            "claims": claim_rows,
        })
    pages_out.sort(key=lambda row: row["page"])
    return {
        "pages": pages_out,
    }


def render_current_state_md(state: dict[str, Any]) -> str:
    lines = ["# Current State", ""]
    for page in state.get("pages") or []:
        lines.append(f"## {page['page']}")
        lines.append("")
        for claim in page.get("claims") or []:
            src = claim.get("errata") or claim.get("page")
            lines.append(f"- {claim['statement']} ({src})")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def rebuild_current_state(workspace: Path) -> dict[str, Any]:
    """Rebuild the disposable Current State index from pages and errata blocks."""
    ensure_store(workspace)
    state = build_current_state(workspace)
    atomicio.write_json_atomic(current_state_json_path(workspace), state)
    atomicio.write_text_atomic(current_state_md_path(workspace), render_current_state_md(state))
    return state


def delete_current_state(workspace: Path) -> None:
    for path in (current_state_json_path(workspace), current_state_md_path(workspace)):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def read_current_state_for_agents(workspace: Path) -> dict[str, Any]:
    """Agents answering current-project questions read this view first."""
    path = current_state_json_path(workspace)
    if not path.is_file():
        return build_current_state(workspace)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return build_current_state(workspace)
    return raw if isinstance(raw, dict) else build_current_state(workspace)


def read_page_for_audit(workspace: Path, page: str) -> dict[str, Any]:
    """Replay/audit: original immutable page text plus appended errata blocks."""
    parsed = read_page(workspace, page)
    if parsed is None:
        return {"error": f"no companion page matching {page!r}"}
    return {
        "page": parsed.rel,
        "original": parsed.original,
        "errata": [
            {
                "index": block.index,
                "date": block.date,
                "meta": block.meta,
                "superseded": block.superseded,
                "current": block.current,
                "anchor": block.anchor,
            }
            for block in parsed.blocks
        ],
        "text": parsed.full_bytes.decode("utf-8"),
    }


def page_current_state(workspace: Path, page: str) -> dict[str, Any]:
    parsed = read_page(workspace, page)
    if parsed is None:
        # Wiki UI paths may be wiki-relative; try the companion page stem.
        stem = Path(page).name
        parsed = read_page(workspace, stem)
    state = read_current_state_for_agents(workspace)
    if parsed is None:
        return {
            "page": page,
            "errata_count": 0,
            "collapsed_default": True,
            "claims": [],
        }
    row = next((p for p in state.get("pages") or [] if p.get("page") == parsed.rel), None)
    count = len(parsed.blocks)
    return {
        "page": parsed.rel,
        "errata_count": count,
        "collapsed_default": count == 0,
        "claims": (row or {}).get("claims") or [],
    }


# ── the pass ───────────────────────────────────────────────────────


def _full_sha(repo: Path, maybe_short: str, tip: str) -> str:
    if not maybe_short:
        return maybe_short
    if len(maybe_short) >= 40:
        return maybe_short
    try:
        return git_readonly(repo, "rev-parse", "--verify", maybe_short).strip()
    except GitReadError:
        return maybe_short


def run_health_pass(workspace: Path, *, force: bool = False) -> dict[str, Any]:
    """Inspect the tracked branch and append errata. Never writes the code repo."""
    lock = _lock_for(workspace)
    if not lock.acquire(blocking=False):
        return {"ok": False, "error": "health pass already running", "running": True}
    key = _workspace_key(workspace)
    _running[key] = True
    try:
        return _run_health_pass_locked(workspace, force=force)
    finally:
        _running[key] = False
        lock.release()


def _run_health_pass_locked(workspace: Path, *, force: bool) -> dict[str, Any]:
    ensure_store(workspace)
    state = load_health_state(workspace)
    repo = resolve_repo(workspace, state)
    if repo is None:
        rebuild_current_state(workspace)
        return {"ok": False, "error": "no tracked git repo", "appended": 0}

    hooks_before = hooks_fingerprint(repo)
    porcelain_before = porcelain_status(repo)

    branch = resolve_branch(repo, state)
    tip = resolve_tip(repo, branch)
    watermark = str(state.get("watermark") or "")
    if not watermark:
        watermark = tip
        state["watermark"] = tip

    provenance = repo_provenance(repo, branch)
    pr = find_pr_number(repo, watermark, tip) if watermark != tip else None
    date = format_errata_date()
    decisions = load_decisions(workspace)
    appended = 0

    for path in list_pages(workspace):
        rel = page_rel(path, workspace)
        before = path.read_bytes()
        parsed = split_page(before.decode("utf-8"), rel=rel)
        start = watermark
        if parsed.blocks:
            short_start = range_start_for_page(parsed, watermark)
            start = _full_sha(repo, short_start, watermark)
        if start == tip:
            if before[:len(parsed.original_bytes)] != parsed.original_bytes:
                raise RuntimeError(f"companion page mutated: {rel}")
            continue
        try:
            diff_text = git_readonly(repo, "diff", f"{start}..{tip}")
        except GitReadError:
            diff_text = git_readonly(repo, "diff", f"{watermark}..{tip}")
        hunks = parse_unified_diff(diff_text)
        stale = stale_claims_for_page(parsed, hunks, decisions)
        for superseded, current in stale:
            block = format_errata_block(
                date=date,
                commit_from=start,
                commit_to=tip,
                superseded=superseded,
                current=current,
                pr=pr,
                branch=provenance.get("branch") or "",
                worktree=provenance.get("worktree") or "",
            )
            append_errata_block(workspace, rel, block)
            appended += 1
        after = path.read_bytes()
        if after[:len(parsed.original_bytes)] != parsed.original_bytes:
            raise RuntimeError(f"health pass mutated original page bytes: {rel}")

    rebuild_current_state(workspace)
    state["watermark"] = tip
    state["due"] = False
    state["due_reason"] = ""
    state["last_tip"] = tip
    state["last_tip_seen_at"] = _now()
    state["last_pass_at"] = _utcnow().replace(microsecond=0).isoformat().replace("+00:00", "Z")
    save_health_state(workspace, state)

    hooks_after = hooks_fingerprint(repo)
    porcelain_after = porcelain_status(repo)
    if hooks_after != hooks_before:
        raise RuntimeError("health pass touched .git/hooks")
    if porcelain_after != porcelain_before:
        raise RuntimeError("health pass dirtied the tracked repo")
    return {
        "ok": True,
        "appended": appended,
        "forced": bool(force),
        "pages": len(list_pages(workspace)),
    }


def public_status(workspace: Path) -> dict[str, Any]:
    """UI/API status. Omits the watermark and any commit counts."""
    state = load_health_state(workspace)
    repo = resolve_repo(workspace, state)
    pages = list_pages(workspace)
    errata = 0
    for path in pages:
        parsed = split_page(path.read_text(encoding="utf-8"), rel=page_rel(path, workspace))
        errata += len(parsed.blocks)
    key = _workspace_key(workspace)
    return {
        "available": repo is not None,
        "running": bool(_running.get(key)),
        "due": bool(state.get("due")),
        "last_pass_at": state.get("last_pass_at") or "",
        "pages": len(pages),
        "errata_blocks": errata,
    }


# ── daemon HTTP + background loop ──────────────────────────────────


def _request_workspace(request: web.Request) -> Path:
    ws = request.match_info.get("ws")
    active = Path(request.app["workspace"])
    if not ws:
        return active
    raw = ws
    if raw in {active.name, str(active), active.as_posix()}:
        return active
    candidate = Path(raw)
    if candidate.exists() and candidate.resolve() == active.resolve():
        return active
    raise web.HTTPNotFound(text=json.dumps({"error": "workspace not found"}), content_type="application/json")


async def handle_project_kg_health_get(request: web.Request) -> web.Response:
    workspace = _request_workspace(request)
    status = await asyncio.to_thread(public_status, workspace)
    return web.json_response(status)


async def handle_project_kg_health_check_now(request: web.Request) -> web.Response:
    """Start the health pass in the background and return immediately."""
    workspace = _request_workspace(request)
    key = _workspace_key(workspace)
    existing = _bg_tasks.get(key)
    if existing is not None and not existing.done():
        return web.json_response({"ok": True, "started": False, "running": True})

    async def _run() -> None:
        try:
            await asyncio.to_thread(run_health_pass, workspace, force=True)
        except Exception:  # noqa: BLE001
            log.exception("project KG health pass failed")

    task = asyncio.create_task(_run())
    _bg_tasks[key] = task
    return web.json_response({"ok": True, "started": True, "running": True})


async def handle_project_kg_current_state(request: web.Request) -> web.Response:
    workspace = _request_workspace(request)
    state = await asyncio.to_thread(read_current_state_for_agents, workspace)
    return web.json_response(state)


async def handle_project_kg_page_state(request: web.Request) -> web.Response:
    workspace = _request_workspace(request)
    page = str(request.query.get("page") or "")
    body = await asyncio.to_thread(page_current_state, workspace, page)
    return web.json_response(body)


async def project_kg_health_loop(app: web.Application) -> None:
    """Poll the active workspace; run a due pass after the quiet period."""
    try:
        while True:
            ws = app.get("workspace")
            if ws:
                workspace = Path(ws)
                try:
                    due_ready = await asyncio.to_thread(should_run_scheduled_pass, workspace)
                    if due_ready:
                        await asyncio.to_thread(run_health_pass, workspace, force=False)
                    else:
                        await asyncio.to_thread(observe_branch, workspace)
                except Exception:  # noqa: BLE001
                    log.exception("project KG health tick failed")
            await asyncio.sleep(TICK_S)
    except asyncio.CancelledError:
        return


def register_routes(app: web.Application) -> None:
    app.router.add_get("/api/wiki/health", handle_project_kg_health_get)
    app.router.add_post("/api/wiki/health/check-now", handle_project_kg_health_check_now)
    app.router.add_get("/api/wiki/health/current-state", handle_project_kg_current_state)
    app.router.add_get("/api/wiki/health/page", handle_project_kg_page_state)
    app.router.add_get("/api/workspaces/{ws}/wiki/health", handle_project_kg_health_get)
    app.router.add_post("/api/workspaces/{ws}/wiki/health/check-now", handle_project_kg_health_check_now)
    app.router.add_get("/api/workspaces/{ws}/wiki/health/current-state", handle_project_kg_current_state)
    app.router.add_get("/api/workspaces/{ws}/wiki/health/page", handle_project_kg_page_state)
