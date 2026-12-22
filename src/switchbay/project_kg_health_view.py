"""Disposable Current State view derived from companion pages.

The index can be deleted and rebuilt at any time. Living pages already
hold the current claims; this view lists those claims for agents and the
banner. Page history lives in the companion journal.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from switchbay import atomicio
from switchbay.project_kg_health_journal import read_change_log
from switchbay.project_kg_health_pages import (
    extract_claims,
    is_decision_record,
    list_pages,
    page_rel,
    read_page,
    split_page,
    superseded_pointer,
)
from switchbay.project_kg_health_store import (
    current_state_json_path,
    current_state_md_path,
    ensure_store,
)


def _page_link(rel: str) -> str:
    return f"wiki/{rel}"


def build_current_state(workspace: Path) -> dict[str, Any]:
    pages_out: list[dict[str, Any]] = []
    for path in list_pages(workspace):
        rel = page_rel(path, workspace)
        text = path.read_text(encoding="utf-8")
        parsed = split_page(text, rel=rel)
        claims = extract_claims(parsed.original)
        history = read_change_log(workspace, rel)
        pointer = superseded_pointer(text) if is_decision_record(rel, text) else ""
        pages_out.append({
            "page": rel,
            "link": _page_link(rel),
            "errata_count": len(parsed.blocks),
            "change_count": len(history),
            "claims": [
                {
                    "claim": claim,
                    "statement": (
                        f"{claim} (Superseded by [[{pointer}]])" if pointer else claim
                    ),
                    "page": _page_link(rel),
                    "errata": f"Superseded by [[{pointer}]]" if pointer else "",
                }
                for claim in claims
            ],
        })
    pages_out.sort(key=lambda row: row["page"])
    return {"pages": pages_out}


def render_current_state_md(state: dict[str, Any]) -> str:
    lines = ["# Current State", ""]
    for page in state.get("pages") or []:
        lines.append(f"## {page['page']}")
        lines.append("")
        for claim in page.get("claims") or []:
            src = claim.get("page")
            lines.append(f"- {claim['statement']} ({src})")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def rebuild_current_state(workspace: Path) -> dict[str, Any]:
    ensure_store(workspace)
    state = build_current_state(workspace)
    atomicio.write_json_atomic(current_state_json_path(workspace), state)
    atomicio.write_text_atomic(current_state_md_path(workspace), render_current_state_md(state))
    return state


def delete_current_state(workspace: Path) -> None:
    for path in (current_state_json_path(workspace), current_state_md_path(workspace)):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def read_current_state_for_agents(workspace: Path) -> dict[str, Any]:
    """Agents answering current-project questions read this view first."""
    path = current_state_json_path(workspace)
    if not path.is_file():
        return build_current_state(workspace)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return build_current_state(workspace)
    return raw if isinstance(raw, dict) else build_current_state(workspace)


def read_page_for_audit(workspace: Path, page: str) -> dict[str, Any]:
    """Replay/audit: current page text plus journal history."""
    parsed = read_page(workspace, page)
    if parsed is None:
        return {"error": f"no companion page matching {page!r}"}
    history = read_change_log(workspace, parsed.rel)
    return {
        "page": parsed.rel,
        "original": parsed.original,
        "history": history,
        "errata": [
            {
                "index": block.index,
                "date": block.date,
                "meta": block.meta,
                "superseded": block.superseded,
                "current": block.current,
                "anchor": block.anchor,
                "provenance": block.provenance,
            }
            for block in parsed.blocks
        ],
        "text": parsed.full_bytes.decode("utf-8"),
    }


def page_current_state(workspace: Path, page: str) -> dict[str, Any]:
    parsed = read_page(workspace, page)
    if parsed is None:
        return {
            "companion": False,
            "page": page,
            "errata_count": 0,
            "change_count": 0,
            "collapsed_default": True,
            "claims": [],
        }
    state = read_current_state_for_agents(workspace)
    row = next((p for p in state.get("pages") or [] if p.get("page") == parsed.rel), None)
    leftover = len(parsed.blocks)
    changes = len(read_change_log(workspace, parsed.rel))
    claims = (row or {}).get("claims")
    if not claims:
        text = parsed.full_bytes.decode("utf-8")
        pointer = superseded_pointer(text) if is_decision_record(parsed.rel, text) else ""
        claims = [
            {
                "claim": claim,
                "statement": (
                    f"{claim} (Superseded by [[{pointer}]])" if pointer else claim
                ),
                "page": _page_link(parsed.rel),
                "errata": f"Superseded by [[{pointer}]]" if pointer else "",
            }
            for claim in extract_claims(parsed.original)
        ]
    return {
        "companion": True,
        "page": parsed.rel,
        "errata_count": leftover,
        "change_count": changes,
        "collapsed_default": leftover == 0 and changes == 0,
        "claims": claims,
    }
