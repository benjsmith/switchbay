"""Preview log path, rotation, and tail helpers."""

from __future__ import annotations

from pathlib import Path

from switchbay import statedir
from switchbay.preview_logs import RotatingLog, preview_log_path, read_log_tail


def test_preview_log_path(tmp_path: Path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    assert preview_log_path(workspace, "web") == (
        statedir.workspace_state_dir(workspace) / "preview" / "web.log"
    )


def test_rotating_log_and_tail(tmp_path: Path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    path = preview_log_path(workspace, "web")
    writer = RotatingLog(path, max_bytes=40, backup_count=1)
    try:
        writer.write(b"a" * 30 + b"\n")
        writer.write(b"b" * 30 + b"\n")
    finally:
        writer.close()
    backup = path.with_name(path.name + ".1")
    assert backup.is_file()
    assert path.is_file()
    tail = read_log_tail(workspace, "web", lines=5)
    assert tail
