"""Tool schemas the Pi pack takes from the Python tool registry.

The Pi pack (kernel/pi_packages/curator/index.ts) describes each tool to
the model. For most tools it keeps its own short, hand-written fields.
Hand-written copies drifted from the tools they describe: save_plot
declared its spec as a string though the tool needs an object, and the
slide schema left out the quote, stats and chart fields a slideshow is
required to use. The tools named in SHARED_TOOLS therefore get their
description and parameters straight from the registry, written once into
shared_schemas.json beside the pack. A unit test fails when that file no
longer matches the registry.

Regenerate after changing one of these tools' schemas:

    python -m switchbay.pi_schemas --write
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

SHARED_TOOLS: tuple[str, ...] = (
    "create_slideshow", "find_wiki_pages", "list_wiki_pages", "save_plot",
)

SCHEMA_FILE = (
    Path(__file__).resolve().parent
    / "kernel" / "pi_packages" / "curator" / "shared_schemas.json"
)


def shared_schemas() -> dict[str, dict[str, Any]]:
    """Description and parameters of each shared tool, from the registry."""
    from . import tools

    out: dict[str, dict[str, Any]] = {}
    for name in SHARED_TOOLS:
        tool = tools.REGISTRY[name]
        out[name] = {
            "description": tool.description,
            "parameters": tool.input_schema,
        }
    return out


def render() -> str:
    return json.dumps(shared_schemas(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--write", action="store_true", help="rewrite shared_schemas.json")
    args = ap.parse_args(argv)
    text = render()
    if args.write:
        SCHEMA_FILE.write_text(text, encoding="utf-8")
        return 0
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
