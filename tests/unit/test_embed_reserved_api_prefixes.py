"""Every daemon /api route must stay on Switch Bay while Graph is mounted.

Graph installs a fetch shim that remaps unreserved /api/* calls onto
/embed/ce. A daemon route missing from SWITCHBAY_API_RESERVED_PREFIXES
then 404s. This test reads the reserved list from embedMount.ts and
checks it against the live daemon.build_app router.
"""

from __future__ import annotations

import re
from pathlib import Path

from switchbay import daemon

# Routes that intentionally belong to Curiosity Engine and should be
# remapped onto /embed/ce. Empty: every current daemon /api route is
# owned by Switch Bay.
CE_OWNED_API_ROUTES: frozenset[str] = frozenset()

_RESERVED_BLOCK = re.compile(
    r"export const SWITCHBAY_API_RESERVED_PREFIXES = \[(.*?)\] as const;",
    re.S,
)
_PREFIX = re.compile(r'"(/api/[^"]+)"')


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _reserved_prefixes() -> list[str]:
    text = (_repo_root() / "frontend" / "src" / "widgets" / "embed" / "embedMount.ts").read_text(
        encoding="utf-8",
    )
    match = _RESERVED_BLOCK.search(text)
    assert match, "SWITCHBAY_API_RESERVED_PREFIXES array not found in embedMount.ts"
    prefixes = _PREFIX.findall(match.group(1))
    assert prefixes, "SWITCHBAY_API_RESERVED_PREFIXES is empty"
    return prefixes


def _covered(path: str, prefixes: list[str]) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for prefix in prefixes)


def test_every_daemon_api_route_is_reserved_for_the_embed_shim(tmp_path):
    (tmp_path / "wiki").mkdir()
    app = daemon.build_app(tmp_path)
    prefixes = _reserved_prefixes()
    uncovered: list[str] = []
    seen: set[str] = set()
    for route in app.router.routes():
        resource = getattr(route, "resource", None)
        canonical = getattr(resource, "canonical", None)
        if not canonical or not str(canonical).startswith("/api/"):
            continue
        path = str(canonical)
        if path in seen:
            continue
        seen.add(path)
        if path in CE_OWNED_API_ROUTES:
            continue
        if not _covered(path, prefixes):
            uncovered.append(path)
    assert uncovered == [], (
        "daemon /api routes missing from SWITCHBAY_API_RESERVED_PREFIXES: "
        + ", ".join(uncovered)
    )
