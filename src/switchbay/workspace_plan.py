"""Workspace charter / work-plan / log — plan-assist inside a wiki.

Distinct from ``.curator/log.md`` (CE curator journal) and the rail
event log. These three files live under ``.workbench/plan/``:

  * charter.md — stable goals and invariants (year-scale)
  * work-plan.md — current tasks and next steps
  * workspace-log.md — append-only decisions and progress

The rail agent may edit the work-plan, append the log, and propose
charter changes (those land in Reviews).
"""

from __future__ import annotations

from typing import Any

from datetime import date
from pathlib import Path

from . import atomicio

PLAN_DIR = Path(".workbench") / "plan"

_CHARTER = """# Charter

Stable goals and invariants for this workspace. Year-scale. Edit rarely;
proposed changes go through Reviews.

## Do
- Keep the wiki sourced and linked.
- Prefer small, reversible steps.

## Do not
- Delete sourced wiki pages.
- Mix curator notes (`.curator/log.md`) into this file.

## Goals
- (year goals go here)
"""

_WORK_PLAN = """# Work plan

Current tasks and next steps. The agent updates this as work moves.

## Now
- 

## Next
- 

## Waiting
- 
"""

_LOG = """# Workspace log

Append-only. Decisions, progress, and why. Not the curator log
(`.curator/log.md`) and not the rail transcript.

"""


def plan_root(workspace: Path) -> Path:
    return Path(workspace) / PLAN_DIR


def ensure(workspace: Path) -> Path:
    """Create the three files if missing. Never overwrite."""
    root = plan_root(workspace)
    root.mkdir(parents=True, exist_ok=True)
    seeds = {
        "charter.md": _CHARTER,
        "work-plan.md": _WORK_PLAN,
        "workspace-log.md": _LOG,
    }
    for name, body in seeds.items():
        p = root / name
        if not p.is_file():
            atomicio.write_text_atomic(p, body)
    return root


def read_all(workspace: Path) -> dict[str, str]:
    ensure(workspace)
    root = plan_root(workspace)
    out: dict[str, str] = {}
    for name in ("charter.md", "work-plan.md", "workspace-log.md"):
        try:
            out[name] = (root / name).read_text(encoding="utf-8")
        except OSError:
            out[name] = ""
    return out


def write_work_plan(workspace: Path, text: str) -> None:
    ensure(workspace)
    atomicio.write_text_atomic(plan_root(workspace) / "work-plan.md", text.rstrip() + "\n")


def append_log(workspace: Path, text: str) -> None:
    ensure(workspace)
    p = plan_root(workspace) / "workspace-log.md"
    try:
        cur = p.read_text(encoding="utf-8")
    except OSError:
        cur = _LOG
    stamp = date.today().isoformat()
    block = text.strip()
    if not block:
        return
    if not block.startswith("##"):
        block = f"## {stamp}\n{block}"
    atomicio.write_text_atomic(p, cur.rstrip() + "\n\n" + block + "\n")


# ── Working outline (a checklist inside work-plan.md) ──────────────
# A long write-up keeps its outline in the work plan so progress
# survives a restart and the progress reviewer can see it. The block
# sits between two markers; the rest of the plan is never touched.

_OUT_START = "<!-- outline:start -->"
_OUT_END = "<!-- outline:end -->"


def _read_work_plan(workspace: Path) -> str:
    try:
        return (plan_root(workspace) / "work-plan.md").read_text(encoding="utf-8")
    except OSError:
        return ""


def _split_outline(text: str) -> tuple[str, str, str]:
    a = text.find(_OUT_START)
    b = text.find(_OUT_END, a + 1) if a >= 0 else -1
    if a < 0 or b < 0:
        return text, "", ""
    return text[:a], text[a + len(_OUT_START):b], text[b + len(_OUT_END):]


def outline(workspace: Path) -> dict[str, Any]:
    """Current outline: title, items with done flags, counts."""
    _, body, _ = _split_outline(_read_work_plan(workspace))
    title = ""
    items: list[dict[str, Any]] = []
    for line in body.splitlines():
        s = line.strip()
        if s.startswith("## "):
            title = s[3:].strip()
        elif s.startswith("- [ ] ") or s.lower().startswith("- [x] "):
            items.append({"section": s[6:].strip(), "done": s[3] in "xX"})
    done = sum(1 for i in items if i["done"])
    return {"title": title, "items": items, "done": done, "total": len(items)}


def _write_outline(workspace: Path, title: str, items: list[dict[str, Any]]) -> None:
    before, _, after = _split_outline(_read_work_plan(workspace))
    lines = [_OUT_START, f"## {title or 'Outline'}"]
    lines += [f"- [{'x' if i['done'] else ' '}] {i['section']}" for i in items]
    lines.append(_OUT_END)
    block = "\n".join(lines)
    head = before.rstrip()
    tail = after.strip()
    text = (head + "\n\n" if head else "") + block + ("\n\n" + tail if tail else "")
    write_work_plan(workspace, text)


