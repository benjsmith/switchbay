"""Regressions from the 29 Dec workflow rerun.

Each test names the failure it locks down. They are written so a
reintroduction of the old behaviour fails the assertion.
"""

from __future__ import annotations

import asyncio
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


def test_verify_continuation_runs_for_omitted_ids_after_packed_rows_are_classified():
    from switchbay.agents import orchestration

    bb = evidence.Blackboard("run-cont")
    ids = []
    for i in range(18):
        f = _finding(bb, f"Claim {i} " + ("detail " * 40), "excerpt " * 80)
        ids.append(f.finding_id)
    packet = orchestration._verify_packet(bb)
    data = json.loads(packet)
    packed = [row["finding_id"] for row in data["findings"]]
    omitted = list(data.get("omitted_finding_ids") or [])
    assert packed and omitted
    assert bb.last_verify_omitted == omitted
    bb.append_verification(evidence.VerificationRecord(
        node_id="verify-0",
        classifications=[{"finding_id": fid, "verdict": "supported"} for fid in packed],
    ))
    leftover = [f.finding_id for f in bb.unclassified_candidates()]
    assert set(omitted) <= set(leftover)
    # A fresh compact of the leftovers fits, so the old check saw no omissions.
    fresh = bb.compact_for_prompt(role="verify", max_chars=12_000)
    assert evidence.omitted_finding_ids(fresh) == []
    assert evidence.verify_continuation_needed(bb, omitted)
    plan = orchestration.OrchestrationPlan(
        orchestration_id="run-cont",
        strategy="parallel_investigate",
        objective="Classify findings",
        nodes=[
            orchestration.PlanNode(node_id="verify-0", kind="verify", objective="Classify"),
            orchestration.PlanNode(
                node_id="synth-0", kind="synthesize", objective="Answer",
                dependencies=["verify-0"],
            ),
        ],
    )
    added = orchestration._add_verify_continuation(
        plan, default_provider=None, default_model=None,
    )
    assert added and added[0].kind == "verify"
    assert any(n.node_id == added[0].node_id for n in plan.nodes)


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


def _off_loop_probe(real):
    seen: list[str] = []

    def wrapped(*args, **kwargs):
        try:
            asyncio.get_running_loop()
            seen.append("loop")
        except RuntimeError:
            seen.append("thread")
        return real(*args, **kwargs)

    return wrapped, seen


