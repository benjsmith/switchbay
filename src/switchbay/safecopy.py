"""Copy and read trees without following symbolic links.

A directory that came from somewhere else (a git remote, another
workspace) can hold a symlink that points at a file outside it. Copying
through the link would pull that file's content into the copy. These
helpers look at every entry without following links, copy only regular
files and plain directories, and open each file with O_NOFOLLOW so a
link swapped in after the check is refused too.
"""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Collection, Iterator
from pathlib import Path

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)


def walk_files(root: Path, *, skip_names: Collection[str] = ()) -> Iterator[Path]:
    """Yield the regular files under root as paths relative to it.

    Symbolic links (to files or directories), sockets, pipes and devices
    are skipped. A directory is entered only when it is a real
    directory."""
    stack = [Path()]
    while stack:
        rel_dir = stack.pop()
        try:
            entries = sorted(os.scandir(root / rel_dir), key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            if entry.name in skip_names:
                continue
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append(rel_dir / entry.name)
                elif entry.is_file(follow_symlinks=False):
                    yield rel_dir / entry.name
            except OSError:
                continue


def open_regular(path: Path) -> int:
    """Open a regular file for reading, refusing a symlink.

    Returns a file descriptor. Raises OSError when the final path
    component is a link or the target is not a regular file (opening a
    pipe would block)."""
    fd = os.open(path, os.O_RDONLY | _NOFOLLOW | _NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"not a regular file: {path}")
    except BaseException:
        os.close(fd)
        raise
    return fd


def read_regular_bytes(path: Path) -> bytes:
    with os.fdopen(open_regular(path), "rb") as fh:
        return fh.read()


def copy_tree(src: Path, dst: Path, *, skip_names: Collection[str] = ()) -> int:
    """Copy the regular files and directories of src into dst.

    dst is created if needed. Returns the number of files copied. Links
    and special files are left out."""
    dst.mkdir(parents=True, exist_ok=True)
    copied = 0
    for rel in walk_files(src, skip_names=skip_names):
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            source_fd = open_regular(src / rel)
        except OSError:
            continue
        with os.fdopen(source_fd, "rb") as source, open(target, "xb") as out:
            shutil.copyfileobj(source, out)
        try:
            shutil.copystat(src / rel, target, follow_symlinks=False)
        except OSError:
            pass
        copied += 1
    return copied
