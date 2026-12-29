"""RCA standing desk, packages, and slash seating."""

from __future__ import annotations

from pathlib import Path

import pytest

from switchbay.agents.orchestration import plan_from_decision
from switchbay.agents import orchestration_policy as policy
from switchbay.httpapi.desk_runtime import _desk_spec
from switchbay.kernel import (
    DESK_RCA, RCA_FAMILY, RCA_GATHER_ID, RESEARCH_ID,
    choose_desk, get_package, looks_like_diagnostic, needs_outside_sources,
    packages_for_desk, pick_auto_hires, pick_family_hires,
)
from switchbay.kernel.packages import (
    RCA_CAUSES_ID, RCA_CHECK_ID, RCA_FINDINGS_ID,
)


def _avail():
    return [
        ("anthropic", "claude-opus-4"),
        ("gemini", "gemini-3.8-flash"),
        ("mlx", "qwen2.5-7b"),
    ]


def test_rca_slash_always_seats_the_desk():
    assert choose_desk(command="rca") == DESK_RCA
    assert choose_desk(task_kind="rca") == DESK_RCA
    assert choose_desk(command="rca", text="why checkout latency rose") == DESK_RCA
    spec = _desk_spec("rca")
    assert spec is not None
    assert spec["desk_id"] == "rca"
    assert spec["slash"] == "rca"
    assert spec["task_kind"] == "rca"


def test_rca_packages_are_typed_jobs():
    assert packages_for_desk("rca") == RCA_FAMILY
    for package_id in RCA_FAMILY:
        pkg = get_package(package_id)
        assert pkg is not None
        assert pkg.family == "rca"
        assert "rca" in pkg.desks
    causes = get_package(RCA_CAUSES_ID)
    assert causes is not None
    assert "propose_wiki_page" in causes.tools
    findings = get_package(RCA_FINDINGS_ID)
    assert findings is not None
    assert "create_report" in findings.tools
    gather = get_package(RCA_GATHER_ID)
    check = get_package(RCA_CHECK_ID)
    assert gather is not None and check is not None
    assert "propose_wiki_page" not in gather.tools
    assert "propose_wiki_page" not in check.tools


def test_rca_plan_hires_the_investigation_family(tmp_path: Path):
    feat = policy.extract_features("why checkout latency rose")
    decision = policy.decide(feat)
    hires = pick_family_hires(
        "why checkout latency rose",
        preference=decision.preference,
        chief=("anthropic", "claude-opus-4"),
        workspace=tmp_path,
        available=_avail(),
        denied=[],
        chief_tools=["search_wiki"],
        family=RCA_FAMILY,
        staff_desk=True,
    )
    assert [h.package_id for h in hires] == list(RCA_FAMILY)
    plan = plan_from_decision(
        "why checkout latency rose",
        decision, [],
        task_kind="rca",
        project_hires=[h.to_dict() for h in hires],
        workspace=tmp_path,
        available=_avail(),
        denied=[],
    )
    assert plan.strategy == "rca"
    assert [n.role for n in plan.nodes] == list(RCA_FAMILY)
    by_role = {n.role: n for n in plan.nodes}
    assert by_role[RCA_GATHER_ID].dependencies == []
    assert by_role[RCA_CAUSES_ID].dependencies == [f"pkg-{RCA_GATHER_ID}"]
    assert by_role[RCA_CHECK_ID].dependencies == [f"pkg-{RCA_CAUSES_ID}"]
    assert by_role[RCA_FINDINGS_ID].dependencies == [f"pkg-{RCA_CHECK_ID}"]


def test_auto_diagnostic_ask_hires_rca_packages(tmp_path: Path):
    assert looks_like_diagnostic("why checkout latency rose")
    assert not looks_like_diagnostic("summarize the weekly notes")
    hires = pick_auto_hires(
        "why checkout latency rose",
        preference=0.5,
        chief=("anthropic", "claude-opus-4"),
        workspace=tmp_path,
        available=_avail(),
        denied=[],
        chief_tools=["search_wiki"],
    )
    assert [h.package_id for h in hires] == list(RCA_FAMILY)
    assert choose_desk(text="why checkout latency rose") != DESK_RCA


def test_rca_hires_research_when_outside_sources_are_needed():
    assert needs_outside_sources("check the vendor note and the public incident write-up")
    assert not needs_outside_sources("latency")
    feat = policy.extract_features("why checkout latency rose after the vendor note")
    decision = policy.decide(feat)
    plan = plan_from_decision(
        "why checkout latency rose after the vendor note",
        decision, [],
        task_kind="rca",
        project_hires=[
            {"package_id": RESEARCH_ID},
            {"package_id": RCA_GATHER_ID},
            {"package_id": RCA_CAUSES_ID},
            {"package_id": RCA_CHECK_ID},
            {"package_id": RCA_FINDINGS_ID},
        ],
    )
    assert [n.role for n in plan.nodes] == [
        RESEARCH_ID, RCA_GATHER_ID, RCA_CAUSES_ID, RCA_CHECK_ID, RCA_FINDINGS_ID,
    ]
    by_role = {n.role: n for n in plan.nodes}
    assert "research_search" in by_role[RESEARCH_ID].tools
    assert "research_fetch" in by_role[RESEARCH_ID].tools
    assert by_role[RCA_GATHER_ID].dependencies == [f"pkg-{RESEARCH_ID}"]
    assert by_role[RCA_CAUSES_ID].dependencies == [f"pkg-{RCA_GATHER_ID}"]
    assert by_role[RCA_CHECK_ID].dependencies == [f"pkg-{RCA_CAUSES_ID}"]
    assert by_role[RCA_FINDINGS_ID].dependencies == [f"pkg-{RCA_CHECK_ID}"]


