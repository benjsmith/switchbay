"""RCA standing desk, packages, and slash seating."""

from __future__ import annotations

from pathlib import Path

from switchbay.agents.orchestration import plan_from_decision
from switchbay.agents import orchestration_policy as policy
from switchbay.httpapi.desk_runtime import _desk_spec
from switchbay.kernel import (
    DESK_RCA, RCA_FAMILY, RCA_GATHER_ID,
    choose_desk, get_package, looks_like_diagnostic, packages_for_desk,
    pick_auto_hires, pick_family_hires,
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
