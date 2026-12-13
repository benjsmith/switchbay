"""Progress reviewer for long rail runs and okstratr's final node.

A long goal ("survey the whole wiki, write an overview report, put it in
the Library") should run until the requested result exists, for as long
as the agent is making progress. The reviewer is a short, separate model
call. It reads a compact summary of the run (the goal, the requested
result and whether it exists yet, and the recent steps with clipped
results), never the full transcript, and returns one decision:

* `continue` keep prompting the agent toward the goal;
* `done` the requested result is verified;
* `stop` the agent is stuck, off track, or not making progress
  efficiently. The user gets a short status and is asked how to proceed.

`done` is only accepted when the requested result exists on disk, so a
model cannot talk its way past the check. Cadence is per workspace in
`.workbench/progress-review.json` (`every_steps`, `every_seconds`).
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import deliverables

DECISIONS = ("continue", "done", "stop")
DEFAULT_EVERY_STEPS = 12
DEFAULT_EVERY_SECONDS = 300.0
# Steps listed in the reviewer's summary; older ones are only counted.
SUMMARY_STEPS = 20
_CLIP = 160

REVIEW_SYSTEM = """\
You review the progress of another agent working on a user's goal. You
get a summary of the goal, the requested result, whether that result
exists yet, and the agent's recent steps. Decide one of:
  continue - it is making progress toward the goal; keep going.
  done     - the requested result exists and meets the goal.
  stop     - it is stuck, repeating itself, off track, or wasting effort.
Reply with ONLY a JSON object, no prose around it:
{"decision": "continue|done|stop", "reason": "<one sentence>",
 "next": "<the single most useful next step, or empty>"}
