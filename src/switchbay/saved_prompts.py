"""Saved rail prompts stored as one JSONL file.

`/prompts <section> <name>` looks up a record and sends its prompt
as a normal chat turn. Settings "more info" links use the `help`
section. This is separate from skills and from `.md` slash commands.

File: ``<config_dir>/prompts.jsonl`` (``~/.config/switchbay/prompts.jsonl``
on Linux and macOS). The Editor opens it through ``/api/prompts/file``.

JSONL has no comments, so a line whose first non-space character is
``#`` is ignored, as is a blank line. The seeded file uses those lines
to show the record shape and a custom-section example.

Each record is one JSON object:

    {"section": "help", "name": "sharing", "prompt": "…"}

Optional ``description`` is shown in autocomplete. Named variables
are written ``{PROJECT}``. ``{VERSION}``, ``{DOCS_TAG}``,
``{DOCS_BASE}``, and ``{DOCS_BLOB}`` are filled from the installed
Switch Bay version and are not asked of the user.

A variable list on the command is square brackets:
``/prompts deck latest [alpha,2026-Q3,2026-Q4]``.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from . import __version__, atomicio
from .workspaces import config_dir

log = logging.getLogger("switchbay.saved_prompts")

EDITOR_PATH = "switchbay-config/prompts.jsonl"
GITHUB_REPO = "benjsmith/switchbay"

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_VAR_RE = re.compile(r"\{([A-Z][A-Z0-9_]*)\}")
_RESERVED = ("VERSION", "DOCS_TAG", "DOCS_BASE", "DOCS_BLOB")
_LIST_RE = re.compile(
    r"^(?P<section>\S+)(?:\s+(?P<name>\S+))?(?:\s+(?P<values>\[[^\]]*\]))?\s*$"
)

# Settings groups that get a more-info prompt. Names match the
# Settings jump labels, lowercased.
HELP_SECTIONS = ("models", "voice", "agents", "workspace", "sharing")


def prompts_path() -> Path:
    return config_dir() / "prompts.jsonl"


def docs_tag(version: str | None = None) -> str:
    raw = (version or __version__).strip()
    if raw.lower().startswith("v"):
        return raw
    return "v" + raw


def docs_vars(version: str | None = None) -> dict[str, str]:
    ver = (version or __version__).strip().lstrip("vV")
    tag = docs_tag(ver)
    return {
        "VERSION": ver,
        "DOCS_TAG": tag,
        "DOCS_BASE": f"https://raw.githubusercontent.com/{GITHUB_REPO}/{tag}",
        "DOCS_BLOB": f"https://github.com/{GITHUB_REPO}/blob/{tag}",
    }


def required_vars(prompt: str) -> list[str]:
    """Named placeholders the user must fill, in first-seen order."""
    seen: list[str] = []
    for name in _VAR_RE.findall(prompt):
        if name in _RESERVED or name in seen:
            continue
        seen.append(name)
    return seen


def default_text() -> str:
    """Seed file: help prompts, then a commented custom-section pattern."""
    docs = (
        "Read the Switch Bay documentation for installed version {VERSION} "
        "from the GitHub repo benjsmith/switchbay at tag {DOCS_TAG}. "
        "Fetch {DOCS_BASE}/docs/DOCFILE "
        "(page: {DOCS_BLOB}/docs/DOCFILE). "
        "If that tag is not on GitHub, use the same path on the main branch. "
        "Explain only what that documentation says for this version. "
        "Keep the answer short."
    )

    def help_prompt(topic: str, doc: str, extra: str) -> str:
        return (
            f"Explain Settings → {topic} in Switch Bay. {extra} "
            + docs.replace("DOCFILE", doc)
        )

    records = [
        {
            "section": "help",
            "name": "models",
            "description": "Models, providers, and the model ladder",
            "prompt": help_prompt(
                "Models",
                "providers.md",
                "Cover hosted APIs, subscription CLIs, local models, and task models.",
            ),
        },
        {
            "section": "help",
            "name": "voice",
            "description": "Voice chat, dictation, and local voice models",
            "prompt": help_prompt(
                "Voice",
                "voice.md",
                "Cover voice chat, dictation, and local voice models.",
            ),
        },
        {
            "section": "help",
            "name": "agents",
            "description": "Agents, tools, permissions, and Auto orchestration",
            "prompt": help_prompt(
                "Agents and tools",
                "concepts-and-data-flow.md",
                "Cover agents, tools, permissions, packs, and Auto orchestration. "
                "Also read {DOCS_BASE}/docs/browser.md and {DOCS_BASE}/docs/architecture.md.",
            ),
        },
        {
            "section": "help",
            "name": "workspace",
            "description": "Workspace home, wiki, storage, and health",
            "prompt": help_prompt(
                "Workspace",
                "concepts-and-data-flow.md",
                "Cover the workspace folder, wiki, storage, and wiki health. "
                "Also read {DOCS_BASE}/docs/wiki-health.md.",
            ),
        },
        {
            "section": "help",
            "name": "sharing",
            "description": "Thread sharing, sync server, and history",
            "prompt": help_prompt(
                "Sharing",
                "thread-sharing.md",
                "Cover what sharing allows, what stays on this machine, and how to "
                "enable it: paste a sync server URL on a shared network such as "
                "Tailscale, or run a sync server and share an invite link. "
                "Also cover Settings → History.",
            ),
        },
    ]
    lines = [
        "# Switch Bay saved prompts. One JSON object per line.",
        "# Fields: section, name, prompt. Optional: description.",
        "# Named variables are written in braces, for example {PROJECT}.",
        "# Lines that start with # are comments. Blank lines are ignored.",
        "#",
        "# help is pre-filled for Settings → more info.",
        '# Run one with: /prompts help sharing',
        "",
    ]
    for rec in records:
        lines.append(json.dumps(rec, ensure_ascii=False))
    lines += [
        "",
        "# Custom sections: copy a line like the example below, then edit it.",
        "# Invoke with /prompts <section> <name>",
        "# If the prompt has variables, pass them in square brackets:",
        "#   /prompts deck latest [alpha,2026-Q3,2026-Q4]",
        '# {"section":"deck","name":"latest","description":"Project update deck","prompt":"Create update html deck for project {PROJECT} for the period from {PERIOD_START} to {PERIOD_END}."}',
        "",
    ]
    return "\n".join(lines)


def ensure_file() -> Path:
    """Create the seed file when it is missing. Call off-loop."""
    path = prompts_path()
    if path.is_file():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_text_atomic(path, default_text())
    return path


def read_text() -> str:
    """File contents, or the seed text when the file is not there yet.

    Does not write. GET handlers use this so a read stays a read.
    """
    path = prompts_path()
    try:
        if path.is_file():
            return path.read_text(encoding="utf-8")
    except OSError as exc:
        log.warning("could not read %s: %s", path, exc)
        raise
    return default_text()


def save_text(text: str) -> Path:
    path = prompts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_text_atomic(path, text)
    return path


class ParseResult:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []
        self.errors: list[str] = []


def parse_jsonl(text: str) -> ParseResult:
    """Parse JSONL. Comment lines start with #. Bad lines are reported."""
    result = ParseResult()
    seen: dict[tuple[str, str], int] = {}
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            result.errors.append(f"line {lineno}: malformed JSON ({exc.msg})")
            continue
        if not isinstance(obj, dict):
            result.errors.append(f"line {lineno}: each record must be a JSON object")
            continue
        section = str(obj.get("section") or "").strip().lower()
        name = str(obj.get("name") or "").strip().lower()
        prompt = obj.get("prompt")
        if not _NAME_RE.fullmatch(section) or not _NAME_RE.fullmatch(name):
            result.errors.append(
                f"line {lineno}: section and name must be lowercase letters, digits, _ or -"
            )
            continue
        if not isinstance(prompt, str) or not prompt.strip():
            result.errors.append(f"line {lineno}: prompt must be a non-empty string")
            continue
        key = (section, name)
        if key in seen:
            result.errors.append(
                f"line {lineno}: duplicate prompt {section} {name} "
                f"(first defined on line {seen[key]})"
            )
            continue
        seen[key] = lineno
        description = obj.get("description")
        rec = {
            "section": section,
            "name": name,
            "prompt": prompt,
            "description": description.strip() if isinstance(description, str) else "",
            "vars": required_vars(prompt),
            "line": lineno,
        }
        result.records.append(rec)
    return result


