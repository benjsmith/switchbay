"""Wiki health in the daemon: the monitor, the model check, the fix.

One `HealthService` follows the active workspace. After every check it
stores the report, asks one cheap model call about the findings the
checker could not settle, and then either starts a targeted curate in
the background (automatic fixes on and no curate usage cap) or puts an
approval card on the rail (the default, and always when a cap is set).
The pure decisions live in
`switchbay.wiki_health_watch`; this module does the I/O.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from aiohttp import web

from switchbay import app_settings, curate_usage, llmgateway, modestore, protocol
from switchbay.agents import orchestration_health as orch_health
from switchbay import wiki_health_watch as whw
from switchbay.httpapi._ns import _daemon_ns

log = logging.getLogger("switchbay.wiki_health")

TICK_S = 30.0
VERIFY_TIMEOUT_S = 120.0
_ALLOWED_CATEGORIES = ("subscription", "local")


def _wiki_head(workspace: Path) -> str:
    """The wiki's current commit, or "" when it has none or is not a git repo."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(Path(workspace) / "wiki"), "rev-parse", "--verify", "-q", "HEAD"],
            capture_output=True, text=True, timeout=30.0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _wiki_health_curate_active(app: web.Application, workspace: Path) -> bool:
    """Any curate run, or a seated Curate desk still working, here."""
    ws = str(workspace)
    for rec in (app.get("runs") or {}).values():
        if rec.get("workspace") != ws:
            continue
        if rec.get("command") == "curate" or rec.get("task_kind") == "curation":
            task = rec.get("task")
            if task is None or not task.done():
                return True
    try:
        from switchbay import kernel as sbk
        rec = sbk.get(workspace, sbk.DESK_CURATE)
        if rec is not None and rec.state == sbk.STATE_WORKING:
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _wiki_health_pick_provider(workspace: Path) -> tuple[str, str | None] | None:
    """The model for the check: the cheap ("trivial") rung, else the
    model curate uses, else the default. Only subscription or local
    providers qualify unless the settings allow a paid API key."""
    allow_api = app_settings.get_wiki_health_model_check_allow_api()
    cands: list[tuple[str | None, str | None]] = []
    cands.append(modestore.resolve_for_difficulty(workspace, "trivial"))
    try:
        cands.append(_daemon_ns._ce_action_provider(workspace))
    except Exception:  # noqa: BLE001
        pass
    try:
        pid = _daemon_ns._resolve_default_provider()
        cands.append((pid, _daemon_ns._effective_model(pid) if pid else None))
    except Exception:  # noqa: BLE001
        pass
    for pid, model in cands:
        if not pid:
            continue
        try:
            prov = llmgateway.get(pid)
        except llmgateway.ProviderError:
            continue
        category = str(prov.PROVIDER.get("category") or "")
        if category not in _ALLOWED_CATEGORIES and not allow_api:
            continue
        try:
            if not prov.has_key():
                continue
        except Exception:  # noqa: BLE001
            continue
        if not orch_health.is_available(pid):
            continue   # on a cooldown after a failure: not worth a call
        return pid, model
    return None


class ModelCheckSkipped(Exception):
    """No provider to ask right now (none allowed, or all cooling down).
    Not a failed call: it does not count toward the back-off."""


