"""Per-user external IDE launch for a registered workspace.

Switch Bay never opens a built-in code editor. Open Editor hands the
workspace folder to the user's configured IDE via a strict argv or URL
launch: no shell, no command injection, typed errors when the setting
is missing or the binary cannot be found.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

log = logging.getLogger("switchbay.external_editor")

PRESETS = ("cursor", "vscode", "zed", "windsurf", "custom")

_PRESET_COMMAND = {
    "cursor": "cursor",
    "vscode": "code",
    "zed": "zed",
    "windsurf": "windsurf",
}

_PRESET_URL = {
    "cursor": "cursor://file/{path}",
    "vscode": "vscode://file/{path}",
}

ALLOWED_URL_SCHEMES = frozenset({
    "cursor",
    "vscode",
    "vscode-insiders",
    "vscodium",
    "zed",
    "windsurf",
    "sublime",
    "subl",
    "idea",
    "pycharm",
    "webstorm",
    "goland",
    "clion",
    "rider",
    "rubymine",
    "phpstorm",
    "fleet",
    "nova",
    "bbedit",
    "txmt",
})

_SAFE_BIN = re.compile(r"^[A-Za-z0-9._+-]+$")
_UNSAFE_TEMPLATE = re.compile(r"[\n\r\x00;|&$`<>^%!()]")

_REAP_TASKS: set[asyncio.Task[Any]] = set()


class EditorError(Exception):
    """Typed launch/validation failure with an HTTP status."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.message = message
        self.status = status


def empty_config() -> dict[str, Any]:
    return {"preset": None, "command": None, "url": None}


def normalize_config(raw: Any) -> dict[str, Any]:
    """Validate and normalize an ``editor.external`` object.

    ``None`` clears the setting. A JSON object must name a known preset.
    Custom presets need a command and/or URL template. Booleans and
    other non-objects are rejected (no ``bool()`` coercion).
    """
    if raw is None:
        return empty_config()
    if not isinstance(raw, dict):
        raise EditorError("editor.external must be an object or null", 400)
    extra = set(raw) - {"preset", "command", "url"}
    if extra:
        raise EditorError(
            f"unknown editor.external field: {sorted(extra)[0]}", 400,
        )
    preset = raw.get("preset")
    if preset is None:
        if raw.get("command") not in (None, "") or raw.get("url") not in (None, ""):
            raise EditorError("editor.external.preset is required", 400)
        return empty_config()
    if not isinstance(preset, str):
        raise EditorError("editor.external.preset must be a string", 400)
    preset = preset.strip().lower()
    if preset not in PRESETS:
        raise EditorError(
            "editor.external.preset must be cursor, vscode, zed, windsurf, or custom",
            400,
        )
    command = raw.get("command")
    url = raw.get("url")
    if command is not None and not isinstance(command, str):
        raise EditorError("editor.external.command must be a string or null", 400)
    if url is not None and not isinstance(url, str):
        raise EditorError("editor.external.url must be a string or null", 400)
    command_s = command.strip() if isinstance(command, str) else ""
    url_s = url.strip() if isinstance(url, str) else ""
    if preset == "custom":
        if not command_s and not url_s:
            raise EditorError(
                "custom editor.external needs a command or URL template", 400,
            )
        if command_s:
            _parse_command_template(command_s)
        if url_s:
            _validate_url_template(url_s)
    else:
        if command_s or url_s:
            raise EditorError(
                "command and url are only used with the custom preset", 400,
            )
    return {
        "preset": preset,
        "command": command_s or None,
        "url": url_s or None,
    }


def is_configured(cfg: dict[str, Any] | None) -> bool:
    if not isinstance(cfg, dict):
        return False
    preset = cfg.get("preset")
    return isinstance(preset, str) and preset in PRESETS


def _is_absolute_binary(binary: str) -> bool:
    if os.name == "nt":
        # Drive-relative paths like C:foo are not absolute.
        if len(binary) >= 3 and binary[0].isalpha() and binary[1] == ":" and binary[2] in "\\/":
            return True
        return binary.startswith("\\\\")
    return Path(binary).is_absolute()


def _parse_command_template(template: str) -> list[str]:
    if not template or _UNSAFE_TEMPLATE.search(template):
        raise EditorError("editor command template is not a safe argv string", 400)
    try:
        parts = shlex.split(template, posix=os.name != "nt")
    except ValueError as exc:
        raise EditorError(f"editor command template is invalid: {exc}", 400) from exc
    if not parts:
        raise EditorError("editor command template is empty", 400)
    binary = parts[0]
    if _is_absolute_binary(binary):
        path = Path(binary)
        if ".." in path.parts:
            raise EditorError("editor command path must not contain '..'", 400)
    elif not _SAFE_BIN.match(binary):
        raise EditorError("editor command must start with a simple executable name", 400)
    for part in parts:
        if "\x00" in part:
            raise EditorError("editor command template is not a safe argv string", 400)
    return parts


