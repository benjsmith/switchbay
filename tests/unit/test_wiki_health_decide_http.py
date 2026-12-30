"""Wiki health HTTP routes on the real daemon app.

The rail card posts approve/dismiss to POST /api/wiki-health/decide.
These tests use daemon.build_app so a missing registration shows up as
the same 404/405 the UI would see, then check the sibling scan, report,
and pending routes.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).parent))
from wiki_health_corpus import build  # noqa: E402

import switchbay.daemon as daemon  # noqa: E402
from switchbay import app_settings  # noqa: E402
from switchbay import wiki_health_watch as whw  # noqa: E402


def _wiki_health_routes(app) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for route in app.router.routes():
        resource = getattr(route, "resource", None)
        canonical = getattr(resource, "canonical", None)
        if canonical and "wiki-health" in canonical:
            found.add((route.method, canonical))
    return found


async def _wait_for_service(app, timeout_s: float = 8.0):
    import asyncio
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while loop.time() < deadline:
        svc = app.get("wiki_health")
        if svc is not None:
            return svc
        await asyncio.sleep(0.05)
    raise AssertionError("wiki health service did not start")


async def _scan(svc) -> None:
    await svc.monitor.full_scan()
    await svc.settled()
    if svc._fix_task is not None:
        await svc._fix_task


@pytest.fixture
def daemon_env(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    build(ws)
    fixes: list[Path] = []

    async def fake_broadcast(_app, _msg):
        return None

    def fake_log(_app, _kind, _summary, **_kw):
        return None

    async def fake_fix(_app, workspace):
        fixes.append(workspace)
        return "run-test"

    async def fake_model(_ws, _prompt):
        return None

    monkeypatch.setattr(daemon, "_broadcast", fake_broadcast)
    monkeypatch.setattr(daemon, "_log_event", fake_log)
    monkeypatch.setattr(daemon, "_wiki_health_start_fix", fake_fix)
    monkeypatch.setattr(daemon, "_wiki_health_model_complete", fake_model)
    app_settings.set_wiki_health_model_check(False)
    app_settings.set_wiki_health_auto_fix(False)
    app_settings.set_wiki_health_checks(True)
    return {"ws": ws, "fixes": fixes}


def test_daemon_registers_wiki_health_http_routes(tmp_path):
    (tmp_path / "wiki").mkdir()
    app = daemon.build_app(tmp_path)
    routes = _wiki_health_routes(app)
    assert ("GET", "/api/wiki-health") in routes
    assert ("GET", "/api/wiki-health/pending") in routes
    assert ("POST", "/api/wiki-health/check") in routes
    assert ("POST", "/api/wiki-health/decide") in routes
    assert ("GET", "/embed/ce/api/wiki-health") in routes
    assert ("GET", "/embed/ce/api/wiki-health/pending") in routes
    assert ("POST", "/embed/ce/api/wiki-health/check") in routes
    assert ("POST", "/embed/ce/api/wiki-health/decide") in routes


async def test_approve_after_scan_starts_background_fix(daemon_env):
    app = daemon.build_app(daemon_env["ws"])
    async with TestClient(TestServer(app)) as client:
        svc = await _wait_for_service(app)
        await _scan(svc)

        report = await client.get("/api/wiki-health")
        assert report.status == 200
        body = await report.json()
        assert body["status"]["state"] == "issues"
        assert body["total"] > 0

        pending = await client.get("/api/wiki-health/pending")
        assert pending.status == 200
        cards = (await pending.json())["pending"]
        assert len(cards) == 1
        card_id = cards[0]["id"]

        missing = await client.post(
            "/api/wiki-health/decide",
            json={"id": "wh-missing", "decision": "approve"},
        )
        assert missing.status == 404
        assert (await missing.json())["error"] == "no pending wiki health fix with that id"

        bad = await client.post(
            "/api/wiki-health/decide",
            json={"id": card_id, "decision": "maybe"},
        )
        assert bad.status == 400

        approve = await client.post(
            "/api/wiki-health/decide",
            json={"id": card_id, "decision": "approve"},
        )
        assert approve.status == 200
        started = await approve.json()
        assert started["ok"] is True
        assert started["status"] == "started"
        assert started["findings"] > 0
        if svc._fix_task is not None:
            await svc._fix_task
        assert daemon_env["fixes"] == [daemon_env["ws"]]

        gone = await client.get("/api/wiki-health/pending")
        assert (await gone.json())["pending"] == []

        check = await client.post("/api/wiki-health/check")
        assert check.status == 200
        assert (await check.json())["ok"] is True


async def test_dismiss_after_scan_does_not_start_a_fix(daemon_env):
    app = daemon.build_app(daemon_env["ws"])
    async with TestClient(TestServer(app)) as client:
        svc = await _wait_for_service(app)
        await _scan(svc)
        cards = (await (await client.get("/api/wiki-health/pending")).json())["pending"]
        assert len(cards) == 1
        dismissed = await client.post(
            "/api/wiki-health/decide",
            json={"id": cards[0]["id"], "decision": "dismiss"},
        )
        assert dismissed.status == 200
        assert (await dismissed.json())["status"] == "dismissed"
        assert daemon_env["fixes"] == []
        state = whw.load_state(daemon_env["ws"])
        assert state.get("pending") is None