def set_outline(workspace: Path, title: str, sections: list[str]) -> dict[str, Any]:
    clean = [str(s).strip() for s in sections if str(s).strip()]
    _write_outline(workspace, title, [{"section": s, "done": False} for s in clean])
    return outline(workspace)


def tick_outline(workspace: Path, section: str) -> dict[str, Any] | None:
    cur = outline(workspace)
    want = section.strip().casefold()
    hit = next((i for i in cur["items"] if i["section"].casefold() == want), None)
    if hit is None:
        hit = next((i for i in cur["items"] if want and want in i["section"].casefold()), None)
    if hit is None:
        return None
    hit["done"] = True
    _write_outline(workspace, cur["title"], cur["items"])
    return outline(workspace)


# ── Rail tools ──────────────────────────────────────────────────────


def _read_plan(workspace: Path, _payload: dict) -> dict:
    files = read_all(workspace)
    return {"ok": True, "files": files, "dir": str(plan_root(workspace))}


def _write_plan(workspace: Path, payload: dict) -> dict:
    text = str(payload.get("text") or "")
    if not text.strip():
        return {"ok": False, "error": "text is required"}
    write_work_plan(workspace, text)
    return {"ok": True, "path": str(plan_root(workspace) / "work-plan.md")}


def _set_outline(workspace: Path, payload: dict) -> dict:
    raw = payload.get("sections")
    if isinstance(raw, str):
        raw = [ln.strip("-* \t") for ln in raw.splitlines()]
    if not isinstance(raw, list) or not [s for s in raw if str(s).strip()]:
        return {"ok": False, "error": "sections must be a non-empty list"}
    cur = set_outline(workspace, str(payload.get("title") or ""), [str(s) for s in raw])
    return {"ok": True, **cur}


def _tick_outline(workspace: Path, payload: dict) -> dict:
    sec = str(payload.get("section") or "")
    cur = tick_outline(workspace, sec)
    if cur is None:
        have = [i["section"] for i in outline(workspace)["items"]]
        return {"ok": False, "error": f"no outline section {sec!r}", "sections": have}
    return {"ok": True, **cur}


def _append_wlog(workspace: Path, payload: dict) -> dict:
    text = str(payload.get("text") or "")
    if not text.strip():
        return {"ok": False, "error": "text is required"}
    append_log(workspace, text)
    return {"ok": True, "path": str(plan_root(workspace) / "workspace-log.md")}


def _propose_charter(workspace: Path, payload: dict) -> dict:
    from . import proposals
    text = str(payload.get("text") or payload.get("body") or "")
    if not text.strip():
        return {"ok": False, "error": "text is required"}
    ensure(workspace)
    e = proposals.add(
        workspace, op="edit", kind="note", title="Charter",
        body=text, path=proposals.CHARTER_REL,
    )
    return {
        "ok": True, "proposal_id": e["id"], "path": e["path"],
        "note": "Charter written provisionally — shows in Reviews. "
        "Reject restores the previous charter.",
    }


def register_tools() -> None:
    from .tools import Tool, register
    register(Tool(
        name="read_workspace_plan",
        description=(
            "Read this workspace's charter.md, work-plan.md, and "
            "workspace-log.md (under .workbench/plan/). Distinct from "
            ".curator/log.md and the rail transcript."
        ),
        input_schema={"type": "object", "properties": {}},
        handler=_read_plan,
    ))
    register(Tool(
        name="update_work_plan",
        description=(
            "Overwrite .workbench/plan/work-plan.md with the current "
            "task list and next steps."
        ),
        input_schema={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        handler=_write_plan,
    ))
    register(Tool(
        name="set_outline",
        description=(
            "Write the working outline for a long write-up into the work "
            "plan as a checklist (replaces any earlier outline; the rest "
            "of the plan is kept). Use after kb_survey, before writing."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "sections": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["sections"],
        },
        handler=_set_outline,
    ))
    register(Tool(
        name="tick_outline",
        description=(
            "Mark one outline section done once it is written. Returns "
            "how many sections are left."
        ),
        input_schema={
            "type": "object",
            "properties": {"section": {"type": "string"}},
            "required": ["section"],
        },
        handler=_tick_outline,
    ))
    register(Tool(
        name="append_workspace_log",
        description=(
            "Append a dated entry to .workbench/plan/workspace-log.md "
            "(decisions and progress). Not the curator log."
        ),
        input_schema={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        handler=_append_wlog,
    ))
    register(Tool(
        name="propose_charter_edit",
        description=(
            "Propose an edit to .workbench/plan/charter.md (year-scale "
            "goals). Writes provisionally; the change lands in Reviews. "
            "Reject restores the previous charter. Do not silently "
            "overwrite the charter with update_work_plan."
        ),
        input_schema={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        handler=_propose_charter,
    ))