def load() -> ParseResult:
    try:
        text = read_text()
    except OSError as exc:
        result = ParseResult()
        result.errors.append(f"could not read {prompts_path()}: {exc}")
        return result
    return parse_jsonl(text)


def catalogue() -> dict[str, Any]:
    parsed = load()
    sections: dict[str, list[dict[str, Any]]] = {}
    for rec in parsed.records:
        sections.setdefault(rec["section"], []).append({
            "name": rec["name"],
            "description": rec["description"],
            "vars": rec["vars"],
        })
    return {
        "path": str(prompts_path()),
        "editor_path": EDITOR_PATH,
        "sections": [
            {"name": name, "prompts": prompts}
            for name, prompts in sections.items()
        ],
        "errors": parsed.errors,
    }


def parse_args(args: str) -> dict[str, Any]:
    """Parse `/prompts` arguments.

    Returns keys: section, name, values (list or None), error.
    """
    text = (args or "").strip()
    if not text:
        return {
            "section": "",
            "name": "",
            "values": None,
            "error": (
                "Usage: /prompts <section> <name> [value,value,…]  "
                f"Prompts file: {prompts_path()}"
            ),
        }
    match = _LIST_RE.fullmatch(text)
    if not match:
        return {
            "section": "",
            "name": "",
            "values": None,
            "error": (
                "Could not parse /prompts arguments. "
                "Use /prompts <section> <name> and, when needed, "
                "a square-bracket list such as [alpha,2026-Q3,2026-Q4]."
            ),
        }
    section = match.group("section").strip().lower()
    name = (match.group("name") or "").strip().lower()
    raw_values = match.group("values")
    values: list[str] | None = None
    if raw_values is not None:
        inner = raw_values[1:-1].strip()
        values = [] if not inner else [part.strip() for part in inner.split(",")]
        if any(v == "" for v in values):
            return {
                "section": section,
                "name": name,
                "values": values,
                "error": "Variable list has an empty value. Use [alpha,2026-Q3,2026-Q4].",
            }
    if not name:
        return {
            "section": section,
            "name": "",
            "values": values,
            "error": f"Usage: /prompts {section} <name>",
        }
    return {"section": section, "name": name, "values": values, "error": ""}


