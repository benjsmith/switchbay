"""Minimal Makefile parsing for Live Preview script hashing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

MAKEFILES = ("GNUmakefile", "makefile", "Makefile")


def find_makefile(cwd: Path) -> Path | None:
    for name in MAKEFILES:
        path = cwd / name
        if path.is_file():
            return path
    return None


def parse_makefile(text: str) -> dict[str, dict[str, Any]]:
    rules: dict[str, dict[str, Any]] = {}
    current: str | None = None
    recipe_lines: list[str] = []

    def flush() -> None:
        nonlocal current, recipe_lines
        if current is None:
            return
        existing = rules.get(current)
        recipe = "\n".join(recipe_lines)
        if existing:
            existing["recipe"] = (existing["recipe"] + "\n" + recipe).strip("\n")
        else:
            rules[current] = {"prereqs": [], "recipe": recipe}
        current = None
        recipe_lines = []

    for raw_line in text.splitlines():
        if raw_line.startswith("\t") and current is not None:
            recipe_lines.append(raw_line[1:])
            continue
        flush()
        line = raw_line.split("#", 1)[0].rstrip()
        if not line or line.startswith("\t"):
            continue
        if ":" not in line or line.startswith(" ") or "=" in line.split(":", 1)[0]:
            continue
        target, rest = line.split(":", 1)
        target = target.strip()
        if not target or target.startswith("."):
            current = None
            continue
        rules[target] = {"prereqs": [p for p in rest.split() if p], "recipe": ""}
        current = target
        recipe_lines = []
    flush()
    return rules


def default_make_target(rules: dict[str, dict[str, Any]]) -> str | None:
    for name in rules:
        if not name.startswith("."):
            return name
    return None


def is_simple_prereq(name: str) -> bool:
    return bool(name) and "$" not in name and "%" not in name and "/" not in name
