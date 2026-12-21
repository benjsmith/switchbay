"""Read-only git metadata for a workspace folder.

Reads ``.git/HEAD`` (and a worktree ``gitdir:`` pointer) directly.
Never writes to the repository, never runs git hooks, never invokes
``git status``, and treats a non-git folder as a normal empty result.
"""

from __future__ import annotations

from pathlib import Path


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _looks_like_git_dir(path: Path) -> bool:
    """True when ``path`` has HEAD and either objects/ or a commondir pointer."""
    if not path.is_dir():
        return False
    if not (path / "HEAD").is_file():
        return False
    if (path / "objects").is_dir():
        return True
    return (path / "commondir").is_file()


def git_dir(workspace: Path) -> Path | None:
    """Return the git directory for this folder, or None if it is not a repo."""
    marker = Path(workspace) / ".git"
    if marker.is_dir():
        return marker if _looks_like_git_dir(marker) else None
    if not marker.is_file():
        return None
    text = _read_text(marker)
    if not text:
        return None
    for line in text.splitlines():
        raw = line.strip()
        if not raw.lower().startswith("gitdir:"):
            continue
        target = Path(raw.split(":", 1)[1].strip())
        if not target.is_absolute():
            target = Path(workspace) / target
        try:
            resolved = target.resolve()
        except OSError:
            return None
        # Worktree gitdirs live outside the work tree. Accept them only
        # when they look like a real git directory, not an arbitrary path.
        return resolved if _looks_like_git_dir(resolved) else None
    return None


def _head_file(gitdir: Path) -> Path | None:
    head = gitdir / "HEAD"
    if head.is_file():
        return head
    commondir_file = gitdir / "commondir"
    text = _read_text(commondir_file) if commondir_file.is_file() else None
    if not text:
        return None
    common = Path(text.strip())
    if not common.is_absolute():
        common = gitdir / common
    try:
        resolved = common.resolve()
    except OSError:
        return None
    if not _looks_like_git_dir(resolved) and not (resolved / "HEAD").is_file():
        return None
    head = resolved / "HEAD"
    return head if head.is_file() else None


def current_branch(workspace: Path) -> str | None:
    """Return the current branch name, a short SHA if detached, or None.

    Never writes, never runs hooks, and returns None for a folder that
    is not a git work tree or has no readable HEAD.
    """
    path = Path(workspace)
    if not path.is_dir():
        return None
    gd = git_dir(path)
    if gd is None:
        return None
    head = _head_file(gd)
    if head is None:
        return None
    text = _read_text(head)
    if text is None:
        return None
    value = text.strip()
    if not value:
        return None
    if value.lower().startswith("ref:"):
        ref = value.split(":", 1)[1].strip()
        prefix = "refs/heads/"
        if ref.startswith(prefix):
            name = ref[len(prefix):]
            return name or None
        return ref or None
    # Detached HEAD: show a short object name.
    if all(c in "0123456789abcdefABCDEF" for c in value) and len(value) >= 7:
        return value[:7]
    return None