@pytest.mark.asyncio
async def test_stop_and_steer_check_thread_exists_off_the_event_loop(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    tid = conversations.new_thread(ws)
    wrapped, seen = _off_loop_probe(conversations.thread_exists)
    monkeypatch.setattr(conversations, "thread_exists", wrapped)
    app = daemon.build_app(ws)
    app["thread_id"] = tid
    async with TestClient(TestServer(app)) as client:
        sock = await client.ws_connect("/ws", headers={"Origin": "http://127.0.0.1"})
        await sock.send_json({"type": "run_stop", "thread_id": tid})
        await sock.send_json({"type": "run_steer", "thread_id": tid, "text": "keep going"})
        for _ in range(8):
            try:
                await asyncio.wait_for(sock.receive_json(), timeout=1)
            except (asyncio.TimeoutError, Exception):
                break
        await sock.close()
    owned, owned_seen = _off_loop_probe(conversations.thread_exists)
    monkeypatch.setattr(run_registry.conversations, "thread_exists", owned)

    class _Req:
        def __init__(self):
            self.app = {"workspace": ws}
            self.match_info = {"thread_id": tid}

    assert await run_registry._thread_owned(_Req(), tid) is True
    assert seen, "Stop/steer must look up the thread"
    assert all(where == "thread" for where in seen)
    assert owned_seen == ["thread"]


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


def test_inject_on_disk_pages_does_not_rebuild_the_edge_index_per_page(tmp_path):
    wiki = tmp_path / "wiki" / "concepts"
    wiki.mkdir(parents=True)
    n = 60
    for i in range(n):
        nxt = (i + 1) % n
        (wiki / f"p{i}.md").write_text(
            f"# Page {i}\n\nSee [[p{nxt}]].\n", encoding="utf-8",
        )

    class ScanList(list):
        scans = 0

        def __iter__(self):
            ScanList.scans += 1
            return super().__iter__()

    data: dict = {"pages": {}, "nodes": [], "edges": ScanList()}
    wiki_sync.inject_on_disk_pages(tmp_path, data)
    assert len(data["edges"]) >= n
    # The old per-page rebuild scanned the edge list once per page.
    assert ScanList.scans < 10, ScanList.scans


@pytest.mark.asyncio
async def test_viewer_build_enrich_runs_off_the_event_loop(tmp_path, monkeypatch):
    from switchbay import cebridge

    wiki = tmp_path / "wiki"
    wiki.mkdir()
    out = tmp_path / "bundle"
    out.mkdir()
    (out / "data.json").write_text(
        json.dumps({"pages": {}, "nodes": [], "edges": []}), encoding="utf-8",
    )
    seen: list[str] = []

    def wrapped(workspace, data):
        try:
            asyncio.get_running_loop()
            seen.append("loop")
        except RuntimeError:
            seen.append("thread")
        data.setdefault("edges", [])
        return {"decks": 0, "pages": 0}

    class _Proc:
        returncode = 0

        async def communicate(self):
            return b"", b""

    async def fake_exec(*_a, **_k):
        return _Proc()

    monkeypatch.setattr(cebridge, "has_wiki", lambda _ws: True)
    monkeypatch.setattr(cebridge, "has_workspace_venv", lambda _ws: True)
    monkeypatch.setattr(cebridge, "output_dir", lambda _ws: out)
    monkeypatch.setattr(cebridge, "python_for_graph", lambda _ws: ["python"])
    monkeypatch.setattr(cebridge.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(cebridge, "enrich_from_disk", wrapped)
    loaded = await cebridge.build(tmp_path, ensure_env=False)
    assert loaded is not None
    assert seen == ["thread"], seen


def test_mlx_restarts_an_already_running_server_with_the_old_512_cap(monkeypatch):
    from switchbay import localllm

    monkeypatch.setattr(
        localllm, "_ps_pid_args",
        lambda: [(4242, "mlx_lm.server --host 127.0.0.1 --port 8888 --model qwen --max-tokens 512")],
    )
    assert localllm.mlx_running_max_tokens(8888) == 512
    assert localllm.mlx_needs_token_restart(8888, want=700) is True
    monkeypatch.setattr(
        localllm, "_ps_pid_args",
        lambda: [(4242, "mlx_lm.server --host 127.0.0.1 --port 8888 --model qwen --max-tokens 1024")],
    )
    assert localllm.mlx_needs_token_restart(8888, want=700) is False


@pytest.mark.asyncio
async def test_ensure_mlx_token_budget_restarts_a_512_capped_server(monkeypatch):
    from switchbay import localllm

    spawned = {"n": 0}

    async def fake_spawn(app, cfg):
        spawned["n"] += 1

    monkeypatch.setattr(localllm, "spawn_server", fake_spawn)
    monkeypatch.setattr(localllm, "mlx_needs_token_restart", lambda port, want=1024: True)
    restarted = await localllm.ensure_mlx_token_budget(
        {}, {"backend": "mlx", "port": 8888},
    )
    assert restarted is True
    assert spawned["n"] == 1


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


@pytest.mark.asyncio
async def test_slideshow_rewrite_serves_new_body_without_cache(tmp_path):
    deck = tmp_path / "slideshows" / "quarterly"
    deck.mkdir(parents=True)
    index = deck / "index.html"
    index.write_text("<html><body>old slide</body></html>", encoding="utf-8")
    app = daemon.build_app(tmp_path)
    async with TestClient(TestServer(app)) as client:
        first = await client.get("/api/slideshows/quarterly/index.html?v=rev-1")
        assert first.status == 200
        assert "no-store" in (first.headers.get("Cache-Control") or "")
        assert "old slide" in await first.text()
        index.write_text("<html><body>new slide</body></html>", encoding="utf-8")
        second = await client.get("/api/slideshows/quarterly/index.html?v=rev-2")
        assert second.status == 200
        assert "no-store" in (second.headers.get("Cache-Control") or "")
        body = await second.text()
        assert "new slide" in body
        assert "old slide" not in body
        opened = await client.post("/api/slideshows/open", json={"slug": "quarterly"})
        assert opened.status == 200
        payload = await opened.json()
        assert payload["slug"] == "quarterly"
        assert payload["url"].endswith("/api/slideshows/quarterly/index.html")
