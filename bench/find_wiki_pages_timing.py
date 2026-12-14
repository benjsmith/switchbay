"""Time find_wiki_pages on a large wiki. Run by hand; it is not part of CI.

    python bench/find_wiki_pages_timing.py WORKSPACE [--limit-seconds 5]

WORKSPACE is a workspace directory with a wiki/ folder in it, for example a
copy of a 27,000-page wiki. The tool only reads, so the wiki itself is fine
to use.

Runs a frontmatter filter, a labelled-phrase filter, both together, a text
search and a search that matches nothing, each several times, and prints the
total, the pages scanned and the best and slowest time. Exits 1 when a
slowest time passes the limit.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from switchbay import tools  # noqa: E402

CASES: list[tuple[str, dict[str, Any]]] = [
    ("frontmatter field", {"where": {"type": "entity"}}),
    ("labelled phrase", {"where": {"office|location": "Wilmington"}}),
    ("field and phrase", {"where": {"entity_class": "person", "office|location": "Wilmington"}}),
    ("text", {"text": "Wilmington Delaware"}),
    ("no match", {"where": {"office": "no such place"}}),
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("workspace", type=Path)
    ap.add_argument("--limit-seconds", type=float, default=5.0)
    ap.add_argument("--repeat", type=int, default=3)
    args = ap.parse_args(argv)
    slowest = 0.0
    for label, payload in CASES:
        times: list[float] = []
        out: dict[str, Any] = {}
        for _ in range(max(1, args.repeat)):
            start = time.monotonic()
            out = tools._find_wiki_pages(args.workspace, payload)
            times.append(time.monotonic() - start)
        slowest = max(slowest, max(times))
        print(
            f"{label:18} total {out.get('total', '-'):>6}  scanned {out.get('scanned', '-'):>6}  "
            f"best {min(times):5.2f} s  slowest {max(times):5.2f} s",
            flush=True,
        )
    if slowest > args.limit_seconds:
        print(f"slowest call {slowest:.2f} s is over the {args.limit_seconds} s limit")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