def _validate_url_template(template: str) -> None:
    if not template or _UNSAFE_TEMPLATE.search(template.replace("{path}", "")):
        raise EditorError("editor URL template is not safe", 400)
    if "{path}" not in template:
        raise EditorError("editor URL template must include {path}", 400)
    parsed = urlparse(template.replace("{path}", "workspace"))
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_URL_SCHEMES:
        raise EditorError(
            "editor URL template scheme must be an allowed IDE scheme", 400,
        )


def _fill_argv(parts: list[str], workspace: Path) -> list[str]:
    target = str(workspace)
    filled: list[str] = []
    saw_path = False
    for part in parts:
        if "{path}" in part:
            filled.append(part.replace("{path}", target))
            saw_path = True
        else:
            filled.append(part)
    if not saw_path:
        filled.append(target)
    return filled


def _fill_url(template: str, workspace: Path) -> str:
    encoded = quote(str(workspace), safe="/:")
    return template.replace("{path}", encoded)


def _resolve_binary(binary: str) -> str | None:
    """Resolve a command name or absolute path. Never consult cwd for a bare name."""
    if _is_absolute_binary(binary):
        path = Path(binary)
        return str(path) if path.is_file() else None
    return shutil.which(binary)


def resolve_launch(cfg: dict[str, Any], workspace: Path) -> tuple[str, list[str] | str]:
    """Return ``("argv", [...])`` or ``("url", url)`` for this config."""
    if not is_configured(cfg):
        raise EditorError("external editor is not configured", 409)
    preset = str(cfg.get("preset"))
    if preset == "custom":
        command = cfg.get("command")
        url = cfg.get("url")
        if isinstance(command, str) and command.strip():
            argv = _fill_argv(_parse_command_template(command.strip()), workspace)
            binary = argv[0]
            resolved = _resolve_binary(binary)
            if not resolved:
                raise EditorError(f"editor binary not found: {binary}", 404)
            argv[0] = resolved
            return "argv", argv
        if isinstance(url, str) and url.strip():
            _validate_url_template(url.strip())
            return "url", _fill_url(url.strip(), workspace)
        raise EditorError("custom editor.external needs a command or URL template", 400)

    binary_name = _PRESET_COMMAND[preset]
    resolved = shutil.which(binary_name)
    if resolved:
        return "argv", [resolved, str(workspace)]
    url_tmpl = _PRESET_URL.get(preset)
    if url_tmpl:
        return "url", _fill_url(url_tmpl, workspace)
    raise EditorError(f"editor binary not found: {binary_name}", 404)


def _url_opener_argv(url: str) -> list[str]:
    if sys.platform == "darwin":
        return ["open", url]
    opener = shutil.which("xdg-open")
    if not opener:
        raise EditorError("no URL opener found (xdg-open)", 404)
    return [opener, url]


def _track_reap(task: asyncio.Task[Any]) -> None:
    _REAP_TASKS.add(task)

    def _done(done: asyncio.Task[Any]) -> None:
        _REAP_TASKS.discard(done)
        if done.cancelled():
            log.warning("editor reap task was cancelled")
            return
        exc = done.exception()
        if exc is not None:
            log.error("editor reap failed: %s", exc, exc_info=exc)

    task.add_done_callback(_done)


async def _reap_proc(proc: asyncio.subprocess.Process) -> None:
    code = await proc.wait()
    if code not in (0, None):
        log.warning("external editor exited with status %s", code)


async def launch(cfg: dict[str, Any], workspace: Path) -> dict[str, Any]:
    """Launch the configured editor without blocking the event loop."""
    kind, payload = resolve_launch(cfg, workspace)
    if kind == "url" and sys.platform == "win32":
        url = str(payload)
        startfile = getattr(os, "startfile", None)
        if startfile is None:
            raise EditorError("os.startfile is unavailable", 400)
        try:
            await asyncio.to_thread(startfile, url)
        except OSError as exc:
            raise EditorError(f"could not launch editor: {exc}", 400) from exc
        return {
            "ok": True,
            "preset": cfg.get("preset"),
            "method": kind,
            "pid": None,
        }

    if kind == "argv":
        argv = list(payload)  # type: ignore[arg-type]
    else:
        argv = _url_opener_argv(str(payload))
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise EditorError(f"editor binary not found: {argv[0]}", 404) from exc
    except OSError as exc:
        raise EditorError(f"could not launch editor: {exc}", 400) from exc

    _track_reap(asyncio.create_task(_reap_proc(proc)))
    return {
        "ok": True,
        "preset": cfg.get("preset"),
        "method": kind,
        "pid": proc.pid,
    }
