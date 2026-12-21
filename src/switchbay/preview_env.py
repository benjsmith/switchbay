"""Scrubbed preview-server environment and workspace path checks."""

from __future__ import annotations

import os
import re
import socket
from collections.abc import Mapping, Sequence
from pathlib import Path

from .preview_types import PreviewSupervisorError

PORT_ALLOC_ATTEMPTS = 16
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_IS_WINDOWS = os.name == "nt"

# Keys copied from the daemon environment. Everything else is dropped so
# API keys and subscription tokens cannot leak into a preview server.
_POSIX_ENV_ALLOWLIST = ("PATH", "HOME", "LANG", "TERM")
_WINDOWS_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "LANG",
    "TERM",
    "SYSTEMROOT",
    "COMSPEC",
    "PATHEXT",
    "USERPROFILE",
    "TEMP",
    "TMP",
)

SUPERVISOR_ENV_KEYS = ("PORT", "SWITCHBAY_PREVIEW_BASE_PATH")


def allocate_loopback_port() -> int:
    """Pick a free ``127.0.0.1`` port by binding ephemeral ``:0``, then re-check."""
    last_error: OSError | None = None
    for _ in range(PORT_ALLOC_ATTEMPTS):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        finally:
            sock.close()
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.bind(("127.0.0.1", port))
            return port
        except OSError as exc:
            last_error = exc
        finally:
            probe.close()
    raise PreviewSupervisorError(
        f"could not allocate a free loopback port: {last_error}"
    )


def substitute_argv(argv: Sequence[str], *, port: int, base_path: str) -> list[str]:
    """Replace ``{port}`` and ``{base_path}`` in each argv element."""
    port_s = str(port)
    return [
        part.replace("{port}", port_s).replace("{base_path}", base_path)
        for part in argv
    ]


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a simple ``.env`` file: ``KEY=VALUE``, optional quotes, ``#`` comments."""
    parsed: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PreviewSupervisorError(f"could not read env file {path}: {exc}") from exc
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not _ENV_KEY_RE.match(key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        parsed[key] = value
    return parsed


def contained_path(workspace: Path, raw: str) -> Path:
    """Resolve ``raw`` strictly inside ``workspace``."""
    if not raw or "\x00" in raw:
        raise PreviewSupervisorError("path is empty or contains NUL")
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = workspace / candidate
    try:
        resolved = candidate.expanduser().resolve()
        root = workspace.expanduser().resolve()
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise PreviewSupervisorError(
            f"path {raw!r} must stay inside the workspace"
        ) from exc
    return resolved


def build_scrubbed_env(
    *,
    port: int,
    base_path: str,
    workspace: Path,
    env_files: Sequence[str] = (),
    extra_env: Mapping[str, str] | None = None,
    source: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a child environment that never inherits daemon secrets.

    Allow-listed OS keys, then ``env_files``, then explicit ``extra_env``.
    ``PORT`` and ``SWITCHBAY_PREVIEW_BASE_PATH`` are applied last so a
    workspace env file cannot redirect the supervisor's port or base path.
    """
    src = source if source is not None else os.environ
    allow = _WINDOWS_ENV_ALLOWLIST if _IS_WINDOWS else _POSIX_ENV_ALLOWLIST
    env: dict[str, str] = {}
    for key in allow:
        value = src.get(key)
        if value:
            env[key] = value
    if _IS_WINDOWS and "HOME" not in env:
        profile = src.get("USERPROFILE")
        if profile:
            env["HOME"] = profile
    for rel in env_files:
        path = contained_path(workspace, rel)
        if not path.is_file():
            raise PreviewSupervisorError(f"env file not found: {rel}")
        env.update(parse_env_file(path))
    if extra_env:
        for key, value in extra_env.items():
            env[str(key)] = str(value)
    env["PORT"] = str(port)
    env["SWITCHBAY_PREVIEW_BASE_PATH"] = base_path
    return env
