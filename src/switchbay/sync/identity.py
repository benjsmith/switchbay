"""Per-install signing and key-exchange keys.

The file lives under the machine-local state directory, mode 0600.
Device linking can be added later without moving this file: a second
device would receive a copy of the same seed, or a new member key.
"""

from __future__ import annotations

import json
import os
import socket
import stat
from pathlib import Path

from switchbay import statedir

from .crypto import Identity
from .errors import SyncError

_NAME = "sync-identity.json"


def identity_path() -> Path:
    return statedir.state_root() / "sync" / _NAME


def _tighten(path: Path) -> None:
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def load_or_create(display_name: str | None = None) -> Identity:
    path = identity_path()
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SyncError(f"cannot read the sync identity at {path}") from exc
        if not isinstance(data, dict):
            raise SyncError(f"sync identity at {path} is not a JSON object")
        ident = Identity.from_json(data)
        _tighten(path)
        return ident
    name = (display_name or socket.gethostname() or "this computer").strip()[:80]
    ident = Identity.generate(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, stat.S_IRWXU)
    except OSError:
        pass
    payload = json.dumps(ident.to_json(), indent=2).encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags, stat.S_IRUSR | stat.S_IWUSR)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    _tighten(path)
    return ident
