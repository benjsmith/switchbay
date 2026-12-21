"""Rail agent behaviour on long goals: background reads, a pageable
wiki catalogue, saving reports to the Library, and reopening Reviews."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from switchbay import daemon, library, modestore, reports, tabstore, tools, verbs
from switchbay.agents import rail_default


def _tab_kinds(ws: Path) -> list[str]:
    path = modestore.existing_mode_path(ws)
    assert path is not None
    data = json.loads(path.read_text())
    return [t.get("kind") for t in data["tabs"]]


# ── Reads stay in the background ─────────────────────────────────────


def test_wiki_read_does_not_announce_an_artifact() -> None:
    out = {"page": "wiki/concepts/alpha.md", "title": "Alpha", "content": "x"}
    assert daemon._artifact_for_tool(
        "read_wiki_page", {"page": "concepts/alpha"}, out,
    ) is None
    # CLI providers: the daemon only sees the call, never the output.
    assert daemon._artifact_for_tool(
        "read_wiki_page", {"page": "wiki/concepts/alpha.md"}, None,
    ) is None


def test_writes_still_announce_their_artifact() -> None:
    art = daemon._artifact_for_tool(
        "save_plot", {"name": "p"}, {"ok": True, "id": "p1", "name": "p"},
    )
    assert art is not None
    assert art["value"]["selection"] == {"kind": "plot", "id": "p1", "name": "p"}


# ── Whole-wiki survey ────────────────────────────────────────────────


def _seed_wiki(ws: Path, n_concepts: int, n_entities: int) -> None:
    for kind, n in (("concept", n_concepts), ("entity", n_entities)):
        d = ws / "wiki" / f"{kind}s"
        d.mkdir(parents=True, exist_ok=True)
        for i in range(n):
            (d / f"{kind}-{i:04d}.md").write_text(
                f"---\ntitle: {kind.title()} {i}\ntype: {kind}\n---\nBody.\n",
                encoding="utf-8",
            )


def test_list_wiki_pages_reports_the_whole_wiki_and_pages_through_it(tmp_path: Path) -> None:
    _seed_wiki(tmp_path, n_concepts=380, n_entities=70)
    first = tools.execute("list_wiki_pages", tmp_path, {})
    assert isinstance(first, dict)
    assert first["total"] == 450
    assert first["by_type"] == {"concept": 380, "entity": 70}
    assert first["count"] == len(first["pages"]) < 450
    seen = [p["page"] for p in first["pages"]]
    nxt = first["next_offset"]
    while nxt is not None:
        more = tools.execute("list_wiki_pages", tmp_path, {"offset": nxt})
        assert isinstance(more, dict)
        seen += [p["page"] for p in more["pages"]]
        nxt = more["next_offset"]
    assert len(seen) == len(set(seen)) == 450


def test_list_wiki_pages_batch_fits_the_tool_result_cap(tmp_path: Path) -> None:
    _seed_wiki(tmp_path, n_concepts=450, n_entities=0)
    out = tools.execute("list_wiki_pages", tmp_path, {"limit": 1000})
    capped = daemon._cap_tool_output("list_wiki_pages", out)
    assert capped is out  # a full batch reaches the model as structured JSON


def test_list_wiki_pages_type_filter_keeps_global_counts(tmp_path: Path) -> None:
    _seed_wiki(tmp_path, n_concepts=5, n_entities=3)
    out = tools.execute("list_wiki_pages", tmp_path, {"type": "entity"})
    assert isinstance(out, dict)
    assert out["total"] == 3 and out["next_offset"] is None
    assert out["by_type"] == {"concept": 5, "entity": 3}


# ── Library publishing ───────────────────────────────────────────────


def test_save_report_to_library_lists_it_in_the_library(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(reports, "reports_dir", lambda ws: tmp_path / "state" / "reports")
    made = tools.execute("create_report", tmp_path, {
        "title": "Knowledge base overview", "summary": "One line.",
        "html": "<html><body><h1>Overview</h1></body></html>",
    })
    assert isinstance(made, dict) and made["ok"]
    assert library.list_all(tmp_path)["counts"]["reports"] == 0
    saved = tools.execute("save_report_to_library", tmp_path, {"report_id": made["report_id"]})
    assert isinstance(saved, dict) and saved["ok"]
    assert saved["slug"] == "knowledge-base-overview"
    assert (tmp_path / "reports" / "knowledge-base-overview" / "index.html").is_file()
    listed = library.list_all(tmp_path)["reports"]
    assert [r["slug"] for r in listed] == ["knowledge-base-overview"]


def test_save_report_to_library_refuses_unknown_report_and_bad_slug(tmp_path: Path) -> None:
    missing = tools.execute("save_report_to_library", tmp_path, {"report_id": "report-0000000000"})
    assert isinstance(missing, dict) and missing["ok"] is False
    bad = tools.execute("save_report_to_library", tmp_path, {"report_id": "report-1", "slug": "../x"})
    assert isinstance(bad, dict) and bad["ok"] is False
    assert not (tmp_path / "reports").exists()


# ── Reopening Reviews ────────────────────────────────────────────────


def test_open_reviews_tool_restores_a_closed_reviews_tab(tmp_path: Path) -> None:
    tabstore.add_report_tab(tmp_path)
    assert tabstore.remove_report_tab(tmp_path) is True
    assert "report" not in _tab_kinds(tmp_path)
    out = tools.execute("open_reviews", tmp_path, {})
    assert isinstance(out, dict) and out["ok"] is True
    assert _tab_kinds(tmp_path).count("report") == 1


@pytest.mark.asyncio
async def test_open_reviews_tab_refreshes_tabs_then_focuses(tmp_path: Path, monkeypatch) -> None:
    sent: list[dict] = []

    async def fake_broadcast(_app, msg):
        sent.append(msg)

    monkeypatch.setattr(daemon, "_broadcast", fake_broadcast)
    monkeypatch.setattr(daemon, "_hello_payload", lambda app: {"type": "hello"})
    monkeypatch.setattr(daemon, "_is_focused_workspace", lambda app, ws: True)
    await daemon._open_reviews_tab({}, tmp_path)
    assert _tab_kinds(tmp_path).count("report") == 1
    assert sent[0] == {"type": "hello"}
    assert sent[1]["value"]["type"] == "open_reviews"


def test_reviews_is_reachable_by_user_and_agent() -> None:
    assert verbs.lookup("reviews") is not None
    assert "open_reviews" in rail_default.ALLOWED_TOOLS
    assert "save_report_to_library" in rail_default.ALLOWED_TOOLS
    assert "open_reviews" in tools.REGISTRY and "save_report_to_library" in tools.REGISTRY
