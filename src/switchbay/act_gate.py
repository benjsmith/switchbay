"""Approval cards for one Act step.

A step that may run returns no stop result. A denial, a limit, or a
hard deny returns the result the batch should report.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import act_tiers
from .act_record import (
    COMMIT_CARDS_PER_HOUR,
    COMMITS_PER_SITE_PER_DAY,
    _site_policy,
    cards_this_hour,
    commits_today,
    note_card,
)
from .act_transport import Host


def _turn():
    from .act_browser import current_turn
    return current_turn()


def _card(workspace: Path, tool: str, payload: dict[str, Any]):
    from .act_browser import request_card
    return request_card(workspace, tool, payload)


def _local_cap() -> int | None:
    turn = _turn()
    if not turn.provider:
        return None
    from . import act_policy
    why = act_policy.unfit(turn.provider, turn.model)
    if why is not None and why.code == "local-observe-move":
        return act_tiers.TIER_MOVE
    return None


def _stopped(tier: int, decision: str, error: str) -> tuple[dict[str, Any], str]:
    return {"ok": False, "error": error, "tier": tier, "decision": decision}, ""


def _over_limit(workspace: Path, limit: str, host_name: str, tier: int) -> tuple[dict[str, Any], str] | None:
    decision, reason, _approval = _card(workspace, "act_limit", {
        "limit": limit, "host": host_name,
    })
    if decision == "approve":
        return None
    return _stopped(tier, "limit", reason or f"Paused: {limit}.")


def _gate_commit(workspace: Path, step: dict[str, Any], target: dict[str, Any], page_url: str, tier: act_tiers.Tier) -> tuple[dict[str, Any] | None, str]:
    host_name = tier.host or act_tiers.host_of(page_url)
    if cards_this_hour(workspace) >= COMMIT_CARDS_PER_HOUR:
        paused = _over_limit(workspace, "commit-cards-per-hour", host_name, tier.level)
        if paused is not None:
            return paused
    if host_name and commits_today(workspace, host_name) >= COMMITS_PER_SITE_PER_DAY:
        paused = _over_limit(workspace, "commits-per-site-per-day", host_name, tier.level)
        if paused is not None:
            return paused
    note_card(workspace)
    decision, reason, approval = _card(
        workspace, "act_commit", _card_payload(step, target, page_url, tier),
    )
    if decision != "approve":
        return _stopped(tier.level, "deny", reason or "commit denied")
    return None, approval


def _gate_new_host(workspace: Path, host: Host, step: dict[str, Any], target: dict[str, Any], run_id: str, tier: act_tiers.Tier) -> tuple[dict[str, Any] | None, str]:
    decision, reason, approval = _card(workspace, "act_navigate", {
        "host": tier.host,
        "url": step.get("url") or target.get("href") or "",
        "intent": step.get("intent") or "",
    })
    if decision != "approve":
        return _stopped(tier.level, "deny", reason or "navigation denied")
    host.allow(run_id, tier.host)
    return None, approval


def _gate_change(workspace: Path, step: dict[str, Any], target: dict[str, Any], tier: act_tiers.Tier) -> tuple[dict[str, Any] | None, str]:
    decision, reason, approval = _card(workspace, "act_change", {
        "host": tier.host,
        "verb": str(step.get("verb") or ""),
        "role": target.get("role") or "",
        "name": target.get("name") or "",
        "intent": step.get("intent") or "",
    })
    if decision != "approve":
        return _stopped(tier.level, "deny", reason or "change denied")
    return None, approval


def _gate_step(
    workspace: Path,
    host: Host,
    step: dict[str, Any],
    target: dict[str, Any],
    page_url: str,
    run_id: str,
) -> tuple[dict[str, Any] | None, str]:
    """Return ``(stop_result, approval_id)``. None means the step may run."""
    from . import permissions

    merged = {**step, "name": target.get("name") or "", "target": target}
    denied = permissions.hard_deny_reason("act_step", merged)
    if denied:
        return _stopped(act_tiers.TIER_NEVER, "deny", denied)
    tier = act_tiers.classify(
        step, target=target, page_url=page_url,
        allowed_hosts=host.allowed_hosts(run_id),
        policy=_site_policy(workspace),
    )
    cap = _local_cap()
    if cap is not None and tier.level > cap:
        from . import act_policy
        text = act_policy.warning_text(
            _turn().provider, _turn().model,
            browser=True, computer=False,
        )
        return _stopped(tier.level, "deny", text or "Local models are limited to observe and move.")
    if act_tiers.TIER_COMMIT <= tier.level < act_tiers.TIER_NEVER:
        return _gate_commit(workspace, step, target, page_url, tier)
    if tier.new_host:
        return _gate_new_host(workspace, host, step, target, run_id, tier)
    if tier.level == act_tiers.TIER_CHANGE:
        return _gate_change(workspace, step, target, tier)
    return None, ""


def _card_payload(step: dict[str, Any], target: dict[str, Any], page_url: str, tier: act_tiers.Tier) -> dict[str, Any]:
    values = step.get("values") if isinstance(step.get("values"), dict) else {}
    if target.get("password"):
        values = {"value": "masked"}
    elif step.get("text") and not target.get("password"):
        values = {**values, "text": step.get("text")}
    return {
        "host": tier.host,
        "url": page_url,
        "verb": step.get("verb") or "",
        "role": target.get("role") or "",
        "name": target.get("name") or "",
        "intent": step.get("intent") or "",
        "values": values,
    }