def _fill(prompt: str, mapping: dict[str, str]) -> str:
    def repl(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in mapping:
            return mapping[key]
        return match.group(0)

    return _VAR_RE.sub(repl, prompt)


def expand(section: str, name: str, values: list[str] | None = None) -> dict[str, Any]:
    """Look up a prompt and fill variables. Does not run the model."""
    parsed = load()
    section = section.strip().lower()
    name = name.strip().lower()
    errors = list(parsed.errors)
    sections = sorted({rec["section"] for rec in parsed.records})
    if section not in sections:
        extra = f" Parse errors: {'; '.join(errors)}" if errors else ""
        known = ", ".join(sections) if sections else "(none)"
        return {
            "ok": False,
            "error": f"Unknown prompts section '{section}'. Known sections: {known}.{extra}",
            "errors": errors,
        }
    rec = next(
        (r for r in parsed.records if r["section"] == section and r["name"] == name),
        None,
    )
    if rec is None:
        names = [r["name"] for r in parsed.records if r["section"] == section]
        extra = f" Parse errors: {'; '.join(errors)}" if errors else ""
        known = ", ".join(names) if names else "(none)"
        return {
            "ok": False,
            "error": (
                f"Unknown prompt '{name}' in section '{section}'. "
                f"Known prompts: {known}.{extra}"
            ),
            "errors": errors,
        }
    needed = list(rec["vars"])
    if needed and values is None:
        return {
            "ok": False,
            "ask": True,
            "section": section,
            "name": name,
            "vars": needed,
            "error": ask_text(needed),
            "errors": errors,
        }
    if not needed and values:
        return {
            "ok": False,
            "error": (
                f"Prompt {section} {name} takes no variables, "
                f"but {len(values)} value(s) were given."
            ),
            "errors": errors,
        }
    if needed and values is not None and len(values) != len(needed):
        listed = ", ".join(needed)
        return {
            "ok": False,
            "error": (
                f"Prompt {section} {name} needs {len(needed)} value(s) "
                f"({listed}), but {len(values)} were given."
            ),
            "errors": errors,
        }
    mapping = docs_vars()
    if needed and values is not None:
        mapping.update(dict(zip(needed, values, strict=True)))
    filled = _fill(rec["prompt"], mapping)
    leftover = required_vars(filled)
    if leftover:
        return {
            "ok": False,
            "error": (
                f"Prompt {section} {name} still has unfilled variables: "
                + ", ".join(leftover)
            ),
            "errors": errors,
        }
    return {
        "ok": True,
        "prompt": filled,
        "section": section,
        "name": name,
        "vars": needed,
        "errors": errors,
    }


def run_slash(args: str) -> dict[str, Any]:
    """Resolve a `/prompts` invocation to a chat prompt or an error."""
    parsed_args = parse_args(args)
    if parsed_args["error"]:
        return {"ok": False, "error": parsed_args["error"]}
    return expand(
        parsed_args["section"],
        parsed_args["name"],
        parsed_args["values"],
    )


def ask_text(names: list[str]) -> str:
    """Question the rail shows when a prompt is missing variables."""
    if not names:
        return "Which values should this prompt use?"
    if len(names) == 1:
        listed = names[0]
    elif len(names) == 2:
        listed = f"{names[0]} and {names[1]}"
    else:
        listed = ", ".join(names[:-1]) + f", and {names[-1]}"
    return (
        f"Which {listed}? Reply with the values in that order, "
        "separated by commas. Send /prompts cancel to stop."
    )


def parse_reply_values(text: str) -> list[str]:
    """Values from a follow-up reply: `[a,b]` or `a,b`."""
    raw = (text or "").strip()
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1].strip()
    if not raw:
        return []
    return [part.strip() for part in raw.split(",")]


def _pending_map(app: Any) -> dict[str, dict[str, Any]]:
    store = app.get("pending_saved_prompts")
    if not isinstance(store, dict):
        store = {}
        app["pending_saved_prompts"] = store
    return store


def set_pending(app: Any, thread_id: str | None, section: str, name: str, names: list[str]) -> None:
    key = str(thread_id or "")
    _pending_map(app)[key] = {
        "section": section,
        "name": name,
        "vars": list(names),
    }


def get_pending(app: Any, thread_id: str | None) -> dict[str, Any] | None:
    rec = _pending_map(app).get(str(thread_id or ""))
    return rec if isinstance(rec, dict) else None


def clear_pending(app: Any, thread_id: str | None) -> None:
    _pending_map(app).pop(str(thread_id or ""), None)
