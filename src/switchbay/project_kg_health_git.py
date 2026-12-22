"""Read-only git access for the project KG health pass.

Only allowlisted verbs run. Flags that write files or invoke helpers
are refused. The tracked repo is never modified.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

SHORT_SHA = 7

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
    "config",
})
_BLOCKED_FLAGS = ("--output", "--ext-diff", "--textconv")
_PR_REF = re.compile(r"(?:pull request #|#)(?P<num>\d+)", re.IGNORECASE)


class GitReadError(RuntimeError):
    """A read-only git command failed."""


def git_readonly(repo: Path, *args: str, timeout_s: float = 30.0) -> str:
    """Run one allowlisted read-only git command and return stdout."""
    if not args:
        raise GitReadError("git command missing")
    verb = args[0]
    if verb not in _READ_ONLY_GIT:
        raise GitReadError(f"refusing non-read-only git command: {verb}")
    if verb == "config" and (len(args) < 2 or args[1] != "--get"):
        raise GitReadError("refusing git config write")
    for arg in args[1:]:
        if arg == "--output" or arg.startswith("--output="):
            raise GitReadError("refusing git --output")
        if arg in _BLOCKED_FLAGS:
            raise GitReadError(f"refusing git flag {arg}")
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_PAGER"] = "cat"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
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


def git_diff(repo: Path, start: str, tip: str) -> str:
    return git_readonly(
        repo, "diff", "--no-ext-diff", "--no-textconv", f"{start}..{tip}",
    )


def resolve_branch(repo: Path, configured: str = "") -> str:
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


def commit_exists(repo: Path, sha: str) -> bool:
    if not sha:
        return False
    try:
        git_readonly(repo, "cat-file", "-e", f"{sha}^{{commit}}")
        return True
    except GitReadError:
        return False


def commits_ahead(repo: Path, watermark: str, tip: str) -> int:
    if not watermark or watermark == tip:
        return 0
    out = git_readonly(repo, "rev-list", "--count", f"{watermark}..{tip}").strip()
    return int(out or "0")


def merge_commits_ahead(repo: Path, watermark: str, tip: str) -> int:
    if not watermark or watermark == tip:
        return 0
    out = git_readonly(
        repo, "rev-list", "--count", "--merges", f"{watermark}..{tip}",
    ).strip()
    return int(out or "0")


def last_commit_unix(repo: Path, tip: str) -> float:
    out = git_readonly(repo, "log", "-1", "--format=%ct", tip).strip()
    return float(out or "0")


def short_sha(sha: str) -> str:
    text = (sha or "").strip()
    return text[:SHORT_SHA] if text else ""


def full_sha(repo: Path, maybe_short: str) -> str:
    if not maybe_short:
        return maybe_short
    if len(maybe_short) >= 40:
        return maybe_short
    try:
        return git_readonly(repo, "rev-parse", "--verify", maybe_short).strip()
    except GitReadError:
        return maybe_short


def origin_url(repo: Path) -> str | None:
    try:
        value = git_readonly(repo, "config", "--get", "remote.origin.url").strip()
    except GitReadError:
        return None
    return value or None


def root_commit_sha(repo: Path) -> str | None:
    try:
        out = git_readonly(repo, "rev-list", "--max-parents=0", "HEAD")
    except GitReadError:
        return None
    roots = sorted(line.strip().lower() for line in out.splitlines() if line.strip())
    return roots[0] if roots else None


def repo_provenance(repo: Path, branch: str) -> dict[str, str]:
    try:
        worktree = git_readonly(repo, "rev-parse", "--show-toplevel").strip()
    except GitReadError:
        worktree = str(repo)
    return {"branch": branch, "worktree": worktree}


def find_pr_number(repo: Path, watermark: str, tip: str) -> int | None:
    if not watermark or watermark == tip:
        return None
    try:
        log_text = git_readonly(repo, "log", "--format=%s%n%b", f"{watermark}..{tip}")
    except GitReadError:
        return None
    found: int | None = None
    for match in _PR_REF.finditer(log_text):
        found = int(match.group("num"))
    return found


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