"""


@dataclass
class ReviewConfig:
    every_steps: int = DEFAULT_EVERY_STEPS
    every_seconds: float = DEFAULT_EVERY_SECONDS


def load_config(workspace: Path) -> ReviewConfig:
    p = workspace / ".workbench" / "progress-review.json"
    cfg = ReviewConfig()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return cfg
    if not isinstance(raw, dict):
        return cfg
    try:
        cfg.every_steps = max(1, int(raw.get("every_steps", cfg.every_steps)))
    except (TypeError, ValueError):
        pass
    try:
        cfg.every_seconds = max(10.0, float(raw.get("every_seconds", cfg.every_seconds)))
    except (TypeError, ValueError):
        pass
    return cfg


@dataclass
class Step:
    tool: str
    args: str
    result: str
    ok: bool = True


@dataclass
class RunLog:
    """What the reviewer needs: goal, requested result, recent steps."""

    goal: str
    contract: deliverables.Deliverable | None
    started: float = field(default_factory=time.time)
    steps: list[Step] = field(default_factory=list)
    reviewed_at_step: int = 0
    reviewed_at: float = field(default_factory=time.time)
    decisions: list[dict[str, str]] = field(default_factory=list)

    def add(self, tool: str, args: Any, result: Any, ok: bool = True) -> None:
        self.steps.append(Step(tool, _clip(args), _clip(result), ok))

    def due(self, cfg: ReviewConfig, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        new = len(self.steps) - self.reviewed_at_step
        if new <= 0:
            return False
        return new >= cfg.every_steps or now - self.reviewed_at >= cfg.every_seconds

    def mark_reviewed(self, decision: dict[str, str], now: float | None = None) -> None:
        self.reviewed_at_step = len(self.steps)
        self.reviewed_at = time.time() if now is None else now
        self.decisions.append(decision)


def _clip(value: Any) -> str:
    if isinstance(value, str):
        s = value
    else:
        try:
            s = json.dumps(value, default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            s = str(value)
    s = " ".join(s.split())
    return s if len(s) <= _CLIP else s[:_CLIP] + "…"


def summary(log: RunLog, workspace: Path, *, final_text: str = "") -> str:
    """Compact text for the reviewer: bounded however long the run is."""
    lines = [f"Goal: {log.goal.strip()[:1200]}"]
    if log.contract is not None:
        have = deliverables.found(log.contract, workspace, log.started)
        lines.append(f"Requested result: {log.contract.describe()}")
        lines.append(
            "Exists now: " + (", ".join(str(h.get("title") or h.get("slug")) for h in have[:5])
                              if have else "no")
        )
    else:
        lines.append("Requested result: none named; judge against the goal.")
    try:
        from . import workspace_plan
        ol = workspace_plan.outline(workspace)
    except Exception:  # noqa: BLE001
        ol = {"total": 0}
    if ol.get("total"):
        left = [i["section"] for i in ol["items"] if not i["done"]]
        lines.append(
            f"Outline: {ol['done']}/{ol['total']} sections done"
            + (f"; left: {', '.join(left[:8])}" if left else "")
        )
    n = len(log.steps)
    failed = sum(1 for s in log.steps if not s.ok)
    counts: dict[str, int] = {}
    for s in log.steps:
        counts[s.tool] = counts.get(s.tool, 0) + 1
    lines.append(
        f"Steps so far: {n} ({failed} failed). By tool: "
        + ", ".join(f"{k}×{v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:12])
    )
    if log.decisions:
        last = log.decisions[-1]
        lines.append(f"Previous review: {last.get('decision')} ({last.get('reason', '')[:160]})")
    lines.append(f"Last {min(n, SUMMARY_STEPS)} steps:")
    for i, s in enumerate(log.steps[-SUMMARY_STEPS:], start=max(1, n - SUMMARY_STEPS + 1)):
        mark = "" if s.ok else " [failed]"
        lines.append(f"  {i}. {s.tool}({s.args}) -> {s.result}{mark}")
    if final_text.strip():
        lines.append(f"Agent's latest message: {_clip(final_text)}")
    return "\n".join(lines)


_JSON = re.compile(r"\{.*\}", re.S)


def parse_decision(text: str) -> dict[str, str]:
    """Reviewer reply -> {decision, reason, next}. Unparseable -> continue
    with the reason saying so (the next review, or the backstop, still
    bounds the run)."""
    m = _JSON.search(text or "")
    data: Any = None
    if m:
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            data = None
    if not isinstance(data, dict):
        return {"decision": "continue", "reason": "review reply was not readable", "next": ""}
    d = str(data.get("decision") or "").strip().lower()
    if d not in DECISIONS:
        d = "continue"
    return {
        "decision": d,
        "reason": str(data.get("reason") or "").strip()[:300],
        "next": str(data.get("next") or "").strip()[:300],
    }


def settle(decision: dict[str, str], log: RunLog, workspace: Path) -> dict[str, str]:
    """Apply the checks a model cannot override.

    * done needs the requested result on disk; otherwise it becomes
      continue, with the reason saying why.
    * with no requested result, the agent stopping on its own is done.
    """
    out = dict(decision)
    if out["decision"] == "done" and log.contract is not None:
        if deliverables.missing(log.contract, workspace, log.started):
            out["decision"] = "continue"
            out["reason"] = (
                f"reviewer said done, but {log.contract.describe()} does not exist yet"
            )
    return out


async def review(
    provider: Any, model: str | None, log: RunLog, workspace: Path,
    *, final_text: str = "",
) -> dict[str, str]:
    """One reviewer call. Returns the settled decision."""
    from . import llmgateway

    req = llmgateway.ChatRequest(
        messages=[{"role": "user", "content": summary(log, workspace, final_text=final_text)}],
        model=model,
        system=REVIEW_SYSTEM,
        tools=None,
        workspace=str(workspace),
        max_tokens=300,
        no_tools=True,
    )
    parts: list[str] = []
    try:
        async for ev in provider.chat_stream(req):
            if isinstance(ev, llmgateway.TextChunk):
                parts.append(ev.text or "")
    except Exception as exc:  # noqa: BLE001
        return settle({
            "decision": "continue",
            "reason": f"review call failed: {str(exc)[:160]}",
            "next": "",
        }, log, workspace)
    return settle(parse_decision("".join(parts)), log, workspace)


def continue_prompt(log: RunLog, decision: dict[str, str]) -> str:
    want = log.contract.describe() if log.contract is not None else "the goal"
    how = ""
    if log.contract is not None and log.contract.kind == "report" and log.contract.destination == "library":
        how = (" Make the report with create_report, then call "
               "save_report_to_library with the report_id it returned.")
    nxt = f" Suggested next step: {decision['next']}" if decision.get("next") else ""
    return (
        f"(progress review: continue) The task is not finished: {want} "
        f"is still needed. Carry on from where you are.{how}{nxt}"
    )


def stop_status(log: RunLog, workspace: Path, decision: dict[str, str]) -> str:
    """Short status for the user when the run stops without the result."""
    done_tools: dict[str, int] = {}
    for s in log.steps:
        if s.ok:
            done_tools[s.tool] = done_tools.get(s.tool, 0) + 1
    did = ", ".join(f"{k} ×{v}" for k, v in sorted(done_tools.items(), key=lambda kv: -kv[1])[:6])
    lines = ["Paused: this looks stuck, so I stopped instead of carrying on."]
    lines.append(f"What was done: {len(log.steps)} steps" + (f" ({did})." if did else "."))
    if log.contract is not None:
        lines.append(deliverables.not_finished(log.contract, workspace, log.started)
                     .split("\n", 1)[-1])
    lines.append(f"Why it looks stuck: {decision.get('reason') or 'no progress since the last review'}.")
    if decision.get("next"):
        lines.append(f"Suggested next step: {decision['next']}")
    lines.append("How would you like to continue? You can say go on, narrow the goal, or point me at what to fix.")
    return "\n".join(lines)
