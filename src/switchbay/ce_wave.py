"""Wave start and finish checks for a CURATE wave.

A model can say it committed when it did not. ce_wave_prime records the
wiki HEAD at wave start; ce_wave_finish compares it with the HEAD and
working tree now, so a wave counts as done only when git agrees.

    start  = record_start(workspace)        # called by ce_wave_prime
    state  = check_finish(workspace)        # called by ce_wave_finish
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

START_FILE = Path(".curator") / ".wave-start.json"

# Used only when git has no identity for the wiki repo. Without it a
# fresh wiki on a machine with no global user.email cannot commit, and
# the model goes looking for ways to set one (editing wiki/.git/config,
# shell calls) instead of finishing the wave.
FALLBACK_NAME = "Switch Bay curator"
FALLBACK_EMAIL = "curator@localhost"


@dataclass(frozen=True)
class Committed:
    kind: Literal["committed"]
    start: str
    head: str
    commits: int


@dataclass(frozen=True)
class Uncommitted:
    kind: Literal["uncommitted"]
    files: tuple[str, ...]


@dataclass(frozen=True)
class NoCommit:
    kind: Literal["no_commit"]
    head: str


@dataclass(frozen=True)
class NotStarted:
    kind: Literal["not_started"]


@dataclass(frozen=True)
class GitFailed:
    kind: Literal["git_failed"]
    error: str


FinishState = Committed | Uncommitted | NoCommit | NotStarted | GitFailed


@dataclass(frozen=True)
class GitOut:
    ok: bool
    stdout: str
    stderr: str


def git(wiki: Path, *args: str) -> GitOut:
    try:
        proc = subprocess.run(
            ["git", "-C", str(wiki), *args],
            capture_output=True, text=True, timeout=60.0,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return GitOut(False, "", str(exc))
    return GitOut(proc.returncode == 0, proc.stdout.strip(), proc.stderr.strip())


def identity_args(wiki: Path) -> tuple[str, ...]:
    """git -c options for a commit; empty when the user configured an identity.

    Only a configured user.name and user.email count. git's guess from
    the login and host name is unreliable (it fails on hosts with no
    domain). GIT_AUTHOR_* / GIT_COMMITTER_* in the environment still win
    over these options, as git documents."""
    if git(wiki, "config", "user.name").ok and git(wiki, "config", "user.email").ok:
        return ()
    return ("-c", f"user.name={FALLBACK_NAME}", "-c", f"user.email={FALLBACK_EMAIL}")


def head(wiki: Path) -> str:
    """Current commit, or "" for a repo with no commits yet."""
    out = git(wiki, "rev-parse", "--verify", "-q", "HEAD")
    return out.stdout if out.ok else ""


def _fingerprint(wiki: Path, rel: str) -> str:
    try:
        st = (wiki / rel).stat()
    except OSError:
        return "gone"
    return f"{st.st_size}:{st.st_mtime_ns}"


def dirty_paths(wiki: Path) -> dict[str, str] | None:
    """Wiki paths git reports as changed or new, each with a size and
    modification-time fingerprint ("gone" for a deleted one). None when
    git cannot say."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(wiki), "status", "--porcelain", "-z", "--untracked-files=all"],
            capture_output=True, text=True, timeout=60.0, encoding="utf-8", errors="surrogateescape",
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    # Not stripped: an entry begins with a status code that may be a space.
    entries = proc.stdout.split("\0") if proc.stdout else []
    paths: dict[str, str] = {}
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        if entry[0] in "RC":
            i += 1   # the original path of a rename or copy follows
        rel = entry[3:]
        paths[rel] = _fingerprint(wiki, rel)
    return paths


def record_start(workspace: Path) -> str:
    """Store the wiki HEAD at wave start, and which paths were already
    changed then, so the wave's commit leaves them alone (temp file +
    rename, so a crash never leaves a half-written start record)."""
    wiki = workspace / "wiki"
    start = head(wiki)
    outside = dirty_paths(wiki)
    path = workspace / START_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    record: dict[str, Any] = {"head": start}
    if outside is not None:
        record["outside"] = outside
    tmp.write_text(json.dumps(record), encoding="utf-8")
    os.replace(tmp, path)
    return start


def untouched_outside(workspace: Path, dirty: dict[str, str] | None = None) -> set[str]:
    """Paths that were already changed when the wave started and are
    still exactly as they were: changes made outside the wave, which its
    commit does not include. Empty when the start record has no list."""
    try:
        raw = json.loads((workspace / START_FILE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    before = raw.get("outside") if isinstance(raw, dict) else None
    if not isinstance(before, dict):
        return set()
    now = dirty if dirty is not None else dirty_paths(workspace / "wiki")
    if now is None:
        return set()
    return {p for p, fp in now.items() if before.get(p) == fp}


def read_start(workspace: Path) -> str | None:
    """Trust boundary: the start file is on disk and may be damaged."""
    try:
        raw = json.loads((workspace / START_FILE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    value = raw.get("head") if isinstance(raw, dict) else None
    return value if isinstance(value, str) else None


def check_finish(workspace: Path) -> FinishState:
    wiki = workspace / "wiki"
    start = read_start(workspace)
    if start is None:
        return NotStarted(kind="not_started")
    now_dirty = dirty_paths(wiki)
    if now_dirty is None:
        status = git(wiki, "status", "--porcelain", "--untracked-files=all")
        return GitFailed(kind="git_failed", error=status.stderr[:400])
    outside = untouched_outside(workspace, now_dirty)
    dirty = tuple(p for p in now_dirty if p not in outside)
    if dirty:
        return Uncommitted(kind="uncommitted", files=dirty[:20])
    now = head(wiki)
    if not now or now == start:
        return NoCommit(kind="no_commit", head=now)
    span = f"{start}..{now}" if start else now
    count = git(wiki, "rev-list", "--count", span)
    if not count.ok:
        return GitFailed(kind="git_failed", error=count.stderr[:400])
    return Committed(kind="committed", start=start, head=now, commits=int(count.stdout or 0))


def finish_tool(workspace: Path, _payload: dict[str, Any]) -> dict[str, Any]:
    """ce_wave_finish: ok only when the wave left a commit and a clean tree."""
    match check_finish(workspace):
        case Committed(commits=commits, head=now):
            return {"ok": True, "committed": True, "commits": commits, "head": now,
                    "note": "Wave committed. Report the pages you changed."}
        case Uncommitted(files=files):
            return {"ok": False, "committed": False, "uncommitted": list(files),
                    "error": "wiki has uncommitted changes. Run ce_scrub_check, then "
                             "ce_wiki_commit, then ce_wave_finish again."}
        case NoCommit():
            return {"ok": False, "committed": False,
                    "error": "no wiki commit since ce_wave_prime. Write a page with "
                             "ce_score_diff, then ce_wiki_commit. Do not report a commit."}
        case NotStarted():
            return {"ok": False, "committed": False,
                    "error": "no wave start on record. Call ce_wave_prime first."}
        case GitFailed(error=error):
            return {"ok": False, "committed": False, "error": "git failed: " + error}
