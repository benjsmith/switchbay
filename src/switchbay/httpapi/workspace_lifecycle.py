"""Workspace activation and one-time migrations.

Split out of switchbay.daemon so this concept has its own module.
The daemon re-exports every name; tests that monkeypatch
switchbay.daemon still apply, because patched helpers are read
back through _daemon_ns at call time.

Run: python -m switchbay serve --workspace PATH
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal
import asyncio
import logging
from aiohttp import web
from switchbay import app_settings
from switchbay import ce_viewer_supervisor
from switchbay import conversations
from switchbay import curation_history
from switchbay import html_decks
from switchbay import proposals
from switchbay import protocol
from switchbay import sketches
from switchbay import statedir
from switchbay import tabstore
from switchbay import workspaces

from switchbay.httpapi._ns import _daemon_ns

log = logging.getLogger("switchbay.daemon")

def _switch_seq(app: web.Application) -> int:
    return int(app.get("workspace_switch_seq") or 0)


def _switch_current(app: web.Application, seq: int, workspace: Path) -> bool:
    if _switch_seq(app) != seq:
        return False
    current = app.get("workspace")
    if current is None:
        return False
    try:
        return Path(current).resolve() == workspace.resolve()
    except OSError:
        return Path(current) == workspace


async def _broadcast_hello(app: web.Application, seq: int | None = None) -> None:
    """Send hello for the active workspace, dropping a stale switch."""
    if seq is not None and _switch_seq(app) != seq:
        return
    payload = await asyncio.to_thread(_daemon_ns._hello_payload, app)
    if seq is not None and _switch_seq(app) != seq:
        return
    await _daemon_ns._broadcast(app, payload)


def _workspace_lock(app: web.Application, workspace: Path) -> asyncio.Lock:
    locks: dict[str, asyncio.Lock] = app.setdefault("workspace_hydrate_locks", {})
    try:
        key = str(workspace.resolve())
    except OSError:
        key = str(workspace)
    lock = locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        locks[key] = lock
    return lock


def _ce_retarget_lock(app: web.Application) -> asyncio.Lock:
    lock = app.get("ce_retarget_lock")
    if not isinstance(lock, asyncio.Lock):
        lock = asyncio.Lock()
        app["ce_retarget_lock"] = lock
    return lock


async def _await_task(task: asyncio.Task | None) -> None:
    if task is None or task.done():
        return
    await asyncio.wait({task})


async def await_workspace_hydrate(app: web.Application) -> None:
    """Block dispatch until the current workspace hydrate finishes."""
    task = app.get("workspace_hydrate_task")
    if isinstance(task, asyncio.Task):
        await _await_task(task)


async def _activate(app: web.Application, new_path: Path) -> None:
    """Switch the active workspace immediately, then hydrate in the background.

    The HTTP switch returns after the registry and ``app["workspace"]``
    point at ``new_path`` and clients have a hello. Thread restore, skill
    mirrors, wiki migrations, CE retarget, and the rest run afterwards so
    a large wiki cannot stall the click.
    """
    seq = _switch_seq(app) + 1
    app["workspace_switch_seq"] = seq
    prev = app.get("workspace_hydrate_task")
    if isinstance(prev, asyncio.Task) and not prev.done():
        prev.cancel()
        app["workspace_hydrate_prev_task"] = prev
    app["workspace"] = new_path
    app["workspace_hydrating"] = True
    # Keep the rail-history DB at the location the current setting
    # implies (roam-by-default in the workspace vs machine-local).
    # Off-thread + best-effort: the source file may live on a slow
    # cloud-sync service, and a relocation must never wedge the switch.
    asyncio.create_task(_ensure_rail_history_location(new_path))
    # Don't clear the per-workspace cache — switching back to an
    # earlier workspace should be instant. The legacy `graph_data`
    # alias gets re-pointed to whatever we have for the new
    # workspace (or None for first-visit).
    cache: dict[str, dict] = app.setdefault("graph_data_per_ws", {})
    app["graph_data"] = cache.get(str(new_path.resolve()))
    # Reset the FOREGROUND thread id — a new workspace is a new rail
    # context. Destination thread restore happens in hydrate so a slow
    # conversations.db cannot delay the hello. Dispatch waits for that
    # hydrate so a prompt cannot mint a fresh thread in the gap.
    #
    # Do NOT wipe `llm_sessions`: provider resume handles are keyed by
    # thread_id (not provider), so a backgrounded run in the workspace
    # we're leaving keeps its session and stays steerable from the
    # (cross-workspace) Agent Dashboard.
    app["thread_id"] = None
    app["thread_kind"] = None
    workspaces.register(new_path, set_active=True)
    task = asyncio.create_task(_hydrate_workspace(app, new_path, seq))
    app["workspace_hydrate_task"] = task
    try:
        await _broadcast_hello(app, seq)
    except Exception:
        log.exception("workspace switch hello failed for %s", new_path)


HydrateOutcome = Literal["completed", "superseded", "faulted"]


async def _restore_dest_thread(
    app: web.Application, new_path: Path, seq: int,
) -> HydrateOutcome:
    dest_tid = await asyncio.to_thread(conversations.active_thread_id, new_path)
    dest_kind = None
    if dest_tid:
        dest_kind = await asyncio.to_thread(
            conversations.thread_kind, new_path, dest_tid,
        )
    if not _switch_current(app, seq, new_path):
        return "superseded"
    # A jump-to-thread may have focused a specific id while we were
    # reading the destination DB — keep that choice.
    if not app.get("thread_id") and dest_tid:
        app["thread_id"] = dest_tid
        app["thread_kind"] = dest_kind or "structured-agent"
    return "completed"


async def _seed_workspace_plan(new_path: Path) -> None:
    from switchbay import workspace_plan
    await asyncio.to_thread(workspace_plan.ensure, new_path)


async def _mirror_workspace_skills(new_path: Path) -> None:
    from switchbay import skillkit
    await asyncio.to_thread(skillkit.mirror_into_workspace, new_path)


def _log_workspace_switch(app: web.Application, new_path: Path) -> None:
    _daemon_ns._log_event(
        app, "workspace_switch", f"opened {new_path}",
        source="system", actor="system",
        payload={"path": str(new_path)},
    )


async def _restore_reviews_tab(new_path: Path) -> None:
    if await asyncio.to_thread(proposals.has_proposed, new_path):
        await asyncio.to_thread(tabstore.add_report_tab, new_path)


async def _retarget_ce_viewer(app: web.Application, new_path: Path, seq: int) -> None:
    async with _ce_retarget_lock(app):
        if not _switch_current(app, seq, new_path):
            return
        out = await asyncio.to_thread(ce_viewer_supervisor.start, new_path)
        log.info("CE viewer retarget on workspace switch: %s", out)


async def _run_hydrate_steps(
    app: web.Application, new_path: Path, seq: int,
) -> HydrateOutcome:
    outcome = await _restore_dest_thread(app, new_path, seq)
    if outcome != "completed":
        return outcome
    steps = (
        ("plan seed", lambda: _seed_workspace_plan(new_path)),
        ("skill mirror", lambda: _mirror_workspace_skills(new_path)),
    )
    for label, step in steps:
        if not _switch_current(app, seq, new_path):
            return "superseded"
        try:
            await step()
        except OSError:
            log.exception("workspace %s failed for %s", label, new_path)
            return "faulted"
    if not _switch_current(app, seq, new_path):
        return "superseded"
    _log_workspace_switch(app, new_path)
    asyncio.create_task(_warm_curation_history(new_path))
    try:
        await _restore_reviews_tab(new_path)
    except OSError:
        log.exception("reviews tab restore on workspace switch failed")
        return "faulted"
    if not _switch_current(app, seq, new_path):
        return "superseded"
    asyncio.create_task(_migrate_figures(app, new_path))
    asyncio.create_task(_migrate_legacy_decks(app, new_path))
    try:
        await _retarget_ce_viewer(app, new_path, seq)
    except OSError:
        log.exception("CE viewer retarget on workspace switch failed")
        return "faulted"
    return "completed"


async def _hydrate_workspace(
    app: web.Application, new_path: Path, seq: int,
) -> HydrateOutcome:
    """Finish activation after the switch hello has already gone out."""
    outcome: HydrateOutcome = "faulted"
    try:
        prev = app.get("workspace_hydrate_prev_task")
        if isinstance(prev, asyncio.Task):
            await _await_task(prev)
        async with _workspace_lock(app, new_path):
            if not _switch_current(app, seq, new_path):
                outcome = "superseded"
            else:
                outcome = await _run_hydrate_steps(app, new_path, seq)
    except asyncio.CancelledError:
        outcome = "superseded"
        raise
    except Exception:
        log.exception("workspace hydrate failed for %s", new_path)
        outcome = "faulted"
    finally:
        if _switch_current(app, seq, new_path):
            app["workspace_hydrating"] = False
            try:
                await _broadcast_hello(app, seq)
            except Exception:
                log.exception("workspace hydrate hello failed for %s", new_path)
        log.info("workspace hydrate %s for %s seq=%s", outcome, new_path, seq)
    return outcome

async def _migrate_figures(app: web.Application, workspace: Path) -> None:
    try:
        res = await asyncio.to_thread(sketches.migrate_root_figures, workspace)
    except Exception:  # noqa: BLE001
        log.exception("figures migration failed for %s", workspace)
        return
    if not res:
        return
    _daemon_ns._log_event(
        app, "file_edit_internal",
        f"figures migrated to wiki/figures/_assets "
        f"({res['moved']} files, {res['pages_rewritten']} pages rewritten)",
        source="system", actor="system",
        payload={"workspace": str(workspace), **res},
    )
    await _daemon_ns._broadcast(app, protocol.files_changed())

async def _migrate_legacy_decks(app: web.Application, workspace: Path) -> None:
    """Move stale workspace ``decks/`` into ``slideshows/`` and drop the
    empty legacy root so the file browser no longer shows both."""
    try:
        res = await asyncio.to_thread(html_decks.migrate_legacy_decks, workspace)
    except Exception:  # noqa: BLE001
        log.exception("legacy decks/ migration failed for %s", workspace)
        return
    if not res:
        return
    _daemon_ns._log_event(
        app, "file_edit_internal",
        f"legacy decks/ → slideshows/ "
        f"(moved={res.get('moved')}, dupes={res.get('removed_dupes')}, "
        f"root_removed={res.get('removed_root')})",
        source="system", actor="system",
        payload={"workspace": str(workspace), **res},
    )
    await _daemon_ns._broadcast(app, protocol.files_changed())

async def _ensure_rail_history_location(workspace: Path) -> None:
    try:
        moved = await asyncio.to_thread(
            statedir.migrate_conversations_db,
            workspace,
            local=app_settings.get_rail_history_local(),
        )
        if moved:
            log.info("relocated rail-history DB for %s", workspace)
    except Exception:  # noqa: BLE001
        log.exception("rail-history relocation failed for %s", workspace)

async def _warm_curation_history(workspace: Path) -> None:
    try:
        await curation_history.read_or_build(workspace)
    except Exception:  # noqa: BLE001
        log.exception("curation-history pre-warm failed for %s", workspace)

def _desk_live_view(workspace: Path | None = None) -> dict[str, Any]:
    from switchbay.agents.desk_admission import public_view
    return public_view(workspace)
