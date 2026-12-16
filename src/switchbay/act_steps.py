"""One Act batch: resolve, replay, gate, act, record.

A step ends as ran, expect, error, deny, limit, or recorded.
The batch stops at the first of those that is not ran.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

OutcomeKind = Literal["ran", "expect", "error", "deny", "limit", "recorded"]

from . import act_tiers
from .act_record import (
    _public_key,
    _site_policy,
    audit,
    expire_shots,
    mark_step,
    mask_tree,
    note_commit,
    shot_path,
    too_fast,
    tree_diff,
    write_recording,
)
from .act_transport import Host, _host, _resolve_ref
from .act_gate import _gate_step

MAX_STEPS = 8
INCOMPLETE = (
    "This action may already have happened. Observe the page before deciding."
)


def _turn():
    from .act_browser import current_turn
    return current_turn()


def _card(workspace: Path, tool: str, payload: dict[str, Any]):
    from .act_browser import request_card
    return request_card(workspace, tool, payload)


def _page_note() -> str:
    from .act_browser import PAGE_NOTE
    return PAGE_NOTE


def _browser_on(workspace: Path) -> bool:
    from .act_browser import browser_enabled
    return browser_enabled(workspace)


def _gone() -> bool:
    from .act_browser import client_gone
    return client_gone()


def _pixel_target(host: Host, step: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    """What a coordinate click would land on, including an iframe src."""
    out = dict(target)
    try:
        hit = host.call("hit", {"x": step.get("x"), "y": step.get("y")})
    except RuntimeError:
        hit = {"found": False}
    if not isinstance(hit, dict) or not hit.get("found"):
        out["unresolved"] = True
        return out
    src = str(hit.get("src") or "")
    if src:
        out["frame"] = src
    if act_tiers._CAPTCHA_FRAME.search(src):
        out["captcha"] = True
    return out


def _merge_inspect(target: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    """Href, submit and password come from the live element. The ref stays."""
    out = dict(target)
    if extra.get("href"):
        out["href"] = extra["href"]
    if extra.get("submit"):
        out["submit"] = True
    if extra.get("password"):
        out["password"] = True
        out["value"] = ""
    if extra.get("frame"):
        out["frame"] = extra["frame"]
    if extra.get("popup"):
        out["popup"] = True
    if extra.get("form"):
        out["form"] = extra["form"]
    return out


def _action_key(
    verb: str,
    page_url: str,
    target: dict[str, Any],
    values: dict[str, Any],
) -> dict[str, Any]:
    url = str(target.get("href") or page_url or "")
    masked = dict(values)
    if target.get("password"):
        masked = {"value": "masked"}
    return {
        "verb": verb,
        "origin": act_tiers.host_of(url) or act_tiers.host_of(page_url),
        "path": _path_of(url or page_url),
        "role": str(target.get("role") or ""),
        "name": str(target.get("name") or ""),
        "form": str(target.get("form") or ""),
        "sibling": int(target.get("sibling") or 0),
        "values": masked,
    }


def _path_of(url: str) -> str:
    from urllib.parse import urlparse
    raw = url or ""
    if raw and "://" not in raw:
        raw = "https://" + raw
    try:
        return urlparse(raw).path or "/"
    except ValueError:
        return "/"


def _ledger(workspace: Path):
    turn = _turn()
    if not (turn.run_id and turn.attempt and turn.thread_id):
        return None
    from . import tool_calls
    return tool_calls.Ledger(workspace, turn.run_id, turn.attempt)


def _earlier_step(ledger: Any, key: dict[str, Any]) -> dict[str, Any] | None:
    """An earlier attempt's row for this action, if one was written."""
    if ledger is None:
        return None
    return ledger.take("act_step", key)


def _record_step(ledger: Any, key: dict[str, Any]) -> str:
    """Write the stable-key row. Call after approval and before the action."""
    if ledger is None:
        return ""
    turn = _turn()
    ref = f"act-{uuid.uuid4().hex[:12]}"
    ledger.record(turn.thread_id, "act_step", key, ref)
    return ref


