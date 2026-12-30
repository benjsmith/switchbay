"""Regressions from the 29 Dec workflow rerun.

Each test names the failure it locks down. They are written so a
reintroduction of the old behaviour fails the assertion.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from switchbay import conversations, embed_proxy, proposals, reports, wiki_sync
from switchbay.agents import evidence
from switchbay import daemon
from switchbay.httpapi import run_registry, ws as ws_mod


def _finding(bb: evidence.Blackboard, claim: str, excerpt: str) -> evidence.Finding:
    return bb.append_finding(evidence.Finding(
        claim=claim,
        node_id="inv-0",
        evidence=[evidence.EvidenceItem(
            source="wiki/x.md", excerpt_or_fact=excerpt, kind="wiki",
        )],
        confidence=0.6,
    ))


def test_verify_packet_stays_valid_json_and_names_omitted_findings():
    bb = evidence.Blackboard("run-clip")
    ids = []
    for i in range(18):
        f = _finding(bb, f"Claim {i} " + ("detail " * 40), "excerpt " * 80)
        ids.append(f.finding_id)
    packet = bb.compact_for_prompt(role="verify", max_chars=8_000)
    assert "…[clipped]" not in packet
    data = json.loads(packet)
    assert isinstance(data.get("findings"), list)
    packed = {row["finding_id"] for row in data["findings"]}
    omitted = set(data.get("omitted_finding_ids") or [])
    assert packed, "the verifier still receives complete finding rows"
    assert packed.isdisjoint(omitted)
    assert packed | omitted == set(ids)
    assert evidence.omitted_finding_ids(packet) == list(data.get("omitted_finding_ids") or [])


def test_schema_runs_once_per_conversations_db(tmp_path, monkeypatch):
    calls = {"n": 0}
    real = conversations._ensure_schema

    def wrapped(conn, db_path):
        calls["n"] += 1
        return real(conn, db_path)

    monkeypatch.setattr(conversations, "_ensure_schema", wrapped)
    conversations._SCHEMA_READY.clear()
    tid = conversations.new_thread(tmp_path)
    assert conversations.thread_exists(tmp_path, tid)
    assert conversations.thread_exists(tmp_path, tid)
    assert calls["n"] == 1


def test_stop_and_steer_check_thread_exists_off_the_event_loop():
    stop_src = inspect.getsource(ws_mod)
    assert "await asyncio.to_thread(\n                        _conversations.thread_exists" in stop_src
    owned_src = inspect.getsource(run_registry._thread_owned)
    assert "asyncio.to_thread" in owned_src
    assert inspect.iscoroutinefunction(run_registry._thread_owned)


def test_identical_reports_reuse_the_first_write(tmp_path):
    html = "<html><body><p>same</p></body></html>"
    a = reports.save(tmp_path, title="Physics", summary="one", html=html)
    b = reports.save(tmp_path, title="Physics", summary="two", html=html)
    assert a["id"] == b["id"]
    metas = list((tmp_path / ".workbench").rglob("report-*.json"))
    # reports live in the machine-local statedir, not necessarily under the workspace
    from switchbay import statedir
    d = statedir.workspace_state_dir(tmp_path) / "reports"
    assert len(list(d.glob("report-*.json"))) == 1


def test_figure_proposal_embeds_the_asset_and_dedupes_evidence(tmp_path):
    (tmp_path / "wiki").mkdir()
    fig = proposals.add(
        tmp_path, op="create", kind="figure", title="Yield chart",
        body=(
            "---\ntitle: Yield chart\ntype: figure\nasset: yield.svg\n"
            "origin: created\n---\nThe yield rose through the quarter.\n"
        ),
    )
    text = (tmp_path / fig["path"]).read_text(encoding="utf-8")
    assert "![[figures/_assets/yield.svg]]" in text

    first = proposals.add(
        tmp_path, op="create", kind="evidence", title="Trial outcome",
        body="---\ntitle: Trial outcome\ntype: evidence\n---\nObserved result.\n",
    )
    second = proposals.add(
        tmp_path, op="create", kind="evidence", title="Trial outcome",
        body="---\ntitle: Trial outcome\ntype: evidence\n---\nObserved result, restated.\n",
    )
    assert first["path"] == second["path"]
    pages = list((tmp_path / "wiki" / "evidence").glob("*.md"))
    assert len(pages) == 1


def test_inject_on_disk_pages_records_wikilink_edges(tmp_path):
    wiki = tmp_path / "wiki" / "concepts"
    wiki.mkdir(parents=True)
    (wiki / "alpha.md").write_text("# Alpha\n\nSee [[beta]].\n", encoding="utf-8")
    (wiki / "beta.md").write_text("# Beta\n\nStandalone.\n", encoding="utf-8")
    data: dict = {"pages": {}, "nodes": [], "edges": []}
    wiki_sync.inject_on_disk_pages(tmp_path, data)
    assert data["edges"], "Atlas link counts need the filesystem edges"
    pairs = {(e["source"], e["target"]) for e in data["edges"]}
    assert ("concepts/alpha", "concepts/beta") in pairs or any(
        "alpha" in s and "beta" in t for s, t in pairs
    )


@pytest.mark.asyncio
async def test_embed_wiki_health_matches_daemon_route(tmp_path):
    (tmp_path / "wiki").mkdir()
    app = daemon.build_app(tmp_path)
    async with TestClient(TestServer(app)) as client:
        a = await client.get("/api/wiki-health")
        b = await client.get("/embed/ce/api/wiki-health")
        assert a.status == 200
        assert b.status == 200
        assert (await a.json()).keys() == (await b.json()).keys()


@pytest.mark.asyncio
async def test_embed_css_failure_is_css_not_json(monkeypatch):
    monkeypatch.setenv("SWITCHBAY_CE_UPSTREAM", "http://127.0.0.1:1")
    app = web.Application()
    embed_proxy.register_routes(app)
    async with TestClient(TestServer(app)) as client:
        r = await client.get("/embed/ce/static/main.css")
        assert r.status == 503
        assert "text/css" in (r.headers.get("Content-Type") or "")
        body = await r.text()
        assert not body.lstrip().startswith("{")


def test_slideshow_files_are_not_cached():
    from switchbay.httpapi import slideshows
    src = inspect.getsource(slideshows.handle_deck_file)
    assert "no-store" in src
