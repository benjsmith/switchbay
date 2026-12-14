"""A fresh copy of the bundled ml-walkthrough demo, as git ships it,
has no missing-citation findings."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from switchbay import wiki_health as wh

REPO = Path(__file__).resolve().parents[2]
SAMPLE = REPO / "samples" / "ml-walkthrough"


def test_fresh_ml_demo_ships_its_extractions_and_scans_clean(tmp_path):
    if not (REPO / ".git").exists() or not SAMPLE.is_dir():
        pytest.skip("not a git checkout of the repository")
    listed = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "-co", "--exclude-standard", "samples/ml-walkthrough"],
        capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    shipped = [p for p in listed if p]
    assert sum(1 for p in shipped if p.endswith(".extracted.md")) == 25
    ws = tmp_path / "ml-walkthrough"
    for rel in shipped:
        src = REPO / rel
        dst = ws / Path(rel).relative_to("samples/ml-walkthrough")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    _idx, rep = wh.check_workspace(ws)
    missing = [f for f in rep["findings"] if f["kind"] in ("missing_vault_file", "vault_missing")]
    assert missing == []
    # The one real finding: todos.md links an archive year that does not exist yet.
    assert [(f["kind"], f["page"], f["target"]) for f in rep["findings"]] == [
        ("broken_wikilink", "todos.md", "2026"),
    ]