def _finish_record(workspace: Path, ref: str, output: dict[str, Any]) -> None:
    if not ref:
        return
    turn = _turn()
    if not turn.thread_id:
        return
    from . import conversations
    conversations.append_event(
        workspace, turn.thread_id, "tool_result", "act step",
        source="act", actor="act_step", ref_id=ref, run_id=turn.run_id,
        payload={"ok": bool(output.get("ok", True)), "output": output, "hide_from_rail": True},
    )


def _under_workspace(workspace: Path, raw: str) -> bool:
    try:
        Path(raw).resolve().relative_to(workspace.resolve())
    except (OSError, ValueError):
        return False
    return True


def _expect_ok(expect: dict[str, Any], url: str, tree: list[dict[str, Any]]) -> bool:
    kind = str(expect.get("kind") or "")
    value = str(expect.get("value") or "")
    if kind == "url":
        return value in (url or "")
    if kind == "text":
        needle = value.lower()
        return any(
            needle in str(node.get("name") or "").lower()
            or needle in str(node.get("value") or "").lower()
            for node in tree
        )
    if kind == "role":
        role = str(expect.get("role") or "")
        name = str(expect.get("name") or "")
        return any(
            str(node.get("role") or "") == role
            and (not name or str(node.get("name") or "") == name)
            for node in tree
        )
    return False


def _take_step(workspace: Path) -> dict[str, Any] | None:
    """Count one step toward the per-seat rate. None when it may run."""
    seat = _turn().seat or "rail"
    if too_fast(seat):
        decision, reason, _approval = _card(workspace, "act_limit", {
            "limit": "steps-per-second",
            "seat": seat,
        })
        if decision != "approve":
            return {
                "ok": False,
                "error": reason or "Paused: 10 steps per second.",
                "decision": "limit",
            }
    mark_step(seat)
    return None


def _off() -> dict[str, Any]:
    return {"ok": False, "error": "Browser use is off for this workspace."}


def _snapshot(host: Host, *, depth: int = 0, screenshot: str = "") -> dict[str, Any]:
    payload: dict[str, Any] = {"depth": depth}
    if screenshot:
        payload["screenshot_path"] = screenshot
    try:
        data = host.call("snapshot", payload)
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc), "tree": [], "url": ""}
    tree = data.get("tree") if isinstance(data.get("tree"), list) else []
    data["tree"] = mask_tree([node for node in tree if isinstance(node, dict)])
    data["content_trust"] = "page"
    data["note"] = _page_note()
    return data


def _parse_steps(payload: dict[str, Any]) -> list[dict[str, Any]] | str:
    raw = payload.get("steps")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return "steps must be a JSON array"
    if not isinstance(raw, list):
        return "steps must be an array"
    if len(raw) > MAX_STEPS:
        return f"a batch can hold {MAX_STEPS} steps"
    steps: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, str):
            try:
                item = json.loads(item)
            except json.JSONDecodeError:
                return "each step must be an object"
        if not isinstance(item, dict):
            return "each step must be an object"
        steps.append(item)
    return steps


@dataclass
class StepOutcome:
    """How one step ended: ran, expect, error, deny, limit, or recorded."""

    kind: OutcomeKind
    row: dict[str, Any]
    stop: bool
    page_url: str = ""
    diff: list[dict[str, Any]] | None = None


def _halt(kind: OutcomeKind, row: dict[str, Any], page_url: str = "") -> StepOutcome:
    return StepOutcome(kind, row, True, page_url)


