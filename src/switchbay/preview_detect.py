"""Filesystem auto-detect for a Live Preview candidate.

Inspection is read-only: this module never executes package scripts,
never starts a server, and never writes into the workspace.

Priority (first match wins):

  1. ``package.json`` with a ``dev`` script, then a ``preview`` script.
     The package manager comes from the lockfile: ``pnpm-lock.yaml`` →
     pnpm, ``yarn.lock`` → yarn, ``bun.lock`` / ``bun.lockb`` → bun,
     otherwise npm.
  2. ``dist/index.html``, then ``build/index.html`` (static).
  3. Root ``index.html`` (static, ``static_dir="."``).
  4. ``None`` — the UI should prompt for a command.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

PackageManager = Literal["npm", "pnpm", "yarn", "bun"]
DetectKind = Literal["script", "static"]


@dataclass(frozen=True)
class DetectedPreview:
    """A candidate preview setup discovered by filesystem inspection."""

    kind: DetectKind
    id: str
    title: str
    cwd: str
    ready_path: str
    command: tuple[str, ...] | None = None
    static_dir: str | None = None
    package_manager: PackageManager | None = None
    script: str | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": self.kind,
            "id": self.id,
            "title": self.title,
            "cwd": self.cwd,
            "ready_path": self.ready_path,
        }
        if self.command is not None:
            out["command"] = list(self.command)
        if self.static_dir is not None:
            out["static_dir"] = self.static_dir
        if self.package_manager is not None:
            out["package_manager"] = self.package_manager
        if self.script is not None:
            out["script"] = self.script
        return out


def detect_preview_setup(workspace: Path) -> DetectedPreview | None:
    """Return the highest-priority preview candidate, or None."""
    root = Path(workspace)
    scripted = _detect_package_script(root)
    if scripted is not None:
        return scripted
    static = _detect_static(root)
    if static is not None:
        return static
    return None


def package_manager_for(workspace: Path) -> PackageManager:
    """Lockfile → package manager. First match in pnpm, yarn, bun, npm."""
    root = Path(workspace)
    if (root / "pnpm-lock.yaml").is_file():
        return "pnpm"
    if (root / "yarn.lock").is_file():
        return "yarn"
    if (root / "bun.lock").is_file() or (root / "bun.lockb").is_file():
        return "bun"
    return "npm"


def command_for_script(manager: PackageManager, script: str) -> tuple[str, ...]:
    """Exact argv template that runs ``script`` and binds ``{port}``."""
    if manager == "npm":
        return ("npm", "run", script, "--", "--port", "{port}", "--host", "127.0.0.1")
    if manager == "pnpm":
        return ("pnpm", "run", script, "--port", "{port}", "--host", "127.0.0.1")
    if manager == "yarn":
        return ("yarn", "run", script, "--port", "{port}", "--host", "127.0.0.1")
    return ("bun", "run", script, "--port", "{port}", "--host", "127.0.0.1")


def _detect_package_script(root: Path) -> DetectedPreview | None:
    package_path = root / "package.json"
    if not package_path.is_file():
        return None
    try:
        data = json.loads(package_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    scripts = data.get("scripts")
    if not isinstance(scripts, dict):
        return None
    script_name = None
    for candidate in ("dev", "preview"):
        body = scripts.get(candidate)
        if isinstance(body, str) and body.strip():
            script_name = candidate
            break
    if script_name is None:
        return None
    manager = package_manager_for(root)
    title = "Dev server" if script_name == "dev" else "Preview server"
    return DetectedPreview(
        kind="script",
        id=script_name,
        title=title,
        cwd=".",
        ready_path="/",
        command=command_for_script(manager, script_name),
        package_manager=manager,
        script=script_name,
    )


def _detect_static(root: Path) -> DetectedPreview | None:
    if (root / "dist" / "index.html").is_file():
        return DetectedPreview(
            kind="static",
            id="static",
            title="Static preview",
            cwd=".",
            ready_path="/",
            static_dir="dist",
        )
    if (root / "build" / "index.html").is_file():
        return DetectedPreview(
            kind="static",
            id="static",
            title="Static preview",
            cwd=".",
            ready_path="/",
            static_dir="build",
        )
    if (root / "index.html").is_file():
        return DetectedPreview(
            kind="static",
            id="static",
            title="Static preview",
            cwd=".",
            ready_path="/",
            static_dir=".",
        )
    return None