async def _capture_plan(monkeypatch, text: str, *, command: str | None, task_kind: str | None):
    from types import SimpleNamespace
    from switchbay import daemon
    from switchbay.agents import orchestration
    from switchbay.llmgateway import base

    executed: list = []

    async def fake_execute(plan, **_kw):
        executed.append(plan)
        return SimpleNamespace(
            ok=True, cancelled=False, output="ok", results=[],
            telemetry={"stop_reason": None}, error=None,
        )

    async def noop(*_a, **_k):
        return None

    class Prov:
        ID = "grok_build"
        LABEL = "Grok Build"
        DEFAULT_MODEL = "grok-4.7"
        PROVIDER = {"id": "grok_build", "default_model": "grok-4.7", "category": "subscription"}

        def has_key(self):
            return True

        async def chat_stream(self, req):
            yield base.TextChunk(text="ok")
            yield base.DoneChunk(stop_reason="end_turn")

    monkeypatch.setattr(orchestration, "execute", fake_execute)
    monkeypatch.setattr(daemon, "_chat_notice", noop)
    monkeypatch.setattr(daemon, "_broadcast", noop)
    monkeypatch.setattr(daemon, "_append_event", lambda *a, **k: None)
    monkeypatch.setattr(daemon, "_remember_run_workspace", lambda *a, **k: None)
    monkeypatch.setattr(daemon, "_remember_run_thread", lambda *a, **k: None)
    monkeypatch.setattr(daemon, "_finish_desk", lambda *a, **k: None)
    monkeypatch.setattr(daemon, "_stream_parent_reply", noop)
    monkeypatch.setattr(daemon, "_effective_model", lambda *_a, **_k: "grok-4.7")
    monkeypatch.setattr("switchbay.conversations.new_thread", lambda *_a, **_k: "th")
    monkeypatch.setattr("switchbay.llmgateway.get", lambda *_a, **_k: Prov())
    monkeypatch.setattr(daemon, "_keyed_provider_count", lambda: 1)
    monkeypatch.setattr(
        "switchbay.llmgateway.list_providers",
        lambda: [{"id": "grok_build", "has_key": True, "category": "subscription"}],
    )
    monkeypatch.setattr("switchbay.agents.fanout.append_to_rail_log", lambda *a, **k: None)
    monkeypatch.setattr("switchbay.agents.fanout.write_summary", lambda *a, **k: None)
    return executed


@pytest.mark.asyncio
async def test_short_rca_brief_plans_the_investigation_family(tmp_path: Path, monkeypatch):
    from switchbay import daemon

    executed = await _capture_plan(monkeypatch, "latency", command="rca", task_kind="rca")
    app = {
        "workspace": tmp_path, "runs": {}, "run_ws": {}, "ws_clients": set(),
        "thread_id": "th", "thread_kind": "structured-agent",
    }
    rid = await daemon._dispatch_auto(
        app, None, "latency",
        workspace_override=tmp_path,
        provider_override="grok_build",
        model_override="grok-4.7",
        command="rca",
        task_kind="rca",
    )
    assert rid
    assert executed
    assert [n.role for n in executed[0].nodes] == list(RCA_FAMILY)


@pytest.mark.asyncio
async def test_rca_outside_source_brief_plans_research(tmp_path: Path, monkeypatch):
    from switchbay import daemon

    text = "why checkout latency rose after the vendor note"
    executed = await _capture_plan(monkeypatch, text, command="rca", task_kind="rca")
    app = {
        "workspace": tmp_path, "runs": {}, "run_ws": {}, "ws_clients": set(),
        "thread_id": "th", "thread_kind": "structured-agent",
    }
    rid = await daemon._dispatch_auto(
        app, None, text,
        workspace_override=tmp_path,
        provider_override="grok_build",
        model_override="grok-4.7",
        command="rca",
        task_kind="rca",
    )
    assert rid
    assert executed
    roles = [n.role for n in executed[0].nodes]
    assert roles == [RESEARCH_ID, *RCA_FAMILY]
    by_role = {n.role: n for n in executed[0].nodes}
    assert "research_search" in by_role[RESEARCH_ID].tools
    assert "research_fetch" in by_role[RESEARCH_ID].tools
    assert by_role[RCA_GATHER_ID].dependencies == [f"pkg-{RESEARCH_ID}"]


@pytest.mark.asyncio
async def test_short_auto_diagnostic_plans_the_rca_family(tmp_path: Path, monkeypatch):
    from switchbay import daemon

    executed = await _capture_plan(monkeypatch, "root cause", command=None, task_kind=None)
    app = {
        "workspace": tmp_path, "runs": {}, "run_ws": {}, "ws_clients": set(),
        "thread_id": "th", "thread_kind": "structured-agent",
    }
    rid = await daemon._dispatch_auto(
        app, None, "root cause",
        workspace_override=tmp_path,
        provider_override="grok_build",
        model_override="grok-4.7",
    )
    assert rid
    assert executed
    assert [n.role for n in executed[0].nodes] == list(RCA_FAMILY)
    by_role = {n.role: n for n in executed[0].nodes}
    assert by_role[RCA_GATHER_ID].dependencies == []
    assert by_role[RCA_CAUSES_ID].dependencies == [f"pkg-{RCA_GATHER_ID}"]
    assert by_role[RCA_CHECK_ID].dependencies == [f"pkg-{RCA_CAUSES_ID}"]
    assert by_role[RCA_FINDINGS_ID].dependencies == [f"pkg-{RCA_CHECK_ID}"]