def _run_batch(workspace: Path, payload: dict[str, Any]) -> dict[str, Any]:
    if not _browser_on(workspace):
        return _off()
    parsed = _parse_steps(payload)
    if isinstance(parsed, str):
        return {"ok": False, "error": parsed}
    host = _host(workspace)
    turn = _turn()
    ledger = _ledger(workspace)
    results: list[dict[str, Any]] = []
    stopped_at: int | None = None
    stop_reason = ""
    last_diff: list[dict[str, Any]] = []
    page_url = ""
    for index, step in enumerate(parsed):
        outcome = _one_step(workspace, host, turn, ledger, index, step)
        results.append(outcome.row)
        if outcome.page_url:
            page_url = outcome.page_url
        if outcome.diff is not None:
            last_diff = outcome.diff
        if outcome.stop:
            stopped_at = index
            stop_reason = outcome.kind
            break
    expire_shots(workspace)
    return {
        "ok": stop_reason not in {"error", "deny", "limit"},
        "content_trust": "page",
        "note": _page_note(),
        "stopped_at": stopped_at,
        "stop_reason": stop_reason or None,
        "steps": results,
        "diff": last_diff,
        "url": page_url,
    }


def _one_step(workspace: Path, host: Host, turn: Any, ledger: Any, index: int, step: dict[str, Any]) -> StepOutcome:
    verb = str(step.get("verb") or "").strip().lower()
    if not verb:
        return _halt("error", {"index": index, "ok": False, "error": "step needs a verb"})
    paused = _take_step(workspace)
    if paused is not None:
        return _halt("limit", {"index": index, "verb": verb, **paused})
    started = time.monotonic()
    ready = _resolve_step(workspace, host, turn, index, verb, step)
    if isinstance(ready, StepOutcome):
        return ready
    page_url, tree, target, tier, key = ready
    replayed = _replay_step(workspace, turn, ledger, index, verb, tier, key, started, page_url)
    if replayed is not None:
        return replayed
    blocked = _before_gate(workspace, index, verb, step, tier, page_url)
    if blocked is not None:
        return blocked
    stop, approval = _gate_step(workspace, host, step, target, page_url, turn.run_id or "")
    if stop is not None:
        kind = str(stop.get("decision") or "deny")
        _log_step(workspace, turn, tier, "browser", kind, key, started, approval)
        return _halt(kind, {"index": index, "verb": verb, **stop}, page_url)
    if _gone():
        # The card may have been approved after the seat dropped.
        # The action has not run, so a retry may ask again.
        _log_step(workspace, turn, tier, "browser", "error", key, started, approval)
        return _halt("error", {
            "index": index, "verb": verb, "ok": False, "tier": tier.level,
            "error": "the seat disconnected",
        }, page_url)
    return _act_step(
        workspace, host, turn, ledger, index, verb, step, target, tier, key,
        tree, page_url, started, approval,
    )


def _resolve_step(
    workspace: Path, host: Host, turn: Any, index: int, verb: str, step: dict[str, Any],
) -> StepOutcome | tuple[Any, ...]:
    landed = _page_url(host)
    if act_tiers._own_daemon(landed):
        _leave_own_ui(host)
        blocked = act_tiers.Tier(act_tiers.TIER_NEVER, False, "", False, ("rule:own-ui",))
        _log_step(workspace, turn, blocked, "browser", "deny", {}, time.monotonic(), "")
        return _halt("deny", {
            "index": index, "verb": verb, "ok": False,
            "tier": act_tiers.TIER_NEVER, "decision": "deny",
            "error": act_tiers.OWN_UI,
        })
    before = _snapshot(host)
    if before.get("ok") is False and before.get("error"):
        return _halt("error", {"index": index, "ok": False, "error": before.get("error")})
    page_url = str(before.get("url") or "")
    tree = before.get("tree") or []
    seat = turn.seat or "rail"
    if seat not in host.bound:
        host.remember(tree, seat)
    target, ref_error = _resolve_ref(host, tree, str(step.get("ref") or ""), seat)
    if ref_error:
        return _halt("error", {"index": index, "verb": verb, "ok": False, "error": ref_error})
    aimed = _aim(host, step, verb, target)
    if isinstance(aimed, str):
        return _halt("error", {
            "index": index, "verb": verb, "ok": False, "tier": 0, "error": aimed,
        })
    target = mask_tree([aimed])[0] if aimed else {}
    tier = act_tiers.classify(
        step, target=target, page_url=page_url,
        allowed_hosts=host.allowed_hosts(turn.run_id or ""),
        policy=_site_policy(workspace),
    )
    key = _action_key(verb, page_url, target, _values(step, target))
    return page_url, tree, target, tier, key


