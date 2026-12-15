"""The daily curate usage cap, counted across every curate run.

`curate_usage_cap` in settings.json is the most curate runs Switch Bay
starts in one local day, whoever starts them: `/curate`, the Desks
panel, the curate button, a schedule, or a wiki health fix. Unset, the
default, means no limit.

Each started curate is written to a small ledger in the machine-local
state root, so the count covers every workspace and survives restarts.

A manual curate is checked before it starts (`manual_gate`). When a cap
is set and today's usage has reached 80% of it, or this curate would be
the last one the cap allows, the start waits on a rail card: raise the cap and go on, or keep the cap and go on only if
there is room. The same card and the same fields come back from the
HTTP routes, so an API client can show them.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from aiohttp import web

from switchbay import app_settings, atomicio, protocol, statedir

log = logging.getLogger("switchbay.curate_usage")

WARN_FRACTION = 0.8
_LOCK = threading.Lock()


def ledger_path() -> Path:
    return statedir.state_root() / "curate-usage.json"


def _read() -> dict[str, Any]:
    try:
        data = json.loads(ledger_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    if not isinstance(data.get("runs"), list):
        data["runs"] = []
    if not isinstance(data.get("pending"), dict):
        data["pending"] = {}
    return data


def _write(data: dict[str, Any]) -> None:
    p = ledger_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_json_atomic(p, data)


def _today(t: float) -> Any:
    return datetime.fromtimestamp(t).date()


def _count_today(data: dict[str, Any], now: float) -> int:
    today = _today(now)
    return sum(
        1 for r in data["runs"]
        if isinstance(r, dict) and isinstance(r.get("at"), (int, float))
        and _today(float(r["at"])) == today
    )


def runs_today(*, now: float | None = None) -> int:
    return _count_today(_read(), time.time() if now is None else now)


def _append(workspace: Path | str | None, source: str, now: float) -> tuple[str, int]:
    with _LOCK:
        data = _read()
        data["runs"] = [
            r for r in data["runs"]
            if isinstance(r, dict) and isinstance(r.get("at"), (int, float))
            and now - float(r["at"]) < 2 * 86400
        ]
        run_id = f"cu-{uuid.uuid4().hex[:10]}"
        data["runs"].append({
            "id": run_id, "at": now, "workspace": str(workspace or ""), "source": source,
        })
        _write(data)
        return run_id, _count_today(data, now)


def record_run(workspace: Path | str | None, *, source: str = "manual", now: float | None = None) -> int:
    """Count one started curate. Returns today's count."""
    return _append(workspace, source, time.time() if now is None else now)[1]


def start_run(workspace: Path | str | None, *, source: str = "manual", now: float | None = None) -> str:
    """Count a curate as it is dispatched, not when it ends, so one that
    is still running is already in the count a second start sees. Returns
    an id for cancel_run, for a dispatch that turns out not to start."""
    return _append(workspace, source, time.time() if now is None else now)[0]


def cancel_run(run_id: str) -> bool:
    """Take back the count of a run that did not start."""
    with _LOCK:
        data = _read()
        kept = [r for r in data["runs"] if not (isinstance(r, dict) and r.get("id") == run_id)]
        if len(kept) == len(data["runs"]):
            return False
        data["runs"] = kept
        _write(data)
        return True


def usage_text(used: int, cap: int | None) -> str:
    if cap is None:
        return f"{used} {'curate' if used == 1 else 'curates'} today, no cap"
    return f"{used} of {cap} {'curate' if cap == 1 else 'curates'} used today"


def usage(*, now: float | None = None) -> dict[str, Any]:
    cap = app_settings.get_curate_usage_cap()
    used = runs_today(now=now)
    return {
        "cap": cap,
        "used_today": used,
        "remaining": None if cap is None else max(0, cap - used),
        "usage": usage_text(used, cap),
    }


def needs_prompt(used: int, cap: int | None) -> bool:
    """A cap is set and either today's usage has reached 80% of it or
    this curate would be the last one the cap allows, whichever comes
    first. For a small cap, 80% rounds up to the cap itself, so the
    second rule is what asks while there is still room. A cap of 0
    always prompts."""
    if cap is None:
        return False
    return used >= WARN_FRACTION * cap or cap - used <= 1


