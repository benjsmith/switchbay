"""The daily curate usage cap across every curate run, and the prompt a
manual curate gets once today's usage reaches 80% of the cap. Desk
launches are mocked; nothing here calls a provider."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).parent))
from wiki_health_corpus import build  # noqa: E402

import switchbay.daemon as daemon  # noqa: E402
from switchbay import app_settings, curate_usage  # noqa: E402
from switchbay.httpapi import desks_http, skills  # noqa: E402


@pytest.fixture
def env(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    build(ws)
    launched: list[dict] = []
    sent: list[dict] = []

    def fake_launch(_app, spec, **kw):
        launched.append({"spec": spec, **kw})

    async def fake_broadcast(_app, msg):
        sent.append(msg.get("value", msg))

    monkeypatch.setattr(daemon, "_launch_desk", fake_launch)
    monkeypatch.setattr(daemon, "_broadcast", fake_broadcast)
    app = web.Application()
    app["workspace"] = ws
    app["runs"] = {}
    app.router.add_post("/api/ce-action/run", skills.handle_ce_action_run)
    app.router.add_post("/api/desks/{desk_id}/start", desks_http.handle_desks_start)
    app.router.add_get("/api/curate-usage", curate_usage.handle_curate_usage)
    app.router.add_get("/api/curate-cap/pending", curate_usage.handle_curate_cap_pending)
    app.router.add_post("/api/curate-cap/decide", curate_usage.handle_curate_cap_decide)
    return {"ws": ws, "app": app, "launched": launched, "sent": sent}


def _used(n: int) -> None:
    for _ in range(n):
        curate_usage.record_run("/elsewhere")


def _cards(sent):
    return [m for m in sent if m.get("type") == "curate_cap.review"]


def test_ledger_counts_today_across_workspaces():
    assert curate_usage.runs_today() == 0
    curate_usage.record_run("/a", source="curate")
    curate_usage.record_run("/b", source="health")
    now = time.time()
    curate_usage.record_run("/a", now=now - 2 * 86400)  # two days ago
    assert curate_usage.runs_today() == 2
    assert curate_usage.usage_text(4, 5) == "4 of 5 curates used today"
    assert curate_usage.usage_text(0, 1) == "0 of 1 curate used today"


def test_prompt_threshold_is_80_percent():
    assert not curate_usage.needs_prompt(3, None)
    assert not curate_usage.needs_prompt(3, 5)
    assert curate_usage.needs_prompt(4, 5)
    assert curate_usage.needs_prompt(5, 5)
    assert not curate_usage.needs_prompt(7, 10)
    assert curate_usage.needs_prompt(8, 10)
    assert curate_usage.needs_prompt(0, 0)


async def test_no_cap_never_prompts(env):
    _used(50)
    async with TestClient(TestServer(env["app"])) as client:
        r = await client.post("/api/ce-action/run", json={"action": "curate"})
        assert r.status == 200 and (await r.json())["ok"] is True
    assert len(env["launched"]) == 1
    assert _cards(env["sent"]) == []


async def test_below_80_percent_starts_without_prompt(env):
    app_settings.set_curate_usage_cap(5)
    _used(3)
    async with TestClient(TestServer(env["app"])) as client:
        r = await client.post("/api/ce-action/run", json={"action": "curate"})
        assert r.status == 200
    assert len(env["launched"]) == 1


async def test_at_80_percent_api_returns_prompt_and_card(env):
    app_settings.set_curate_usage_cap(5)
    _used(4)
    async with TestClient(TestServer(env["app"])) as client:
        r = await client.post("/api/ce-action/run", json={"action": "curate", "args": "tables"})
        body = await r.json()
        assert r.status == 409 and body["started"] is False
        p = body["curate_cap_prompt"]
        assert p["usage"] == "4 of 5 curates used today"
        assert p["used_today"] == 4 and p["cap"] == 5 and p["remaining"] == 1
        assert p["keep_proceeds"] is True and p["over_cap"] is False
        assert "4 of 5" in body["error"]
        pend = (await (await client.get("/api/curate-cap/pending")).json())["pending"]
        assert [x["id"] for x in pend] == [p["id"]]
        u = await (await client.get("/api/curate-usage")).json()
        assert u == {"cap": 5, "used_today": 4, "remaining": 1, "usage": "4 of 5 curates used today"}
    assert env["launched"] == []
    cards = _cards(env["sent"])
    assert len(cards) == 1 and cards[0]["args"] == "tables"


async def test_desk_start_returns_the_same_prompt(env):
    app_settings.set_curate_usage_cap(5)
    _used(5)
    async with TestClient(TestServer(env["app"])) as client:
        r = await client.post("/api/desks/curate/start", json={})
        body = await r.json()
        assert r.status == 409
        assert body["curate_cap_prompt"]["usage"] == "5 of 5 curates used today"
        assert body["curate_cap_prompt"]["keep_proceeds"] is False
    assert env["launched"] == []


async def test_slash_curate_waits_on_the_card(env):
    app_settings.set_curate_usage_cap(10)
    _used(8)
    held = await curate_usage.manual_gate(env["app"], env["ws"], prompt="", via="slash")
    assert held is not None and held["usage"] == "8 of 10 curates used today"
    assert len(_cards(env["sent"])) == 1
    # A newer request in the same workspace replaces the waiting one.
    again = await curate_usage.manual_gate(env["app"], env["ws"], prompt="x", via="slash")
    assert [v["id"] for v in curate_usage.pending_views(env["ws"])] == [again["id"]]
    assert any(m.get("type") == "curate_cap.review_resolved" and m["status"] == "replaced"
               for m in env["sent"])


async def test_keep_cap_proceeds_when_there_is_room(env):
    app_settings.set_curate_usage_cap(5)
    _used(4)
    async with TestClient(TestServer(env["app"])) as client:
        p = (await (await client.post("/api/ce-action/run", json={"action": "curate", "args": "a"})).json())
        cid = p["curate_cap_prompt"]["id"]
        r = await client.post("/api/curate-cap/decide", json={"id": cid, "decision": "keep"})
        body = await r.json()
        assert r.status == 200 and body["started"] is True
    assert len(env["launched"]) == 1
    assert env["launched"][0]["prompt"] == "a"
    assert Path(env["launched"][0]["workspace"]) == env["ws"]
    assert app_settings.get_curate_usage_cap() == 5
    assert curate_usage.pending_views() == []


async def test_keep_cap_stops_when_cap_is_used_up(env):
    app_settings.set_curate_usage_cap(5)
    _used(5)
    async with TestClient(TestServer(env["app"])) as client:
        p = await (await client.post("/api/ce-action/run", json={"action": "curate"})).json()
        cid = p["curate_cap_prompt"]["id"]
        r = await client.post("/api/curate-cap/decide", json={"id": cid, "decision": "keep"})
        body = await r.json()
        assert r.status == 200 and body["started"] is False and body["status"] == "stopped"
        assert "5 of 5 curates used today" in body["message"]
    assert env["launched"] == []
    assert app_settings.get_curate_usage_cap() == 5
    assert any(m.get("type") == "notice" and "not started" in m.get("text", "") for m in env["sent"])


async def test_raise_cap_sets_it_and_starts(env):
    app_settings.set_curate_usage_cap(5)
    _used(5)
    async with TestClient(TestServer(env["app"])) as client:
        p = await (await client.post("/api/ce-action/run", json={"action": "curate"})).json()
        cid = p["curate_cap_prompt"]["id"]
        for bad in (5, 4, -1, "9", True):
            r = await client.post("/api/curate-cap/decide", json={"id": cid, "decision": "raise", "cap": bad})
            assert r.status in (400, 409), bad
        assert app_settings.get_curate_usage_cap() == 5
        r = await client.post("/api/curate-cap/decide", json={"id": cid, "decision": "raise"})
        assert r.status == 400
        r = await client.post("/api/curate-cap/decide", json={"id": cid, "decision": "raise", "cap": 7})
        body = await r.json()
        assert r.status == 200 and body["started"] is True and body["cap"] == 7
        r = await client.post("/api/curate-cap/decide", json={"id": cid, "decision": "keep"})
        assert r.status == 404
    assert app_settings.get_curate_usage_cap() == 7
    assert len(env["launched"]) == 1


async def test_decide_validates(env):
    async with TestClient(TestServer(env["app"])) as client:
        r = await client.post("/api/curate-cap/decide", json={"decision": "keep"})
        assert r.status == 400
        r = await client.post("/api/curate-cap/decide", json={"id": "cc-x", "decision": "maybe"})
        assert r.status == 400
        r = await client.post("/api/curate-cap/decide", json={"id": "cc-x", "decision": "keep"})
        assert r.status == 404


def test_automatic_curates_stop_at_the_cap(tmp_path):
    assert curate_usage.automatic_blocked(tmp_path, "Scheduled curate") is None
    app_settings.set_curate_usage_cap(2)
    _used(1)
    assert curate_usage.automatic_blocked(tmp_path, "Scheduled curate") is None
    _used(1)
    msg = curate_usage.automatic_blocked(tmp_path, "Scheduled curate")
    assert msg and "2 of 2 curates used today" in msg


async def test_desk_counts_each_started_curate(env, monkeypatch):
    from switchbay.httpapi import desk_runtime

    async def fake_dispatch(*_a, **_k):
        return "run-1"

    async def fake_extra(*_a, **_k):
        return ""

    monkeypatch.setattr(daemon, "_dispatch_auto", fake_dispatch)
    monkeypatch.setattr(desk_runtime, "_curate_extra_system", fake_extra)
    monkeypatch.setattr(daemon, "_ce_action_provider", lambda ws: (None, None))
    from switchbay import kernel as sbk
    monkeypatch.setattr(sbk, "get", lambda ws, d: type("R", (), {"state": sbk.STATE_WORKING})())
    rid = await desk_runtime._run_curate_desk(env["app"], "", workspace=env["ws"])
    assert rid == "run-1"
    await desk_runtime._run_curate_desk(env["app"], "health", workspace=env["ws"])
    assert curate_usage.runs_today() == 2