def _aim(host: Host, step: dict[str, Any], verb: str, target: dict[str, Any]) -> dict[str, Any] | str:
    """Hit-test a pixel click, and refuse a bad URL before any card."""
    if step.get("x") is not None and step.get("y") is not None and not step.get("ref"):
        target = _pixel_target(host, step, target)
    if verb == "navigate":
        blocked = act_tiers.bad_navigation(str(step.get("url") or ""))
        if blocked:
            return blocked
    if target.get("ref"):
        info = host.call("inspect", {"ref": str(target.get("ref"))})
        if isinstance(info.get("target"), dict):
            target = _merge_inspect(target, info["target"])
    return target


def _replay_step(
    workspace: Path, turn: Any, ledger: Any, index: int, verb: str,
    tier: act_tiers.Tier, key: dict[str, Any], started: float, page_url: str,
) -> StepOutcome | None:
    if tier.level < act_tiers.TIER_MOVE:
        return None
    taken = _earlier_step(ledger, key)
    if taken is None:
        return None
    recorded = taken.get("result") if isinstance(taken.get("result"), dict) else {}
    output = recorded.get("output") if isinstance(recorded.get("output"), dict) else {}
    _log_step(workspace, turn, tier, "browser", "recorded", key, started, "")
    return _halt("recorded", {
        "index": index,
        "verb": verb,
        "ok": True,
        "skipped": True,
        "tier": tier.level,
        "note": INCOMPLETE if taken.get("result") is None else "",
        "recorded": output,
    }, page_url)


def _before_gate(
    workspace: Path, index: int, verb: str, step: dict[str, Any],
    tier: act_tiers.Tier, page_url: str,
) -> StepOutcome | None:
    files = step.get("files") if isinstance(step.get("files"), list) else []
    if verb == "upload" and (not files or not all(_under_workspace(workspace, str(item)) for item in files)):
        return _halt("error", {
            "index": index, "ok": False,
            "error": "upload files must stay inside the workspace",
        }, page_url)
    if _gone():
        return _halt("error", {
            "index": index, "verb": verb, "ok": False, "tier": tier.level,
            "error": "the seat disconnected",
        }, page_url)
    return None


def _act_step(
    workspace: Path, host: Host, turn: Any, ledger: Any, index: int, verb: str,
    step: dict[str, Any], target: dict[str, Any], tier: act_tiers.Tier,
    key: dict[str, Any], tree: list[dict[str, Any]], page_url: str,
    started: float, approval: str,
) -> StepOutcome:
    files = step.get("files") if isinstance(step.get("files"), list) else []
    ref = _record_step(ledger, key) if tier.level >= act_tiers.TIER_MOVE else ""
    acted, rung, shot, n = _send_act(host, workspace, turn, verb, step, target, tier, files)
    landed = str(acted.get("url") or "") or _page_url(host)
    if act_tiers._own_daemon(landed):
        return _left_own_ui(
            workspace, turn, tier, key, index, verb, ref, rung, started, approval, landed,
        )
    after = _snapshot(host)
    after_tree = after.get("tree") or []
    page_url = str(after.get("url") or page_url)
    diff = tree_diff(tree, after_tree)
    if tier.level >= act_tiers.TIER_COMMIT:
        note_commit(workspace, tier.host or act_tiers.host_of(page_url))
    expect = step.get("expect") if isinstance(step.get("expect"), dict) else None
    expect_failed = bool(expect) and not _expect_ok(expect, page_url, after_tree)
    ok = acted.get("ok") is not False and not expect_failed
    if tier.new_host and ok:
        host.allow(turn.run_id or "", tier.host)
    from . import act_browser
    act_browser._finish_record(workspace, ref, {
        "ok": ok, "verb": verb, "tier": tier.level,
        "host": tier.host, "approval_id": approval,
    })
    decision = "error" if acted.get("ok") is False else ("expect" if expect_failed else "ran")
    used = str(acted.get("rung") or rung)
    write_recording(workspace, turn.thread_id, n, {
        "tier": tier.level, "rung": used, "key": _public_key(key),
        "decision": decision, "diff": diff, "shot": shot, "at": time.time(),
    })
    _log_step(workspace, turn, tier, used, decision, key, started, approval)
    return StepOutcome(decision, {
        "index": index, "verb": verb, "ok": ok, "tier": tier.level, "rung": used,
        "error": acted.get("error") or ("expectation failed" if expect_failed else ""),
    }, stop=not ok, page_url=page_url, diff=diff)


