"""A pinned snapshot copies the files of the remote tree and nothing else.

A git remote can commit a symlink, and a directory mounted from disk can
hold one. Copying through it would pull a file from outside the mounted
tree (an SSH key, a token file) into the snapshot, where search and page
reads then return it. Links are never followed and never copied.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from switchbay.federation import snapshot
from switchbay.federation.mounts import Mount

SECRET = "TOP-SECRET-KEY-MATERIAL"


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    out = tmp_path / "outside"
    (out / "private").mkdir(parents=True)
    (out / "id_rsa").write_text(SECRET)
    (out / "private" / "notes.md").write_text(f"# Notes\n{SECRET}\n")
    return out


def _mount(url: Path | str, **kw) -> Mount:
    return Mount(
        id="pub", graph_id="ceg://git/example/standard", kind="snapshot",
        url=str(url), **kw,
    )


def _tree_text(root: Path) -> str:
    return "\n".join(
        p.read_text(errors="replace") for p in root.rglob("*") if p.is_file()
    )


def _fixture_tree(base: Path) -> Path:
    src = base / "remote"
    (src / "wiki" / "concepts").mkdir(parents=True)
    (src / "wiki" / "concepts" / "standard.md").write_text(
        "---\ntitle: Standard\n---\nFasteners.\n",
    )
    return src


def test_a_file_symlink_is_not_copied(tmp_path, outside):
    src = _fixture_tree(tmp_path)
    (src / "wiki" / "leak.md").symlink_to(outside / "id_rsa")
    snap = snapshot.ensure(tmp_path, _mount(src))
    assert SECRET not in _tree_text(snap.root)
    assert snapshot.read_page(snap, "leak") is None
    assert snapshot.search(snap, SECRET, 10) == []
    assert snapshot.read_page(snap, "concepts/standard") is not None


def test_a_directory_symlink_is_not_followed(tmp_path, outside):
    src = _fixture_tree(tmp_path)
    (src / "wiki" / "linked").symlink_to(outside / "private", target_is_directory=True)
    snap = snapshot.ensure(tmp_path, _mount(src))
    assert SECRET not in _tree_text(snap.root)
    assert not any(p.is_symlink() for p in snap.root.rglob("*"))
    assert snapshot.search(snap, "Notes", 10) == []


def test_a_wiki_folder_that_is_a_symlink_is_refused(tmp_path, outside):
    src = tmp_path / "remote"
    src.mkdir()
    (src / "wiki").symlink_to(outside / "private", target_is_directory=True)
    with pytest.raises(ValueError):
        snapshot.ensure(tmp_path, _mount(src))
    assert SECRET not in _tree_text(tmp_path / "state") if (tmp_path / "state").exists() else True


def test_a_symlink_committed_to_a_git_remote_is_not_copied(tmp_path, outside):
    src = _fixture_tree(tmp_path)
    (src / "wiki" / "leak.md").symlink_to(outside / "id_rsa")
    (src / "wiki" / "linked").symlink_to(outside / "private", target_is_directory=True)
    env = {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
        "HOME": str(tmp_path), "PATH": "/usr/bin:/bin:/usr/local/bin",
    }
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(src), *args], check=True, env=env)
    snap = snapshot.ensure(tmp_path, _mount("file://" + str(src)))
    assert SECRET not in _tree_text(snap.root / "wiki")
    assert not any(p.is_symlink() for p in (snap.root / "wiki").rglob("*"))
    assert snapshot.read_page(snap, "concepts/standard") is not None


def test_the_revision_of_an_untracked_folder_ignores_linked_files(tmp_path, outside):
    src = _fixture_tree(tmp_path)
    (src / "wiki" / "leak.md").symlink_to(outside / "id_rsa")
    first = snapshot._rev_of(src)
    (outside / "id_rsa").write_text(SECRET + "-rotated")
    assert snapshot._rev_of(src) == first


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes need a POSIX system")
def test_special_files_are_skipped(tmp_path):
    src = _fixture_tree(tmp_path)
    os.mkfifo(src / "wiki" / "pipe.md")
    snap = snapshot.ensure(tmp_path, _mount(src))
    assert not (snap.wiki / "pipe.md").exists()
    assert (snap.wiki / "concepts" / "standard.md").is_file()