def prompt_view(pend: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
    """The card and API view of a waiting manual curate, with today's
    usage as it is now."""
    cap = app_settings.get_curate_usage_cap()
    used = runs_today(now=now)
    room = cap is None or used < cap
    return {
        "id": pend.get("id"),
        "workspace": pend.get("workspace"),
        "args": pend.get("prompt") or "",
        "source": pend.get("via") or "manual",
        "created": pend.get("created"),
        "cap": cap,
        "used_today": used,
        "remaining": None if cap is None else max(0, cap - used),
        "usage": usage_text(used, cap),
        "over_cap": not room,
        "keep_proceeds": room,
    }


def review_message(view: dict[str, Any]) -> dict[str, Any]:
    return protocol.custom({"type": "curate_cap.review", **view})


def resolved_message(card_id: str, decision: str, status: str) -> dict[str, Any]:
    return protocol.custom({
        "type": "curate_cap.review_resolved", "id": card_id,
        "decision": decision, "status": status,
    })


def pending_views(workspace: Path | None = None) -> list[dict[str, Any]]:
    data = _read()
    out = []
    for pend in data["pending"].values():
        if workspace is not None and pend.get("workspace") != str(workspace):
            continue
        out.append(prompt_view(pend))
    return sorted(out, key=lambda v: float(v.get("created") or 0))


async def manual_gate(
    app: web.Application,
    workspace: Path,
    *,
    prompt: str,
    via: str,
    preference: float | None = None,
    provider: str | None = None,
    model: str | None = None,
    lock_provider: bool = False,
) -> dict[str, Any] | None:
    """None when the manual curate may start now. Otherwise the prompt
    view of the card that now waits for the user's choice."""
    cap = app_settings.get_curate_usage_cap()
    if cap is None:
        return None
    used = runs_today()
    if not needs_prompt(used, cap):
        return None
    with _LOCK:
        data = _read()
        pend = {
            "id": f"cc-{uuid.uuid4().hex[:10]}",
            "created": time.time(),
            "workspace": str(workspace),
            "prompt": prompt or "",
            "via": via,
            "preference": preference,
            "provider": provider,
            "model": model,
            "lock_provider": bool(lock_provider),
        }
        # One waiting start per workspace: a newer request replaces it.
        replaced = [k for k, v in data["pending"].items() if v.get("workspace") == str(workspace)]
        for k in replaced:
            data["pending"].pop(k, None)
        data["pending"][pend["id"]] = pend
        _write(data)
    from switchbay.httpapi._ns import _daemon_ns
    for k in replaced:
        await _daemon_ns._broadcast(app, resolved_message(k, "superseded", "replaced"))
    view = prompt_view(pend)
    await _daemon_ns._broadcast(app, review_message(view))
    return view


def blocked_response(view: dict[str, Any]) -> web.Response:
    """HTTP answer for a manual curate that waits for a choice."""
    return web.json_response({
        "ok": False,
        "started": False,
        "error": f"Curate usage: {view['usage']}. Choose whether to raise the cap or keep it.",
        "curate_cap_prompt": view,
    }, status=409)


def automatic_blocked(workspace: Path, what: str) -> str | None:
    """For curates nobody is watching, such as a schedule: a message when
    today's cap is used up, else None. A curate that may start is not
    counted here; the desk counts it when it starts."""
    cap = app_settings.get_curate_usage_cap()
    if cap is None:
        return None
    used = runs_today()
    if used < cap:
        return None
    return (f"{what} did not start: {usage_text(used, cap)}. "
            "Raise the curate usage cap in Settings to allow more today.")


def _launch(app: web.Application, pend: dict[str, Any]) -> None:
    from switchbay.httpapi._ns import _daemon_ns
    spec = _daemon_ns._desk_spec("curate")
    if spec is None:
        return
    _daemon_ns._launch_desk(
        app, spec,
        prompt=str(pend.get("prompt") or ""),
        workspace=Path(str(pend.get("workspace"))),
        preference=pend.get("preference"),
        provider_override=pend.get("provider"),
        model_override=pend.get("model"),
        lock_provider=bool(pend.get("lock_provider")),
    )


async def decide(app: web.Application, card_id: str, decision: str, new_cap: Any = None) -> tuple[int, dict[str, Any]]:
    """Answer a waiting manual curate.

    raise: set the cap to `new_cap` and start the curate. The new cap
    must leave room for it.
    keep: start the curate if today's usage is under the cap; otherwise
    stop and say so."""
    from switchbay.httpapi._ns import _daemon_ns
    if decision not in ("raise", "keep"):
        return 400, {"error": "decision must be raise or keep"}
    with _LOCK:
        data = _read()
        pend = data["pending"].get(card_id)
    if not isinstance(pend, dict):
        return 404, {"error": "no curate is waiting with that id"}
    used = runs_today()
    cap = app_settings.get_curate_usage_cap()
    if decision == "raise":
        if new_cap is not None:
            if isinstance(new_cap, bool) or not isinstance(new_cap, int) or new_cap < 0:
                return 400, {"error": "cap must be a whole number, 0 or more"}
            if new_cap <= used:
                return 409, {
                    "error": f"{usage_text(used, new_cap)}: a cap of {new_cap} leaves no room for this curate.",
                    **usage(),
                }
            app_settings.set_curate_usage_cap(new_cap)
        elif cap is not None and used >= cap:
            return 400, {"error": "give the new cap"}
    else:
        if cap is not None and used >= cap:
            with _LOCK:
                data = _read()
                data["pending"].pop(card_id, None)
                _write(data)
            msg = (f"Curate not started: {usage_text(used, cap)}. The cap stays at {cap}; "
                   "curates can start again tomorrow, or raise the cap in Settings.")
            await _daemon_ns._broadcast(app, resolved_message(card_id, "keep", "stopped"))
            await _daemon_ns._broadcast(app, protocol.notice(
                msg, kind="curate_cap", workspace=str(pend.get("workspace") or "")))
            return 200, {"ok": True, "started": False, "status": "stopped", "message": msg, **usage()}
    with _LOCK:
        data = _read()
        data["pending"].pop(card_id, None)
        _write(data)
    _launch(app, pend)
    await _daemon_ns._broadcast(app, resolved_message(card_id, decision, "started"))
    return 200, {"ok": True, "started": True, "status": "started", **usage()}


async def handle_curate_cap_pending(request: web.Request) -> web.Response:
    """Manual curates waiting for a cap choice in the active workspace."""
    ws = Path(request.app["workspace"])
    return web.json_response({"pending": pending_views(ws), **usage()})


async def handle_curate_cap_decide(request: web.Request) -> web.Response:
    """Body: {id, decision: "raise" | "keep", cap?: new cap for raise}."""
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid json"}, status=400)
    card_id = str(body.get("id") or "").strip()
    decision = str(body.get("decision") or "").strip()
    if not card_id:
        return web.json_response({"error": "need id"}, status=400)
    code, out = await decide(request.app, card_id, decision, body.get("cap"))
    return web.json_response(out, status=code)


async def handle_curate_usage(request: web.Request) -> web.Response:
    """Today's curate usage and the cap."""
    return web.json_response(usage())