def _left_own_ui(
    workspace: Path, turn: Any, tier: act_tiers.Tier, key: dict[str, Any],
    index: int, verb: str, ref: str, rung: str, started: float, approval: str,
    landed: str,
) -> StepOutcome:
    """The step landed on Switch Bay. Leave, and do not keep acting."""
    host = _host(workspace)
    _leave_own_ui(host)
    if tier.level >= act_tiers.TIER_COMMIT:
        note_commit(workspace, tier.host or act_tiers.host_of(landed))
    from . import act_browser
    act_browser._finish_record(workspace, ref, {
        "ok": False, "verb": verb, "tier": act_tiers.TIER_NEVER,
        "host": tier.host, "approval_id": approval,
    })
    _log_step(workspace, turn, tier, rung, "deny", key, started, approval)
    return StepOutcome("deny", {
        "index": index, "verb": verb, "ok": False,
        "tier": act_tiers.TIER_NEVER, "decision": "deny",
        "error": act_tiers.OWN_UI,
    }, stop=True, page_url="about:blank")


def _page_url(host: Host) -> str:
    try:
        data = host.call("url", {})
    except RuntimeError:
        return ""
    if not isinstance(data, dict) or data.get("ok") is False:
        return ""
    return str(data.get("url") or "")


def _leave_own_ui(host: Host) -> None:
    """Leave Switch Bay's own UI. The agent must not stay on that origin."""
    try:
        host.call("leave", {})
    except RuntimeError:
        return


def _send_act(
    host: Host, workspace: Path, turn: Any, verb: str, step: dict[str, Any],
    target: dict[str, Any], tier: act_tiers.Tier, files: list[Any],
) -> tuple[dict[str, Any], str, str, int]:
    rung = "pixels" if step.get("x") is not None and step.get("y") is not None and not step.get("ref") else "browser"
    host.step_n += 1
    n = host.step_n
    shot = str(shot_path(workspace, turn.thread_id, n)) if tier.level >= act_tiers.TIER_CHANGE else ""
    try:
        acted = host.call("act", {
            "verb": verb,
            "ref": target.get("ref") or "",
            "text": step.get("text") or "",
            "key": step.get("key") or "",
            "url": step.get("url") or "",
            "value": step.get("value") or "",
            "files": [str(item) for item in files],
            "x": step.get("x"),
            "y": step.get("y"),
            "dy": step.get("dy"),
            "ms": step.get("ms"),
            "screenshot_path": shot,
        })
    except RuntimeError as exc:
        acted = {"ok": False, "error": str(exc)}
    return acted if isinstance(acted, dict) else {"ok": False, "error": "bad result"}, rung, shot, n


def _values(step: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    if target.get("password"):
        return {"value": "masked"}
    values = step.get("values") if isinstance(step.get("values"), dict) else {}
    if step.get("text"):
        return {**values, "text": step.get("text")}
    if step.get("value"):
        return {**values, "value": step.get("value")}
    return dict(values)


def _log_step(
    workspace: Path,
    turn: Any,
    tier: act_tiers.Tier,
    rung: str,
    decision: str,
    key: dict[str, Any],
    started: float,
    approval: str,
) -> None:
    audit(workspace, {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "tier": tier.level,
        "rung": rung,
        "key": _public_key(key) if key else {},
        "decision": decision,
        "approval_id": approval,
        "duration_ms": int((time.monotonic() - started) * 1000),
        "seat": turn.seat,
        "thread": turn.thread_id,
    })

