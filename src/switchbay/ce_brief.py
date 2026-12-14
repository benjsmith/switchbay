"""The brief that ce_wave_prime returns, so a CURATE wave can start reading.

Before this, a wave opened with a run of discovery calls: list the pages of
each type, fetch the epoch summary again, ask for concept candidates. The
brief puts the answers to those in the prime result, in about 5 KB:

- wiki: page total and counts by type (the same numbers list_wiki_pages gives);
- existing: titles of the analyses and concepts already written, so a new
  page does not repeat one;
- hubs: the most linked-to pages, as places to link from or read first;
- candidates (create mode only): vault sources that several pages cite,
  each with the pages that cite it, and wikilink targets that have no page;
- worst_pages: the epoch summary's lowest-scoring pages.

One pass over the wiki builds the first three. Source and table pages are
counted but not kept, so a 26k-page wiki costs one read of each file.

    python -m switchbay.ce_cli --workspace W --tool ce_wave_prime
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, TypedDict

# Page types that are bulk extracts; counted, never listed or linked from.
BULK_TYPES = frozenset({"source", "extracted-table", "summary-table"})
EXISTING_TYPES = ("analysis", "concept")
EXISTING_LIMIT = 25
HUB_TYPES = frozenset({"concept", "entity", "analysis", "project", "note"})
HUB_LIMIT = 8
CANDIDATE_LIMIT = 5
CITING_PAGES_SHOWN = 4
WORST_LIMIT = 5
# Modes whose Phase 2 starts from these two sweeps.
CANDIDATE_MODES = frozenset({"create"})
# "[con] Attention" -> "Attention": the tag repeats the folder name.
_TITLE_TAG = re.compile(r"^\[[a-z-]{2,5}\]\s*")


class PageRef(TypedDict):
    page: str
    title: str


class Hub(PageRef):
    type: str
    inbound: int


class WikiCounts(TypedDict):
    total: int
    by_type: dict[str, int]


class Scan(TypedDict):
    wiki: WikiCounts
    existing: dict[str, list[PageRef]]
    existing_more: dict[str, int]
    hubs: list[Hub]


def scan_wiki(workspace: Path) -> Scan:
    """Count pages by type and collect the titles and link hubs, in one pass."""
    from . import tools

    by_type: dict[str, int] = {}
    kept: dict[str, tuple[str, str, set[str]]] = {}  # rel -> (title, type, link stems)
    stem_to_rel: dict[str, str] = {}
    for rel, path in tools._iter_wiki_pages(workspace):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        title, ptype = tools._page_meta(text)
        key = ptype or "untyped"
        by_type[key] = by_type.get(key, 0) + 1
        # Pages directly under wiki/ (index, notes, todos) are bookkeeping.
        if key in BULK_TYPES or len(Path(rel).parts) < 3:
            continue
        links = {Path(m.strip()).name.casefold() for m in tools._WIKILINK.findall(text)}
        kept[rel] = (_TITLE_TAG.sub("", title or Path(rel).stem), key, links)
        stem_to_rel.setdefault(Path(rel).stem.casefold(), rel)
    inbound: dict[str, int] = {}
    for rel, (_title, _type, links) in kept.items():
        for stem in links:
            target = stem_to_rel.get(stem)
            if target and target != rel:
                inbound[target] = inbound.get(target, 0) + 1
    existing: dict[str, list[PageRef]] = {t: [] for t in EXISTING_TYPES}
    existing_more: dict[str, int] = {}
    for rel, (title, ptype, _links) in kept.items():
        if ptype in existing:
            existing[ptype].append({"page": rel, "title": title})
    for ptype, pages in existing.items():
        if len(pages) > EXISTING_LIMIT:
            existing_more[ptype] = len(pages) - EXISTING_LIMIT
            existing[ptype] = pages[:EXISTING_LIMIT]
    ranked = sorted(
        (rel for rel in inbound if kept[rel][1] in HUB_TYPES),
        key=lambda rel: (-inbound[rel], rel),
    )[:HUB_LIMIT]
    hubs: list[Hub] = [
        {"page": rel, "title": kept[rel][0], "type": kept[rel][1], "inbound": inbound[rel]}
        for rel in ranked
    ]
    return {
        "wiki": {"total": sum(by_type.values()), "by_type": dict(sorted(by_type.items()))},
        "existing": existing,
        "existing_more": existing_more,
        "hubs": hubs,
    }


def _sweep_candidates(workspace: Path, verb: str) -> list[dict[str, Any]] | None:
    """The 'candidates' list of a ce_sweep verb; None when the sweep failed."""
    from . import ce_tools

    out = ce_tools._ce_sweep(workspace, {"verb": verb})
    found = out.get("candidates") if isinstance(out, dict) else None
    return found if isinstance(found, list) else None


def candidates(workspace: Path) -> dict[str, Any]:
    """Create-mode inputs: heavily cited vault sources and unwritten link targets."""
    evidence = _sweep_candidates(workspace, "evidence-candidates")
    concepts = _sweep_candidates(workspace, "concept-candidates")
    out: dict[str, Any] = {}
    if evidence is not None:
        out["evidence"] = [
            {
                "vault_path": str(c.get("vault_path", "")),
                "distinct_citers": c.get("distinct_citers"),
                "citing_pages": list(c.get("citing_pages") or [])[:CITING_PAGES_SHOWN],
            }
            for c in evidence[:CANDIDATE_LIMIT]
            if isinstance(c, dict)
        ]
    if concepts is not None:
        out["unwritten_link_targets"] = [
            {"target": c.get("target"), "inbound": c.get("inbound")}
            for c in concepts[:CANDIDATE_LIMIT]
            if isinstance(c, dict)
        ]
    if evidence is None or concepts is None:
        out["unavailable"] = [
            name for name, got in (("evidence", evidence), ("unwritten_link_targets", concepts))
            if got is None
        ]
    return out


def worst_pages(epoch: Any) -> list[dict[str, Any]]:
    """The epoch summary's worst pages, trimmed to what a curator acts on."""
    rows = epoch.get("worst_5") if isinstance(epoch, dict) else None
    if not isinstance(rows, list):
        return []
    return [
        {"page": r.get("page"), "composite": r.get("composite"), "worst_dim": r.get("worst_dim")}
        for r in rows[:WORST_LIMIT]
        if isinstance(r, dict)
    ]


def build_brief(workspace: Path, mode: str, epoch: Any) -> dict[str, Any]:
    """Everything a wave would otherwise fetch before its first read."""
    brief: dict[str, Any] = dict(scan_wiki(workspace))
    if not brief["existing_more"]:
        del brief["existing_more"]
    if mode in CANDIDATE_MODES:
        brief["candidates"] = candidates(workspace)
    brief["worst_pages"] = worst_pages(epoch)
    return brief
