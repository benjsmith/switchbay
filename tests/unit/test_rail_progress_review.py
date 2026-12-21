"""Long rail goals: requested result, progress reviewer, survey, outline,
interface tools and background announcements."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from switchbay import (
    deliverables, interface_skill, progress_review, reports, skillkit, tabstore,
    tools, ui_focus, verbs, workspace_plan,
)


# ── Requested result ─────────────────────────────────────────────────


@pytest.mark.parametrize("text,kind,dest", [
    ("Write an overview report of the whole knowledge base and put it in the library",
     "report", "library"),
    ("Save the overview into the Library", "report", "library"),
    ("Make a report comparing A and B", "report", "reviews"),
    ("Build a slideshow about the results", "slideshow", "slideshows"),
])
def test_expected_names_the_result(text: str, kind: str, dest: str) -> None:
    d = deliverables.expected(text)
    assert d is not None and (d.kind, d.destination) == (kind, dest)


@pytest.mark.parametrize("text", [
    "what does the library say about X?",
    "summarise the report on graph neural networks",
    "how are A and B related?",
])
def test_questions_get_no_contract(text: str) -> None:
    assert deliverables.expected(text) is None


# ── Reviewer pieces ──────────────────────────────────────────────────


def test_parse_decision_reads_json_and_defaults_to_continue() -> None:
    d = progress_review.parse_decision('ok {"decision": "STOP", "reason": "loops", "next": "x"}')
    assert d == {"decision": "stop", "reason": "loops", "next": "x"}
    assert progress_review.parse_decision("not json")["decision"] == "continue"
    assert progress_review.parse_decision('{"decision": "maybe"}')["decision"] == "continue"


def test_done_needs_the_result_on_disk(tmp_path: Path) -> None:
    log = progress_review.RunLog(goal="g", contract=deliverables.Deliverable("report", "library"),
                                 started=time.time() - 5)
    out = progress_review.settle({"decision": "done", "reason": "", "next": ""}, log, tmp_path)
    assert out["decision"] == "continue" and "does not exist" in out["reason"]


def test_review_cadence_by_steps_and_time(tmp_path: Path) -> None:
    cfg = progress_review.ReviewConfig(every_steps=3, every_seconds=60)
    log = progress_review.RunLog(goal="g", contract=None)
    t0 = log.reviewed_at
    assert not log.due(cfg, now=t0 + 1000)  # nothing new yet
    log.add("a", {}, "")
    assert not log.due(cfg, now=t0 + 1)
    assert log.due(cfg, now=t0 + 61)
    log.add("b", {}, ""); log.add("c", {}, "")
    assert log.due(cfg, now=t0 + 1)
    log.mark_reviewed({"decision": "continue", "reason": "", "next": ""}, now=t0 + 2)
    assert not log.due(cfg, now=t0 + 3)


def test_cadence_is_configurable_per_workspace(tmp_path: Path) -> None:
    (tmp_path / ".workbench").mkdir()
    (tmp_path / ".workbench" / "progress-review.json").write_text(
        json.dumps({"every_steps": 4, "every_seconds": 90}))
    cfg = progress_review.load_config(tmp_path)
    assert (cfg.every_steps, cfg.every_seconds) == (4, 90.0)


def test_summary_stays_small_for_a_long_run(tmp_path: Path) -> None:
    log = progress_review.RunLog(goal="g", contract=None)
    for i in range(2000):
        log.add("read_wiki_page", {"page": f"p{i}"}, "x" * 5000)
    text = progress_review.summary(log, tmp_path)
    assert "Steps so far: 2000" in text
    assert len(text) < 8000


# ── Rail loop with a scripted provider ───────────────────────────────


class _Scripted:
    """Agent turns come from `script`; reviewer calls from `verdicts`."""

    PROVIDER = {"default_model": "fake"}
    ID = "openai"
    LABEL = "openai"

    def __init__(self, script, verdicts):
        self.script = list(script)
        self.verdicts = list(verdicts)
        self.agent_calls = 0
        self.review_calls = 0
        self.review_prompts: list[str] = []

    def has_key(self) -> bool:
        return True

    async def chat_stream(self, req):
        from switchbay.llmgateway import base

        if req.system == progress_review.REVIEW_SYSTEM:
            self.review_calls += 1
            self.review_prompts.append(str(req.messages[0]["content"]))
            yield base.TextChunk(text=json.dumps(self.verdicts.pop(0)))
            yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)
            return
        first = str(req.messages[0].get("content")) if req.messages else ""
        if first.startswith("Title the following"):
            # Thread naming: not part of the agent's run.
            yield base.TextChunk(text="Overview")
            yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)
            return
        self.agent_calls += 1
        step = self.script.pop(0)
        if callable(step):
            step = step(req)
        if step[0] == "text":
            yield base.TextChunk(text=step[1])
            yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)
        else:
            yield base.ToolUseChunk(id=f"toolu_{self.agent_calls}", name=step[1], input=step[2])
            yield base.DoneChunk(stop_reason="tool_use", input_tokens=1, output_tokens=1)


def _last_report_id(req) -> str:
    for m in reversed(req.messages):
        c = m.get("content")
        if isinstance(c, list):
            for b in c:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    body = json.loads(b["content"])
                    if body.get("report_id"):
                        return body["report_id"]
    raise AssertionError("no report id")


async def _run(tmp_path: Path, monkeypatch, prov: _Scripted, text: str) -> tuple[Path, list]:
    from switchbay import daemon, llmgateway

    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(reports, "reports_dir", lambda w: tmp_path / "state" / "reports")
    monkeypatch.setattr(llmgateway, "PROVIDERS", {"openai": prov})
    monkeypatch.setattr(llmgateway, "get", lambda pid=None, *_a, **_k: prov)
    sent: list = []
    real = daemon._broadcast

    async def capture(app, msg):
        sent.append(msg)
        await real(app, msg)

    monkeypatch.setattr(daemon, "_broadcast", capture)
    app = daemon.build_app(ws)
    await daemon._dispatch_chat(app, None, text, run_id="run-x",
                                workspace_override=ws, provider_override="openai")
    return ws, sent


GOAL = "Write an overview report of the knowledge base and put it in the library"
_HTML = {"title": "KB overview", "summary": "One line.", "html": "<html><body>x</body></html>"}


@pytest.mark.asyncio
async def test_reviewer_continue_takes_the_agent_to_the_library(tmp_path: Path, monkeypatch) -> None:
    prov = _Scripted(
        script=[
            ("text", "Here is a quick overview in chat."),
            ("tool", "create_report", _HTML),
            lambda req: ("tool", "save_report_to_library", {"report_id": _last_report_id(req)}),
            ("text", "Saved."),
        ],
        verdicts=[{"decision": "continue", "reason": "no report yet", "next": "make the report"}],
    )
    ws, sent = await _run(tmp_path, monkeypatch, prov, GOAL)
    assert (ws / "reports" / "kb-overview" / "index.html").is_file()
    assert (prov.agent_calls, prov.review_calls) == (4, 1)
    assert "Requested result: a report saved in the Library" in prov.review_prompts[0]
    assert "How would you like to continue" not in json.dumps(sent)


@pytest.mark.asyncio
async def test_reviewer_stop_asks_the_user(tmp_path: Path, monkeypatch) -> None:
    prov = _Scripted(
        script=[("text", "I could not find the library.")],
        verdicts=[{"decision": "stop", "reason": "the agent gave up", "next": "use save_report_to_library"}],
    )
    _, sent = await _run(tmp_path, monkeypatch, prov, GOAL)
    blob = json.dumps(sent)
    assert (prov.agent_calls, prov.review_calls) == (1, 1)
    assert "How would you like to continue" in blob
    assert "the agent gave up" in blob


@pytest.mark.asyncio
async def test_no_new_steps_after_continue_is_a_stop(tmp_path: Path, monkeypatch) -> None:
    prov = _Scripted(
        script=[("text", "Done, I think."), ("text", "Still done.")],
        verdicts=[{"decision": "continue", "reason": "", "next": ""}],
    )
    _, sent = await _run(tmp_path, monkeypatch, prov, GOAL)
    assert (prov.agent_calls, prov.review_calls) == (2, 1)
    assert "no new steps since the last prompt" in json.dumps(sent)


@pytest.mark.asyncio
async def test_request_without_a_named_result_is_not_reviewed(tmp_path: Path, monkeypatch) -> None:
    prov = _Scripted(script=[("text", "A and B are linked through C.")], verdicts=[])
    await _run(tmp_path, monkeypatch, prov, "how are A and B related?")
    assert (prov.agent_calls, prov.review_calls) == (1, 0)


@pytest.mark.asyncio
async def test_long_run_results_announce_in_the_background(tmp_path: Path, monkeypatch) -> None:
    reads = [("tool", "list_wiki_pages", {"offset": i}) for i in range(7)]
    spec = {"name": "p", "spec": {"mark": "point", "data": {"values": [{"x": 1}]}}}
    prov = _Scripted(script=[*reads, ("tool", "save_plot", spec), ("text", "ok")], verdicts=[])
    _, sent = await _run(tmp_path, monkeypatch, prov, "survey and plot it")
    arts = [m["value"] for m in sent
            if isinstance(m, dict) and isinstance(m.get("value"), dict)
            and m["value"].get("type") == "artifact"]
    assert arts and arts[-1]["background"] is True


@pytest.mark.asyncio
async def test_short_request_still_switches(tmp_path: Path, monkeypatch) -> None:
    spec = {"name": "p", "spec": {"mark": "point", "data": {"values": [{"x": 1}]}}}
    prov = _Scripted(script=[("tool", "save_plot", spec), ("text", "ok")], verdicts=[])
    _, sent = await _run(tmp_path, monkeypatch, prov, "plot it")
    arts = [m["value"] for m in sent
            if isinstance(m, dict) and isinstance(m.get("value"), dict)
            and m["value"].get("type") == "artifact"]
    assert arts and arts[-1]["background"] is False


# ── Survey and outline ───────────────────────────────────────────────


def _seed(ws: Path) -> None:
    for sec, n in (("concepts", 30), ("entities", 10)):
        d = ws / "wiki" / sec
        d.mkdir(parents=True, exist_ok=True)
        for i in range(n):
            link = "[[concepts/c0]]" if i else ""
            (d / f"{sec[0]}{i}.md").write_text(
                f"---\ntitle: {sec} {i}\ntype: {"concept" if sec == "concepts" else "entity"}\n---\n{link} (vault:raw/s{i % 4}.md)\n")
    (ws / "wiki" / "lonely.md").write_text("---\ntitle: Lonely\ntype: note\n---\nalone\n")


def test_kb_survey_covers_the_whole_wiki(tmp_path: Path) -> None:
    _seed(tmp_path)
    out = tools.execute("kb_survey", tmp_path, {})
    assert isinstance(out, dict)
    assert out["total_pages"] == 41
    assert out["by_type"] == {"concept": 30, "entity": 10, "note": 1}
    secs = {s["section"]: s for s in out["sections"]}
    assert secs["concepts"]["pages"] == 30 and secs["entities"]["pages"] == 10
    assert secs["concepts"]["read_first"][0]["page"] == "wiki/concepts/c0.md"
    assert out["orphans"] >= 1 and "wiki/lonely.md" in out["orphan_examples"]
    assert out["distinct_sources_cited"] == 4


def test_outline_is_kept_in_the_work_plan_and_ticked(tmp_path: Path) -> None:
    workspace_plan.write_work_plan(tmp_path, "# Work plan\n\n- keep this line")
    out = tools.execute("set_outline", tmp_path, {"title": "KB overview",
                                                  "sections": ["Concepts", "Entities"]})
    assert isinstance(out, dict) and out["total"] == 2 and out["done"] == 0
    out = tools.execute("tick_outline", tmp_path, {"section": "concepts"})
    assert isinstance(out, dict) and out["done"] == 1
    text = (workspace_plan.plan_root(tmp_path) / "work-plan.md").read_text()
    assert "- keep this line" in text and "- [x] Concepts" in text and "- [ ] Entities" in text
    bad = tools.execute("tick_outline", tmp_path, {"section": "Nope"})
    assert isinstance(bad, dict) and bad["ok"] is False
    log = progress_review.RunLog(goal="g", contract=None)
    assert "Outline: 1/2 sections done; left: Entities" in progress_review.summary(log, tmp_path)


# ── Interface ────────────────────────────────────────────────────────


def test_ui_state_reports_tabs_and_the_active_one(tmp_path: Path) -> None:
    (tmp_path / "wiki").mkdir()
    ui_focus.save(tmp_path, "tabs", {"active_id": "library", "active_kind": "library",
                                     "active_title": "Library", "mode": "power"})
    out = tools.execute("ui_state", tmp_path, {})
    assert isinstance(out, dict)
    assert {"kind": "library", "id": "library", "title": "Library"} in out["tabs"]
    assert out["active"]["kind"] == "library"


def test_open_tab_only_focuses_existing_tabs(tmp_path: Path) -> None:
    (tmp_path / "wiki").mkdir()
    ok = tools.execute("open_tab", tmp_path, {"tab": "Library"})
    assert isinstance(ok, dict) and ok["ok"] and ok["kind"] == "library"
    missing = tools.execute("open_tab", tmp_path, {"tab": "reviews"})
    assert isinstance(missing, dict) and missing["ok"] is False
    assert "open_reviews" in missing["error"]


@pytest.mark.asyncio
async def test_after_ui_tool_navigates_and_reopens(tmp_path: Path, monkeypatch) -> None:
    from switchbay import daemon

    sent: list = []

    async def capture(_app, msg):
        sent.append(msg)

    monkeypatch.setattr(daemon, "_broadcast", capture)
    monkeypatch.setattr(daemon, "_hello_payload", lambda app: {"type": "hello"})
    monkeypatch.setattr(daemon, "_is_focused_workspace", lambda app, ws: True)
    await daemon._after_ui_tool({}, tmp_path, "open_tab", {"tab": "agents"}, None)
    assert sent[-1]["value"]["tab_kind"] == "agents" if "value" in sent[-1] else sent[-1]["tab_kind"] == "agents"
    await daemon._after_ui_tool({}, tmp_path, "open_reviews", {}, None)
    from switchbay import modestore
    mode_path = modestore.existing_mode_path(tmp_path)
    assert mode_path is not None
    assert "report" in [t.get("kind") for t in json.loads(
        mode_path.read_text())["tabs"]]


def test_interface_skill_lists_every_slash_command(tmp_path: Path) -> None:
    sk = skillkit.get_skill(tmp_path, interface_skill.NAME)
    assert sk is not None and sk.source == "builtin"
    for v in {v.name for v in verbs.REGISTRY.values()}:
        assert f"- /{v}" in sk.body
    assert "save_report_to_library" in sk.body and "Reviews (kind report)" in sk.body


@pytest.mark.asyncio
async def test_review_call_asks_the_provider_for_no_tools(tmp_path):
    from switchbay import llmgateway

    seen = []

    class _Provider:
        async def chat_stream(self, req):
            seen.append(req)
            yield llmgateway.TextChunk(text='{"decision": "continue", "reason": "ok", "next": ""}')

    log = progress_review.RunLog(goal="summarise the wiki", contract=None)
    log.add("read_wiki_page", {"path": "a.md"}, "text")
    d = await progress_review.review(_Provider(), None, log, tmp_path)
    assert d["decision"] == "continue"
    assert seen[0].no_tools is True
    assert seen[0].tools is None