async def _wiki_health_model_complete(workspace: Path, prompt: str) -> str | None:
    """One completion on the picked provider. Raises ModelCheckSkipped when
    there is no provider to ask, and returns None when the call fails.
    It is a judgement call, so CLI providers run it with no tools (no MCP,
    hooks, shell or file access). Patched in tests."""
    picked = await asyncio.to_thread(_wiki_health_pick_provider, workspace)
    if picked is None:
        raise ModelCheckSkipped("no allowed provider is available")
    pid, model = picked
    provider = llmgateway.get(pid)
    max_tokens = whw.VERIFY_MAX_TOKENS
    if pid == "mlx":
        from switchbay import localllm
        cfg = localllm.load_config() or {}
        port = int(cfg.get("port") or localllm.PORT)
        if localllm.mlx_needs_token_restart(port, want=max_tokens):
            await localllm.ensure_mlx_token_budget({}, cfg)
            await localllm.wait_healthy(timeout_s=30, port=port)
        cap = localllm.mlx_running_max_tokens(port)
        if cap is not None and cap < max_tokens:
            max_tokens = cap
    req = llmgateway.ChatRequest(
        messages=[{"role": "user", "content": prompt}],
        model=model or provider.PROVIDER.get("default_model"),
        max_tokens=max_tokens,
        reasoning_effort=_daemon_ns._effort_for(pid, model, "background"),
        temperature=0.0,
        workspace=str(workspace),
        reasoning=False,
        no_tools=True,
    )
    out = ""

    async def _run() -> None:
        nonlocal out
        async for ev in provider.chat_stream(req):
            if isinstance(ev, llmgateway.TextChunk):
                out += ev.text
            if isinstance(ev, llmgateway.DoneChunk):
                break

    try:
        await asyncio.wait_for(_run(), timeout=VERIFY_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001
        log.info("wiki health model check failed on %s: %s", pid, exc)
        try:
            orch_health.note_failure(pid, str(exc))
        except Exception:  # noqa: BLE001
            pass
        return None
    return out


async def _wiki_health_start_fix(app: web.Application, workspace: Path) -> str | None:
    """Seat the Curate desk and run one targeted wave. Patched in tests."""
    spec = _daemon_ns._desk_spec("curate")
    if spec is None:
        return None
    _daemon_ns._seat_desk_now(workspace, spec, "health")
    return await _daemon_ns._run_desk(app, spec, prompt="health", workspace=workspace)


class HealthService:
    def __init__(self, app: web.Application, workspace: Path, *, monitor: whw.HealthMonitor | None = None):
        self.app = app
        self.workspace = Path(workspace)
        self.monitor = monitor or whw.HealthMonitor(self.workspace, self.on_checked)
        self.monitor.on_checked = self.on_checked
        self._lock = asyncio.Lock()
        self._report: dict[str, Any] = {}
        self._changed: list[str] = []
        self._curate_seen_at = 0.0
        self._last_status: dict[str, Any] | None = None
        self._tick_task: asyncio.Task | None = None
        self._fix_task: asyncio.Task | None = None
        self._eval_task: asyncio.Task | None = None
        self._again = False

    async def start(self) -> None:
        self._report = await asyncio.to_thread(whw.load_report, self.workspace)
        await self.monitor.start()
        self._tick_task = asyncio.create_task(self._tick_loop())

    async def stop(self) -> None:
        # A fix already started is a curate run of its own; it goes on.
        for name in ("_tick_task", "_eval_task"):
            t = getattr(self, name)
            setattr(self, name, None)
            if t is not None:
                t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
        await self.monitor.stop()

    def kick(self) -> None:
        """Evaluate soon, off the monitor's path: the model check can take
        a while and must not hold up the next file check."""
        self._again = True
        if self._eval_task is None or self._eval_task.done():
            self._eval_task = asyncio.create_task(self._eval_loop())

    async def _eval_loop(self) -> None:
        while self._again:
            self._again = False
            try:
                await self.evaluate()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("wiki health evaluation failed")

    async def settled(self) -> None:
        """Wait for queued evaluations (tests, and the check endpoint)."""
        while self._eval_task is not None and not self._eval_task.done():
            await self._eval_task

    async def _tick_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(TICK_S)
                try:
                    await self.evaluate()
                except Exception:  # noqa: BLE001
                    log.exception("wiki health tick failed")
        except asyncio.CancelledError:
            return

    # checks ------------------------------------------------------------

    async def on_checked(self, report: dict[str, Any], info: dict[str, Any]) -> None:
        self._report = report
        await asyncio.to_thread(whw.save_report, self.workspace, report)
        if not info.get("full"):
            # Pages written while a curate runs are its own writes; only
            # pages someone else changed go to the model check.
            if not _daemon_ns._wiki_health_curate_active(self.app, self.workspace):
                wiki = self.workspace / "wiki"
                for p in info.get("paths") or []:
                    try:
                        rel = Path(p).relative_to(wiki).as_posix()
                    except ValueError:
                        continue
                    if rel in self.monitor.index.pages and rel not in self._changed:
                        self._changed.append(rel)
                self._changed = self._changed[-whw.VERIFY_MAX_PAGES:]
        self.kick()

    async def evaluate(self) -> None:
        async with self._lock:
            await self._evaluate()

    async def _evaluate(self) -> None:
        if not self._report:
            return
        now = time.time()
        active = _daemon_ns._wiki_health_curate_active(self.app, self.workspace)
        if active:
            self._curate_seen_at = now
        state = await asyncio.to_thread(whw.load_state, self.workspace)
        if self.monitor.ready:
            await asyncio.to_thread(whw.refresh_model_found, self.monitor.index, state)
        whw.prune_state(state, self._report, now=now)
        if app_settings.get_wiki_health_model_check() and not active:
            await self._verify(state, now)
        plan = whw.plan_fix(
            self._report, state,
            cap=app_settings.get_curate_usage_cap(),
            used_today=curate_usage.runs_today(now=now),
            curate_active=active,
            last_curate_end=self._curate_seen_at,
            now=now,
            auto_fix=app_settings.get_wiki_health_auto_fix(),
        )
        if plan.action == "auto":
            await self._start(state, plan.findings, now=now, approved=False)
        elif plan.action == "ask":
            await self._ask(state, plan.findings, now=now)
        elif plan.action in ("none", "capped") and state.get("pending"):
            pend = state["pending"]
            live = {str(f.get("id")) for f in plan.findings}
            if plan.action == "none" or not live & set(pend.get("ids") or []):
                state["pending"] = None
                await self._broadcast_resolved(str(pend.get("id")), "resolved")
        await asyncio.to_thread(whw.save_state, self.workspace, state)
        await self._broadcast_status(state)

    async def _verify(self, state: dict[str, Any], now: float) -> None:
        asked = whw.verify_candidates(self._report, state)
        changed = list(self._changed)
        if not asked and not changed:
            return
        if now - float(state.get("last_verify_at") or 0.0) < whw.verify_interval(state):
            return
        if whw.model_check_unavailable(state):
            # Keep the unavailable status; retry only on the capped interval.
            if now - float(state.get("last_verify_at") or 0.0) < whw.VERIFY_MAX_INTERVAL_S:
                return
        if not self.monitor.ready:
            return
        prompt = whw.build_verify_prompt(self.workspace, asked, changed)
        previous = state.get("last_verify_at")
        state["last_verify_at"] = now
        try:
            reply = await _daemon_ns._wiki_health_model_complete(self.workspace, prompt)
        except ModelCheckSkipped as exc:
            state["last_verify_at"] = previous
            log.debug("wiki health model check skipped: %s", exc)
            return
        if reply is None or not reply.strip():
            state["verify_failures"] = int(state.get("verify_failures") or 0) + 1
            log.info("wiki health model check returned nothing (%d in a row)",
                     state["verify_failures"])
            return
        state["verify_failures"] = 0
        self._changed = []
        parsed = whw.parse_verify_reply(reply)
        res = whw.apply_verify(self.monitor.index, state, asked, parsed, now=now)
        _daemon_ns._log_event(
            self.app, "wiki_health",
            f"model check: {res['confirmed']} confirmed, {res['dismissed']} dismissed, "
            f"{res['missed']} missed links found",
            source="wiki_health", actor="system", payload=res,
        )

    # fixes -------------------------------------------------------------

    def _record_fix(self, state: dict[str, Any], findings: list[dict[str, Any]], now: float) -> None:
        for f in findings:
            state["attempted"][str(f.get("id"))] = now
        state["last_fix_at"] = now
        state["fix"] = {"started": now, "findings": findings}

    async def _start(self, state: dict[str, Any], findings: list[dict[str, Any]], *,
                     now: float, approved: bool) -> None:
        self._record_fix(state, findings, now)
        await asyncio.to_thread(whw.save_state, self.workspace, state)
        summary = whw.summarize(findings)
        how = "approved" if approved else "automatic fixes are on"
        text = (f"Wiki health: fixing {summary['total']} "
                f"{'issue' if summary['total'] == 1 else 'issues'} on {summary['pages']} "
                f"{'page' if summary['pages'] == 1 else 'pages'} in the background ({how}): "
                f"{summary['text']}.")
        await _daemon_ns._broadcast(self.app, protocol.notice(
            text, kind="wiki_health", workspace=str(self.workspace)))
        _daemon_ns._log_event(self.app, "wiki_health", text, source="wiki_health",
                              actor="user" if approved else "system",
                              payload={"ids": [f.get("id") for f in findings]})
        self._fix_task = asyncio.create_task(self._run_fix(findings))

    async def _run_fix(self, findings: list[dict[str, Any]] | None = None) -> None:
        head_before = await asyncio.to_thread(_wiki_head, self.workspace)
        run_id: str | None = None
        failed = False
        try:
            run_id = await _daemon_ns._wiki_health_start_fix(self.app, self.workspace)
            failed = run_id is None
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("wiki health fix failed to start in %s", self.workspace)
            failed = True
        if run_id is not None:
            outcome = (self.app.get("run_outcomes") or {}).pop(run_id, None) or {}
            failed = outcome.get("ok") is False and not outcome.get("cancelled")
        if failed and findings:
            await self._release(findings, head_before)

    async def _release(self, findings: list[dict[str, Any]], head_before: str) -> None:
        """A fix that failed and left no commit in the wiki did not try
        its findings: they are offered again once the provider that failed
        is back, instead of waiting out the week a started fix gets."""
        head_now = await asyncio.to_thread(_wiki_head, self.workspace)
        if head_now != head_before:
            return
        async with self._lock:
            state = await asyncio.to_thread(whw.load_state, self.workspace)
            for f in findings:
                state["attempted"].pop(str(f.get("id")), None)
            state["fix"] = None
            resume = orch_health.earliest_resume_at()
            if resume is not None:
                state["fix_not_before"] = resume
            await asyncio.to_thread(whw.save_state, self.workspace, state)
        log.info("wiki health fix failed with no wiki commit; its %d findings are open again",
                 len(findings))
        self.kick()

    async def _ask(self, state: dict[str, Any], findings: list[dict[str, Any]], *, now: float) -> None:
        ids = [str(f.get("id")) for f in findings]
        pend = state.get("pending")
        if isinstance(pend, dict) and pend.get("ids") == ids:
            return
        if isinstance(pend, dict):
            await self._broadcast_resolved(str(pend.get("id")), "superseded")
        cap = app_settings.get_curate_usage_cap()
        pend = {
            "id": f"wh-{uuid.uuid4().hex[:10]}",
            "created": now,
            "ids": ids,
            "summary": whw.summarize(findings),
            "cap": cap,
            "runs_today": curate_usage.runs_today(now=now),
        }
        state["pending"] = pend
        await _daemon_ns._broadcast(self.app, _wiki_health_review_message(self.workspace, pend))

    async def decide(self, card_id: str, decision: str) -> tuple[int, dict[str, Any]]:
        async with self._lock:
            state = await asyncio.to_thread(whw.load_state, self.workspace)
            pend = state.get("pending")
            if not isinstance(pend, dict) or pend.get("id") != card_id:
                return 404, {"error": "no pending wiki health fix with that id"}
            now = time.time()
            if decision == "dismiss":
                # Not asked again for these findings for a week.
                for fid in pend.get("ids") or []:
                    state["attempted"][str(fid)] = now
                state["pending"] = None
                await asyncio.to_thread(whw.save_state, self.workspace, state)
                await self._broadcast_resolved(card_id, "dismiss")
                return 200, {"ok": True, "status": "dismissed"}
            cap = app_settings.get_curate_usage_cap()
            used = curate_usage.runs_today(now=now)
            if cap is not None and used >= cap:
                return 409, {"error": f"today's curate usage cap is used up ({curate_usage.usage_text(used, cap)})"}
            if _daemon_ns._wiki_health_curate_active(self.app, self.workspace):
                return 409, {"error": "a curate is already running in this workspace"}
            by_id = {str(f.get("id")): f for f in whw.open_findings(self._report, state)}
            findings = [by_id[i] for i in pend.get("ids") or [] if i in by_id]
            state["pending"] = None
            if not findings:
                await asyncio.to_thread(whw.save_state, self.workspace, state)
                await self._broadcast_resolved(card_id, "resolved")
                return 200, {"ok": True, "status": "nothing left to fix"}
            await self._start(state, findings, now=now, approved=True)
            await asyncio.to_thread(whw.save_state, self.workspace, state)
            await self._broadcast_resolved(card_id, "approve")
            return 200, {"ok": True, "status": "started", "findings": len(findings)}

    # status ------------------------------------------------------------

    def snapshot(self, state: dict[str, Any]) -> dict[str, Any]:
        out = whw.status_slice(self._report, state)
        out["events"] = self.monitor.events_on
        out["timing"] = self._report.get("timing") or {}
        return out

    async def _broadcast_status(self, state: dict[str, Any]) -> None:
        snap = self.snapshot(state)
        key = {k: v for k, v in snap.items() if k not in ("checked_at", "timing")}
        if key == self._last_status:
            return
        self._last_status = key
        await _daemon_ns._broadcast(self.app, protocol.custom({
            "type": "wiki_health.status", "workspace": str(self.workspace), **snap,
        }))

    async def _broadcast_resolved(self, card_id: str, decision: str) -> None:
        await _daemon_ns._broadcast(self.app, protocol.custom({
            "type": "wiki_health.review_resolved", "id": card_id, "decision": decision,
        }))


def _wiki_health_review_message(workspace: Path, pend: dict[str, Any]) -> dict[str, Any]:
    return protocol.custom({
        "type": "wiki_health.review",
        "workspace": str(workspace),
        "id": pend.get("id"),
        "created": pend.get("created"),
        "summary": pend.get("summary"),
        "cap": pend.get("cap"),
        "runs_today": pend.get("runs_today"),
    })


def _wiki_health_prime(workspace: Path) -> str:
    """System context for `/curate health`: the findings to fix. The
    wave start is recorded here, so the curator does not run CE's
    planner for a wave whose scope is already decided."""
    from switchbay import ce_wave
    state = whw.load_state(workspace)
    fix = state.get("fix") if isinstance(state.get("fix"), dict) else None
    findings = list((fix or {}).get("findings") or [])
    if not findings:
        report = whw.load_report(workspace)
        findings = whw.fixable(whw.open_findings(report, state), state, now=time.time())
        findings = findings[: whw.MAX_FIX_FINDINGS]
    try:
        ce_wave.record_start(Path(workspace))
    except Exception:  # noqa: BLE001 — no wiki git yet; finish will say so
        log.debug("health wave start not recorded", exc_info=True)
    if not findings:
        return "Wiki health findings: none open. Report that there is nothing to fix and stop."
    return "Wiki health findings to fix:\n" + whw.curate_brief(findings)[:8000]


HEALTH_CURATE_PROMPT = (
    "Run a targeted curiosity-engine repair of this wiki's health findings. The host "
    "recorded the wave start, so do not call ce_wave_prime or choose a mode. Work "
    "only on the findings and pages listed in the system context. For each one: "
    "a link to a page that was renamed or moved points to the page it meant (the "
    "suggestion when one is given; otherwise find it with search_wiki); a link whose "
    "target is gone with no replacement keeps its text and loses the link, and no "
    "page is created just to satisfy a link; a missing figure image is regenerated "
    "with ce_figures regen; a missing table or snapshot rows come back with ce_sweep "
    "promote-extracted-tables; a citation of a missing vault file points to the file "
    "the suggestion names, or is left as it is. Write with ce_score_diff (new_text), "
    "then ce_scrub_check and ce_wiki_commit, then ce_wave_finish. Never delete pages. "
    "Finish with one line per finding: fixed, or left and why."
)


# daemon wiring -----------------------------------------------------------


async def _wiki_health_loop(app: web.Application) -> None:
    """Keep one HealthService on the active workspace."""
    svc: HealthService | None = None
    try:
        while True:
            ws = app.get("workspace")
            want = Path(ws) if ws and app_settings.get_wiki_health_checks() else None
            if want is not None and (
                not (want / "wiki").is_dir()
                or not modestore.wiki_enabled(want)
            ):
                want = None
            have = svc.workspace if svc is not None else None
            if want != have:
                if svc is not None:
                    await svc.stop()
                    svc = None
                app["wiki_health"] = None
                if want is not None:
                    svc = HealthService(app, want)
                    await svc.start()
                    app["wiki_health"] = svc
            await asyncio.sleep(5.0)
    except asyncio.CancelledError:
        if svc is not None:
            await svc.stop()
        return


def _wiki_health_service(request: web.Request) -> HealthService | None:
    svc = request.app.get("wiki_health")
    if svc is None:
        return None
    if Path(request.app["workspace"]) != svc.workspace:
        return None
    return svc


async def handle_wiki_health_get(request: web.Request) -> web.Response:
    """The latest report for the active workspace, with its status."""
    ws = Path(request.app["workspace"])
    svc = _wiki_health_service(request)
    report = svc._report if svc is not None and svc._report else await asyncio.to_thread(whw.load_report, ws)
    state = await asyncio.to_thread(whw.load_state, ws)
    status = svc.snapshot(state) if svc is not None else whw.status_slice(report, state)
    findings = whw.open_findings(report, state) if report else []
    try:
        limit = max(1, min(2000, int(request.query.get("limit", "200"))))
    except ValueError:
        limit = 200
    return web.json_response({
        "enabled": app_settings.get_wiki_health_checks(),
        "model_check": app_settings.get_wiki_health_model_check(),
        "auto_fix": app_settings.get_wiki_health_auto_fix(),
        "curate_usage_cap": app_settings.get_curate_usage_cap(),
        "status": status,
        "findings": findings[:limit],
        "total": len(findings),
        "pending": state.get("pending"),
    })


async def handle_wiki_health_check(request: web.Request) -> web.Response:
    """Run a full check now."""
    svc = _wiki_health_service(request)
    if svc is None:
        return web.json_response({"error": "wiki health checks are off for this workspace"}, status=409)
    svc.monitor.request_full_scan()
    return web.json_response({"ok": True})


async def handle_wiki_health_pending(request: web.Request) -> web.Response:
    """The approval card to re-offer after a reload."""
    ws = Path(request.app["workspace"])
    state = await asyncio.to_thread(whw.load_state, ws)
    pend = state.get("pending")
    return web.json_response({"pending": [pend] if isinstance(pend, dict) else []})


async def handle_wiki_health_decide(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid json"}, status=400)
    card_id = str((body or {}).get("id") or "").strip()
    decision = str((body or {}).get("decision") or "").strip()
    if not card_id or decision not in ("approve", "dismiss"):
        return web.json_response({"error": "need id and decision: approve or dismiss"}, status=400)
    svc = _wiki_health_service(request)
    if svc is None:
        return web.json_response({"error": "wiki health checks are off for this workspace"}, status=409)
    code, out = await svc.decide(card_id, decision)
    return web.json_response(out, status=code)


def _wiki_health_status(app: web.Application, workspace: Path | None) -> dict[str, Any]:
    """Slice for /api/core-skills/status."""
    if workspace is None:
        return {"state": "unchecked", "findings": 0}
    svc = app.get("wiki_health") if app is not None else None
    state = whw.load_state(workspace)
    if svc is not None and svc.workspace == Path(workspace):
        return svc.snapshot(state)
    return whw.status_slice(whw.load_report(workspace), state)
