"""The brief in the ce_wave_prime result: counts, titles, hubs and candidates."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from switchbay import ce_brief, ce_host, ce_tools, tools

REPO = Path(__file__).resolve().parents[2]
ML_SAMPLE = REPO / "samples" / "ml-walkthrough"


def _page(ws: Path, rel: str, title: str, ptype: str, body: str = "") -> None:
    path = ws / "wiki" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'---\ntitle: "{title}"\ntype: {ptype}\n---\n{body}\n', encoding="utf-8")


@pytest.fixture
def small_wiki(tmp_path: Path) -> Path:
    _page(tmp_path, "concepts/attention.md", "[con] Attention", "concept", "See [[transformer]].")
    _page(tmp_path, "concepts/transformer.md", "[con] Transformer", "concept", "Uses [[attention]].")
    _page(tmp_path, "entities/bert.md", "[ent] BERT", "entity", "[[transformer]] and [[attention|attn]].")
    _page(tmp_path, "analyses/scaling.md", "[ana] Scaling", "analysis", "[[transformer]] [[bert]]")
    _page(tmp_path, "sources/paper.md", "[src] Paper", "source", "[[transformer]] [[transformer]]")
    _page(tmp_path, "tables/t1.md", "[tab] T1", "extracted-table", "[[attention]]")
    _page(tmp_path, "index.md", "[con] Wiki index", "concept", "[[transformer]]")
    return tmp_path


def test_scan_counts_every_page_by_type(small_wiki: Path):
    scan = ce_brief.scan_wiki(small_wiki)
    assert scan["wiki"] == {
        "total": 7,
        "by_type": {"analysis": 1, "concept": 3, "entity": 1, "extracted-table": 1, "source": 1},
    }


def test_scan_counts_agree_with_list_wiki_pages_on_the_ml_sample():
    listing = tools.execute("list_wiki_pages", ML_SAMPLE, {"limit": 1})
    scan = ce_brief.scan_wiki(ML_SAMPLE)
    assert scan["wiki"]["by_type"] == listing["by_type"]
    assert scan["wiki"]["total"] == listing["total"]


def test_scan_hubs_rank_by_inbound_links_and_skip_bulk_and_root_pages(small_wiki: Path):
    hubs = ce_brief.scan_wiki(small_wiki)["hubs"]
    # sources, tables and wiki/index.md do not link in: transformer has the
    # links of attention, bert and scaling; attention those of transformer and bert.
    assert [(h["page"], h["inbound"]) for h in hubs] == [
        ("wiki/concepts/transformer.md", 3),
        ("wiki/concepts/attention.md", 2),
        ("wiki/entities/bert.md", 1),
    ]
    assert hubs[0]["title"] == "Transformer"
    assert hubs[0]["type"] == "concept"


def test_scan_lists_existing_titles_without_tags_or_root_pages(small_wiki: Path):
    existing = ce_brief.scan_wiki(small_wiki)["existing"]
    assert existing["analysis"] == [{"page": "wiki/analyses/scaling.md", "title": "Scaling"}]
    assert [p["title"] for p in existing["concept"]] == ["Attention", "Transformer"]


def test_scan_caps_the_existing_lists_and_says_how_many_are_left(tmp_path: Path):
    for i in range(ce_brief.EXISTING_LIMIT + 3):
        _page(tmp_path, f"concepts/c{i:02d}.md", f"[con] C{i}", "concept")
    scan = ce_brief.scan_wiki(tmp_path)
    assert len(scan["existing"]["concept"]) == ce_brief.EXISTING_LIMIT
    assert scan["existing_more"] == {"concept": 3}
    assert scan["wiki"]["total"] == ce_brief.EXISTING_LIMIT + 3


def test_scan_of_a_workspace_without_a_wiki_is_empty(tmp_path: Path):
    scan = ce_brief.scan_wiki(tmp_path)
    assert scan["wiki"] == {"total": 0, "by_type": {}}
    assert scan["hubs"] == []


def _fake_sweeps(monkeypatch, answers: dict[str, Any]) -> list[str]:
    asked: list[str] = []

    def sweep(_ws: Path, payload: dict[str, Any]) -> dict[str, Any]:
        asked.append(payload["verb"])
        return answers[payload["verb"]]

    monkeypatch.setattr(ce_tools, "_ce_sweep", sweep)
    return asked


EVIDENCE = {"candidates": [
    {"vault_path": f"v{i}.md", "distinct_citers": 9 - i,
     "citing_pages": [f"entities/e{j}.md" for j in range(8)]}
    for i in range(7)
]}


def test_candidates_trim_what_the_sweeps_return(tmp_path: Path, monkeypatch):
    _fake_sweeps(monkeypatch, {
        "evidence-candidates": EVIDENCE,
        "concept-candidates": {"candidates": [{"target": "wikilink", "inbound": 3, "referenced_by": ["a.md"]}]},
    })
    got = ce_brief.candidates(tmp_path)
    assert len(got["evidence"]) == ce_brief.CANDIDATE_LIMIT
    assert got["evidence"][0] == {
        "vault_path": "v0.md", "distinct_citers": 9,
        "citing_pages": [f"entities/e{j}.md" for j in range(ce_brief.CITING_PAGES_SHOWN)],
    }
    assert got["unwritten_link_targets"] == [{"target": "wikilink", "inbound": 3}]
    assert "unavailable" not in got


def test_candidates_name_the_sweep_that_failed(tmp_path: Path, monkeypatch):
    _fake_sweeps(monkeypatch, {
        "evidence-candidates": {"error": "script missing"},
        "concept-candidates": {"candidates": []},
    })
    got = ce_brief.candidates(tmp_path)
    assert got["unavailable"] == ["evidence"]
    assert got["unwritten_link_targets"] == []


def test_worst_pages_keep_page_score_and_dimension():
    epoch = {"worst_5": [
        {"page": f"p{i}.md", "composite": 0.5, "worst_dim": "orphan_rate", "extra": 1} for i in range(7)
    ]}
    got = ce_brief.worst_pages(epoch)
    assert len(got) == ce_brief.WORST_LIMIT
    assert got[0] == {"page": "p0.md", "composite": 0.5, "worst_dim": "orphan_rate"}
    assert ce_brief.worst_pages({"ok": True}) == []
    assert ce_brief.worst_pages("not a dict") == []


def test_only_create_mode_runs_the_candidate_sweeps(small_wiki: Path, monkeypatch):
    asked = _fake_sweeps(monkeypatch, {
        "evidence-candidates": EVIDENCE, "concept-candidates": {"candidates": []},
    })
    assert "candidates" not in ce_brief.build_brief(small_wiki, "repair", {})
    assert asked == []
    brief = ce_brief.build_brief(small_wiki, "create", {})
    assert sorted(asked) == ["concept-candidates", "evidence-candidates"]
    assert "evidence" in brief["candidates"]


def _prime_with_fakes(ws: Path, monkeypatch, mode: str) -> dict[str, Any]:
    ok = lambda *_a, **_k: {"ok": True}  # noqa: E731
    monkeypatch.setattr(ce_host, "evolve_guard", ok)
    monkeypatch.setattr(ce_tools, "_ce_scan", ok)
    monkeypatch.setattr(ce_tools, "_ce_epoch_summary", lambda *_a, **_k: {
        "ok": True, "worst_5": [{"page": "wiki/x.md", "composite": 0.4, "worst_dim": "orphan_rate"}]})
    monkeypatch.setattr(ce_tools, "_ce_planner", lambda *_a, **_k: {"mode": mode, "reason": "test"})
    _fake_sweeps(monkeypatch, {"evidence-candidates": EVIDENCE, "concept-candidates": {"candidates": []}})
    return ce_host.wave_prime(ws, {})


def test_wave_prime_returns_the_brief_and_points_at_it(small_wiki: Path, monkeypatch):
    out = _prime_with_fakes(small_wiki, monkeypatch, "create")
    assert out["ok"] is True
    assert out["mode"] == "create"
    assert out["brief"]["wiki"]["total"] == 7
    assert out["brief"]["worst_pages"][0]["page"] == "wiki/x.md"
    assert out["brief"]["candidates"]["evidence"][0]["vault_path"] == "v0.md"
    assert "brief" in out["instruction"]
    assert "Do not pick a different mode" in out["instruction"]


def test_wave_prime_in_another_mode_has_no_candidates(small_wiki: Path, monkeypatch):
    out = _prime_with_fakes(small_wiki, monkeypatch, "repair")
    assert out["mode"] == "repair"
    assert "candidates" not in out["brief"]


def test_prime_result_on_the_ml_sample_fits_the_tool_result_cap(tmp_path: Path, monkeypatch):
    import shutil

    ws = tmp_path / "ws"
    shutil.copytree(ML_SAMPLE, ws)
    out = _prime_with_fakes(ws, monkeypatch, "create")
    index_ts = (REPO / "src/switchbay/kernel/pi_packages/curator/index.ts").read_text(encoding="utf-8")
    match = re.search(r"ledgerConfig\(maxToolCalls\(\), (\d+)", index_ts)
    assert match
    cap = int(match.group(1))
    # Half the cap leaves room for a wiki with longer titles than the sample's.
    assert len(json.dumps(out)) < cap // 2
