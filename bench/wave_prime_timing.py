"""Time ce_wave_prime on a large wiki. Run by hand; it is not part of CI.

    python bench/wave_prime_timing.py WORKSPACE [--limit-seconds 30]

WORKSPACE is a workspace directory with a wiki/ folder in it, for example a
copy of a 27,000-page wiki. Use a copy: ce_wave_prime writes
.curator/.wave-start.json, a guard snapshot and a score cache there. The
curiosity-engine scripts come from the usual place (SWITCHBAY_CE_ROOT, or
an installed skill).

Prints how long each step of a wave start takes, then the whole
ce_wave_prime call with the size of its result and of the brief in it, and
exits 1 when the call fails or runs past the limit.
The score cache is removed first, so the time is that of a first wave.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from switchbay import ce_host, ce_tools  # noqa: E402


def timed(label: str, call: Callable[[], Any]) -> Any:
    start = time.monotonic()
    result = call()
    print(f"{label:14} {time.monotonic() - start:7.1f} s", flush=True)
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("workspace", type=Path)
    ap.add_argument("--limit-seconds", type=float, default=30.0)
    args = ap.parse_args(argv)
    ws: Path = args.workspace.resolve()
    if not (ws / "wiki").is_dir():
        print(f"{ws} has no wiki/ folder", file=sys.stderr)
        return 2
    (ws / ".curator" / ".score_cache.json").unlink(missing_ok=True)

    timed("scan all", lambda: ce_tools._ce_scan(ws, {"verb": "all"}))
    timed("epoch summary", lambda: ce_tools._ce_epoch_summary(ws, {}))
    (ws / ".curator" / ".score_cache.json").unlink(missing_ok=True)
    start = time.monotonic()
    result = ce_host.wave_prime(ws, {})
    elapsed = time.monotonic() - start
    print(f"{'ce_wave_prime':14} {elapsed:7.1f} s  ok={result.get('ok')} mode={result.get('mode')!r}")
    brief = result.get("brief")
    print(f"result {len(json.dumps(result))} chars, brief {len(json.dumps(brief)) if brief else 0} chars")
    if not result.get("ok"):
        print(f"ce_wave_prime failed: {result.get('reason') or result.get('planner')}", file=sys.stderr)
        return 1
    if elapsed > args.limit_seconds:
        print(f"over the {args.limit_seconds:.0f} s limit", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
