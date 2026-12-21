"""Capped per-server preview logs."""

from __future__ import annotations

from pathlib import Path

from . import statedir
from .preview_types import (
    DEFAULT_LOG_BACKUP_COUNT,
    DEFAULT_LOG_MAX_BYTES,
    DEFAULT_LOG_TAIL_LINES,
)


def preview_log_path(workspace: Path | str, server_id: str) -> Path:
    """Per-server log under the workspace machine-local state dir."""
    return (
        statedir.workspace_state_dir(Path(workspace))
        / "preview"
        / f"{server_id}.log"
    )


class RotatingLog:
    """Append-only log capped at ``max_bytes``, keeping one ``.log.1`` backup."""

    def __init__(
        self,
        path: Path,
        *,
        max_bytes: int = DEFAULT_LOG_MAX_BYTES,
        backup_count: int = DEFAULT_LOG_BACKUP_COUNT,
    ) -> None:
        self.path = Path(path)
        self.max_bytes = max(1, int(max_bytes))
        self.backup_count = max(0, int(backup_count))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fp = self.path.open("ab")
        try:
            self._size = self.path.stat().st_size
        except OSError:
            self._size = 0

    def write(self, data: bytes) -> None:
        if not data:
            return
        if self._size > 0 and self._size + len(data) > self.max_bytes:
            self._rotate()
        self._fp.write(data)
        self._fp.flush()
        self._size += len(data)

    def close(self) -> None:
        try:
            self._fp.flush()
        except OSError:
            pass
        try:
            self._fp.close()
        except OSError:
            pass

    def _rotate(self) -> None:
        try:
            self._fp.flush()
            self._fp.close()
        except OSError:
            pass
        backup = self.path.with_name(self.path.name + ".1")
        if self.backup_count >= 1:
            try:
                if backup.exists():
                    backup.unlink()
            except OSError:
                pass
            try:
                if self.path.exists():
                    self.path.replace(backup)
            except OSError:
                pass
        else:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass
        self._fp = self.path.open("ab")
        self._size = 0


def read_log_tail(
    workspace: Path | str,
    server_id: str,
    lines: int = DEFAULT_LOG_TAIL_LINES,
) -> str:
    """Return the last ``lines`` of a server log, including the rotated backup."""
    path = preview_log_path(workspace, server_id)
    backup = path.with_name(path.name + ".1")
    chunks: list[str] = []
    for candidate in (backup, path):
        if not candidate.is_file():
            continue
        try:
            chunks.append(candidate.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    if not chunks:
        return ""
    text = "".join(chunks)
    if lines <= 0:
        return text
    split = text.splitlines()
    tail = split[-lines:]
    joined = "\n".join(tail)
    if text.endswith("\n") and joined:
        joined += "\n"
    return joined
