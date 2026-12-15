"""Wiki health in the daemon: fix automatically without a cap, ask
with one, the cheap model check, and the HTTP surface. The model and
the curate are mocked; nothing here calls a provider."""

from __future__ import annotations

import json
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
from switchbay import wiki_health_watch as whw  # noqa: E402
from switchbay.httpapi import wiki_health as svcmod  # noqa: E402


@pytest.fixture
def env(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    build(ws)
    sent: list[dict] = []
    events: list[str] = []
    fixes: list[Path] = []
    prompts: list[str] = []
    replies: list[str | None] = []

    async def fake_broadcast(_app, msg):
        sent.append(msg.get("value", msg))  # unwrap the AG-UI CUSTOM event

    def fake_log(_app, kind, summary, **_kw):
        events.append(summary)

    async def fake_fix(_app, workspace):
        fixes.append(workspace)
        return "run-test"

    async def fake_model(_ws, prompt):
        prompts.append(prompt)
        return replies.pop(0) if replies else None

    monkeypatch.setattr(daemon, "_broadcast", fake_broadcast)
    monkeypatch.setattr(daemon, "_log_event", fake_log)
    monkeypatch.setattr(daemon, "_wiki_health_start_fix", fake_fix)
    monkeypatch.setattr(daemon, "_wiki_health_model_complete", fake_model)
    app = web.Application()
    app["workspace"] = ws
    app["runs"] = {}
    mon = whw.HealthMonitor(ws, None, startup_delay_s=0.0, use_events=False)
    svc = svcmod.HealthService(app, ws, monitor=mon)
    app["wiki_health"] = svc
    return {"ws": ws, "app": app, "svc": svc, "sent": sent, "events": events,
            "fixes": fixes, "prompts": prompts, "replies": replies}


async def _scan(svc):
    await svc.monitor.full_scan()
    await svc.settled()
    if svc._fix_task is not None:
        await svc._fix_task


def _types(sent):
    return [m.get("type") for m in sent]


async def test_no_cap_asks_first_by_default(env):
    svc = env["svc"]
    await _scan(svc)
    assert env["fixes"] == []
    cards = [m for m in env["sent"] if m.get("type") == "wiki_health.review"]
    assert len(cards) == 1 and cards[0]["cap"] is None
    code, out = await svc.decide(cards[0]["id"], "approve")
    assert code == 200 and out["status"] == "started"
    await svc._fix_task
    assert env["fixes"] == [env["ws"]]


async def test_automatic_fixes_start_in_background_with_no_cap(env):
    app_settings.set_wiki_health_auto_fix(True)
    svc = env["svc"]
    await _scan(svc)
    assert env["fixes"] == [env["ws"]]
    st = whw.load_state(env["ws"])
    assert st["fix"]["findings"] and curate_usage.runs_today() == 0  # start_fix is mocked
    assert all(f["verdict"] in ("certain", "confirmed") for f in st["fix"]["findings"])
    notices = [m for m in env["sent"] if m.get("type") == "notice"]
    assert notices and "automatic fixes are on" in json.dumps(notices[0])
    assert (env["ws"] / ".workbench" / "state" / "wiki-health.json").exists()
    # The same findings are not fixed again, and the cooldown holds.
    await _scan(svc)
    assert len(env["fixes"]) == 1


async def test_cap_asks_then_approve_runs_once(env):
    app_settings.set_curate_usage_cap(1)
    svc = env["svc"]
    await _scan(svc)
    assert env["fixes"] == []
    cards = [m for m in env["sent"] if m.get("type") == "wiki_health.review"]
    assert len(cards) == 1
    card = cards[0]
    assert card["summary"]["total"] > 0 and card["summary"]["groups"][0]["examples"]
    assert card["cap"] == 1 and card["runs_today"] == 0
    # A second check with the same findings does not re-ask.
    await _scan(svc)
    assert len([m for m in env["sent"] if m.get("type") == "wiki_health.review"]) == 1
    code, out = await svc.decide(card["id"], "approve")
    assert code == 200 and out["status"] == "started"
    await svc._fix_task
    assert env["fixes"] == [env["ws"]]
    assert "wiki_health.review_resolved" in _types(env["sent"])
    code, _ = await svc.decide(card["id"], "approve")
    assert code == 404


async def test_cap_reached_does_not_ask(env):
    app_settings.set_curate_usage_cap(0)
    await _scan(env["svc"])
    assert env["fixes"] == []
    assert "wiki_health.review" not in _types(env["sent"])
    status = env["svc"].snapshot(whw.load_state(env["ws"]))
    assert status["state"] == "issues"


async def test_dismiss_quiets_those_findings(env):
    app_settings.set_curate_usage_cap(3)
    svc = env["svc"]
    await _scan(svc)
    card = next(m for m in env["sent"] if m.get("type") == "wiki_health.review")
    code, out = await svc.decide(card["id"], "dismiss")
    assert code == 200 and out["status"] == "dismissed"
    n = len(env["sent"])
    await _scan(svc)
    assert "wiki_health.review" not in _types(env["sent"][n:])
    assert env["fixes"] == []


async def test_running_curate_defers_the_fix(env):
    env["app"]["runs"]["r1"] = {"workspace": str(env["ws"]), "command": "curate"}
    await _scan(env["svc"])
    assert env["fixes"] == []
    # The model check also waits: the curate's own writes are not judged.
    assert env["prompts"] == []
    env["app"]["runs"].clear()
    await env["svc"].evaluate()
    assert env["fixes"] == [], "the minute after a curate is a wait too"


async def test_model_check_is_one_bounded_call(env):
    svc = env["svc"]
    app_settings.set_curate_usage_cap(5)
    await svc.monitor.full_scan()
    await svc.settled()
    assert len(env["prompts"]) == 1
    report = whw.load_report(env["ws"])
    asked = whw.verify_candidates(report, {"verdicts": {}})
    assert asked
    prompt = env["prompts"][0]
    assert all(f["id"] in prompt for f in asked)
    # Verdicts: confirm one, dismiss the rest. Rate limit is not hit
    # because the stored check time is wound back.
    env["replies"].append(json.dumps({
        "verdicts": [{"id": asked[0]["id"], "verdict": "confirm"}]
        + [{"id": f["id"], "verdict": "dismiss"} for f in asked[1:]],
        "missed": [],
    }))
    st = whw.load_state(env["ws"])
    st["last_verify_at"] = 0.0
    whw.save_state(env["ws"], st)
    await svc.evaluate()
    st = whw.load_state(env["ws"])
    assert st["verdicts"][asked[0]["id"]]["verdict"] == "confirmed"
    assert len(env["prompts"]) == 2
    # Within the interval there is no further call.
    await svc.evaluate()
    assert len(env["prompts"]) == 2
    card_ids = [m for m in env["sent"] if m.get("type") == "wiki_health.review"][-1]
    assert card_ids["summary"]["total"] >= 1


async def test_model_check_off(env):
    app_settings.set_wiki_health_model_check(False)
    await _scan(env["svc"])
    assert env["prompts"] == []


async def test_outside_edit_goes_to_model_check(env):
    svc = env["svc"]
    await svc.monitor.full_scan()
    await svc.settled()
    page = env["ws"] / "wiki" / "concepts" / "typo.md"
    page.write_text("# typo\n\nSee [[real-page] here.\n")
    st = whw.load_state(env["ws"])
    st["last_verify_at"] = 0.0
    whw.save_state(env["ws"], st)
    env["replies"].append(json.dumps({"verdicts": [], "missed": [
        {"page": "concepts/typo.md", "quote": "[[real-page]", "why": "unclosed"}]}))
    await svc.monitor.check_paths([str(page)])
    await svc.settled()
    assert "--- wiki/concepts/typo.md" in env["prompts"][-1]
    st = whw.load_state(env["ws"])
    assert [f["page"] for f in st["model_found"]] == ["concepts/typo.md"]


# provider choice -----------------------------------------------------


class _Prov:
    def __init__(self, category, keyed=True):
        self.PROVIDER = {"category": category, "default_model": "m"}
        self._keyed = keyed

    def has_key(self):
        return self._keyed


def test_verify_provider_never_picks_paid_api_by_default(monkeypatch, tmp_path):
    provs = {"xai": _Prov("byok"), "grok_build": _Prov("subscription"),
             "ollama": _Prov("local", keyed=False)}
    monkeypatch.setattr(svcmod.llmgateway, "get", lambda pid: provs[pid])
    monkeypatch.setattr(svcmod.modestore, "resolve_for_difficulty", lambda ws, d: ("xai", "grok-fast"))
    monkeypatch.setattr(daemon, "_ce_action_provider", lambda ws: ("grok_build", "grok-code"))
    monkeypatch.setattr(daemon, "_resolve_default_provider", lambda: "ollama")
    assert svcmod._wiki_health_pick_provider(tmp_path) == ("grok_build", "grok-code")
    monkeypatch.setattr(daemon, "_ce_action_provider", lambda ws: ("xai", "grok-4"))
    assert svcmod._wiki_health_pick_provider(tmp_path) is None
    data = app_settings.load()
    data["wiki_health_model_check_allow_api"] = True
    app_settings.save(data)
    assert svcmod._wiki_health_pick_provider(tmp_path) == ("xai", "grok-fast")


# the targeted curate -------------------------------------------------


def test_health_curate_prompt_and_prime(env, monkeypatch):
    from switchbay import ce_wave
    from switchbay.httpapi import provider_route
    started: list[Path] = []
    monkeypatch.setattr(ce_wave, "record_start", lambda ws: started.append(ws) or "sha")
    prompt = provider_route._ce_action_prompt("curate", "health")
    assert "ce_wave_finish" in prompt and "do not call ce_wave_prime" in prompt
    assert "Never delete pages" in prompt
    st = whw.load_state(env["ws"])
    st["fix"] = {"started": 1.0, "findings": [{
        "id": "x", "kind": "broken_wikilink", "page": "a.md", "target": "gone",
        "line": 3, "reason": "no page", "suggestion": "real-page"}]}
    whw.save_state(env["ws"], st)
    prime = provider_route._curate_wave_prime_system(env["ws"], "health", local=False)
    assert "wiki/a.md line 3" in prime and "real-page" in prime
    assert started == [env["ws"]]
    # Other modes are untouched.
    assert "health" not in provider_route._ce_action_prompt("curate", "")


# HTTP ----------------------------------------------------------------


def _http_app(env):
    from switchbay.httpapi import settings as settings_api
    app = env["app"]
    app.router.add_get("/api/wiki-health", svcmod.handle_wiki_health_get)
    app.router.add_get("/api/wiki-health/pending", svcmod.handle_wiki_health_pending)
    app.router.add_post("/api/wiki-health/check", svcmod.handle_wiki_health_check)
    app.router.add_post("/api/wiki-health/decide", svcmod.handle_wiki_health_decide)
    app.router.add_get("/api/core-skills/status", settings_api.handle_core_skills_status)
    app.router.add_post("/api/settings", settings_api.handle_settings_post)
    return app


async def test_http_surface(env):
    app_settings.set_curate_usage_cap(2)
    await _scan(env["svc"])
    async with TestClient(TestServer(_http_app(env))) as client:
        r = await client.get("/api/wiki-health")
        body = await r.json()
        assert r.status == 200 and body["curate_usage_cap"] == 2
        assert body["status"]["state"] == "issues" and body["total"] == len(body["findings"])
        pend = (await (await client.get("/api/wiki-health/pending")).json())["pending"]
        assert len(pend) == 1
        r = await client.post("/api/wiki-health/decide", json={"id": pend[0]["id"], "decision": "maybe"})
        assert r.status == 400
        r = await client.post("/api/wiki-health/decide", json={"id": "nope", "decision": "approve"})
        assert r.status == 404
        r = await client.post("/api/wiki-health/decide", json={"id": pend[0]["id"], "decision": "approve"})
        assert r.status == 200
        status = await (await client.get("/api/core-skills/status")).json()
        assert status["wiki_health"]["state"] == "issues"
        r = await client.post("/api/wiki-health/check")
        assert r.status == 200


async def test_settings_cap_validation(env):
    async with TestClient(TestServer(_http_app(env))) as client:
        for bad in (-1, "3", True, 1.5):
            r = await client.post("/api/settings", json={"curate_usage_cap": bad})
            assert r.status == 400, bad
        r = await client.post("/api/settings", json={"curate_usage_cap": 4, "wiki_health_model_check": False})
        assert r.status == 200
        body = await r.json()
        assert body["curate_usage_cap"] == 4 and body["wiki_health_model_check"] is False
        r = await client.post("/api/settings", json={"curate_usage_cap": None})
        assert (await r.json())["curate_usage_cap"] is None


async def test_loop_follows_the_workspace(env, tmp_path, monkeypatch):
    import asyncio
    monkeypatch.setattr(whw, "STARTUP_DELAY_S", 3600.0)
    started: list[Path] = []
    orig = svcmod.HealthService.start

    async def spy(self):
        started.append(self.workspace)
        await orig(self)
    monkeypatch.setattr(svcmod.HealthService, "start", spy)
    app = web.Application()
    app["workspace"] = env["ws"]
    task = asyncio.create_task(svcmod._wiki_health_loop(app))
    try:
        for _ in range(100):
            if app.get("wiki_health") is not None:
                break
            await asyncio.sleep(0.02)
        assert app["wiki_health"].workspace == env["ws"]
        app_settings.set_wiki_health_checks(False)
        for _ in range(400):
            if app.get("wiki_health") is None:
                break
            await asyncio.sleep(0.02)
        assert app["wiki_health"] is None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert started == [env["ws"]]


# model check: no tools, no call while cooling down, back-off ----------


async def test_model_check_runs_with_no_tools(env, monkeypatch, tmp_path):
    """The check is a judgement call. A CLI provider that is handed its
    MCP server, hooks and built-in tools wanders and times out."""
    seen: list = []

    class Prov:
        PROVIDER = {"category": "subscription", "default_model": "m"}

        async def chat_stream(self, req):
            seen.append(req)
            yield svcmod.llmgateway.TextChunk(text="{}")
            yield svcmod.llmgateway.DoneChunk(stop_reason="end_turn")

    monkeypatch.setattr(daemon, "_wiki_health_model_complete", svcmod._wiki_health_model_complete)
    monkeypatch.setattr(svcmod, "_wiki_health_pick_provider", lambda ws: ("grok_build", "m"))
    monkeypatch.setattr(svcmod.llmgateway, "get", lambda pid: Prov())
    out = await svcmod._wiki_health_model_complete(tmp_path, "judge these")
    assert out == "{}"
    assert len(seen) == 1 and seen[0].no_tools is True


def test_model_check_skips_a_provider_that_is_cooling_down(monkeypatch, tmp_path):
    from switchbay.agents import orchestration_health as health
    provs = {"grok_build": _Prov("subscription"), "ollama": _Prov("local")}
    monkeypatch.setattr(svcmod.llmgateway, "get", lambda pid: provs[pid])
    monkeypatch.setattr(svcmod.modestore, "resolve_for_difficulty", lambda ws, d: ("grok_build", "m"))
    monkeypatch.setattr(daemon, "_ce_action_provider", lambda ws: ("grok_build", "m"))
    monkeypatch.setattr(daemon, "_resolve_default_provider", lambda: "ollama")
    monkeypatch.setattr(daemon, "_effective_model", lambda pid: "m")
    assert svcmod._wiki_health_pick_provider(tmp_path) == ("grok_build", "m")
    health.note_failure("grok_build", "resource-exhausted: The model is currently at capacity")
    assert svcmod._wiki_health_pick_provider(tmp_path) == ("ollama", "m")
    health.note_failure("ollama", "resource-exhausted: The model is currently at capacity")
    assert svcmod._wiki_health_pick_provider(tmp_path) is None


async def test_no_provider_is_a_skip_not_a_failed_check(env, monkeypatch):
    svc = env["svc"]
    app_settings.set_curate_usage_cap(5)
    monkeypatch.setattr(daemon, "_wiki_health_model_complete", svcmod._wiki_health_model_complete)
    monkeypatch.setattr(svcmod, "_wiki_health_pick_provider", lambda ws: None)
    await svc.monitor.full_scan()
    await svc.settled()
    st = whw.load_state(env["ws"])
    assert st["verify_failures"] == 0 and st["last_verify_at"] == 0.0


async def test_empty_replies_back_off_and_mark_the_check_unavailable(env):
    svc = env["svc"]
    app_settings.set_curate_usage_cap(5)
    await svc.monitor.full_scan()
    await svc.settled()
    assert len(env["prompts"]) == 1          # the reply was None
    st = whw.load_state(env["ws"])
    assert st["verify_failures"] == 1
    # Ten minutes later the interval is already twenty: no second call.
    st["last_verify_at"] = time.time() - 11 * 60
    whw.save_state(env["ws"], st)
    await svc.evaluate()
    assert len(env["prompts"]) == 1
    st["last_verify_at"] = time.time() - 21 * 60
    whw.save_state(env["ws"], st)
    await svc.evaluate()
    assert len(env["prompts"]) == 2
    st = whw.load_state(env["ws"])
    assert st["verify_failures"] == 2
    assert svc.snapshot(st)["model_check"] == "unavailable"
    # An answer clears it.
    asked = whw.verify_candidates(whw.load_report(env["ws"]), {"verdicts": {}})
    env["replies"].append(json.dumps({"verdicts": [
        {"id": asked[0]["id"], "verdict": "dismiss"}], "missed": []}))
    st["last_verify_at"] = 0.0
    whw.save_state(env["ws"], st)
    await svc.evaluate()
    st = whw.load_state(env["ws"])
    assert st["verify_failures"] == 0
    assert svc.snapshot(st)["model_check"] == "ok"


# a failed fix does not lock its findings -----------------------------


async def _fix_with_outcome(env, monkeypatch, outcome, *, commit):
    app_settings.set_wiki_health_auto_fix(True)
    svc = env["svc"]
    app = env["app"]
    heads = iter(["h0", "h1" if commit else "h0"])
    monkeypatch.setattr(svcmod, "_wiki_head", lambda ws: next(heads, "h1"))

    async def fix(_app, workspace):
        env["fixes"].append(workspace)
        app.setdefault("run_outcomes", {})["run-x"] = outcome
        return "run-x"

    monkeypatch.setattr(daemon, "_wiki_health_start_fix", fix)
    await _scan(svc)
    return whw.load_state(env["ws"])


async def test_failed_fix_with_no_commit_frees_its_findings(env, monkeypatch):
    st = await _fix_with_outcome(
        env, monkeypatch, {"ok": False, "cancelled": False, "error": "capacity"}, commit=False)
    assert st["attempted"] == {} and st["fix"] is None


async def test_failed_fix_after_a_commit_keeps_its_findings_marked(env, monkeypatch):
    st = await _fix_with_outcome(
        env, monkeypatch, {"ok": False, "cancelled": False, "error": "late"}, commit=True)
    assert st["attempted"]


async def test_finished_fix_keeps_its_findings_marked(env, monkeypatch):
    st = await _fix_with_outcome(
        env, monkeypatch, {"ok": True, "cancelled": False, "error": None}, commit=False)
    assert st["attempted"], "a fix that ran to the end is not retried for a week"


async def test_stopped_fix_keeps_its_findings_marked(env, monkeypatch):
    st = await _fix_with_outcome(
        env, monkeypatch, {"ok": False, "cancelled": True, "error": "cancelled"}, commit=False)
    assert st["attempted"]


async def test_failed_fix_waits_for_the_provider_cooldown(env, monkeypatch):
    from switchbay.agents import orchestration_health as health
    health.note_failure("grok_build", "resource-exhausted: The model is currently at capacity")
    st = await _fix_with_outcome(
        env, monkeypatch, {"ok": False, "cancelled": False, "error": "capacity"}, commit=False)
    assert st["fix_not_before"] > time.time()
    n = len(env["fixes"])
    await env["svc"].evaluate()
    assert len(env["fixes"]) == n

