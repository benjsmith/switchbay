"""Read-only wiki-health pass for the companion project KG.

Keeps companion wiki pages accurate. The pass inspects the tracked git
branch with read-only git commands, rewrites stale claims on living
pages, leaves decision records intact with a superseded pointer, appends
each change to the companion journal, and rebuilds a disposable Current
State view.

The last verified commit SHA is an internal staleness watermark. It is
never returned as a commit-metrics or activity view.

Companion store: ``statedir.state_root() / "project-kg" / <repo-key>``.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from switchbay.project_kg_health_git import (
    GitReadError,
    commit_exists,
    commits_ahead,
    find_pr_number,
    full_sha,
    git_diff,
    git_readonly,
    hooks_fingerprint,
    last_commit_unix,
    merge_commits_ahead,
    porcelain_status,
    repo_provenance,
    resolve_branch as git_resolve_branch,
    resolve_tip,
    short_sha,
)
from switchbay.project_kg_health_pages import (
    add_page as _add_page,
    apply_decision_update_unlocked,
    apply_living_update_unlocked,
    claim_matches_line,
    extract_claims,
    format_change_date,
    format_errata_block,
    format_errata_date,
    is_decision_record,
    latest_logged_statement,
    list_pages,
    load_decisions,
    migrate_errata_unlocked,
    page_rel,
    parse_unified_diff,
    range_start_for_page,
    read_change_log,
    reconcile_decision_pointer_unlocked,
    read_page,
    set_utcnow,
    split_page,
    stale_claims_for_page,
    stale_replacement_for_statement,
    utcnow,
    validate_page_id,
)
from switchbay.project_kg_health_store import (
    DEFAULT_COMMIT_THRESHOLD,
    DEFAULT_QUIET_MINUTES,
    HealthState,
    configure_workspace,
    current_state_json_path,
    current_state_md_path,
    decisions_path,
    ensure_store,
    health_path,
    load_health_state,
    pages_dir,
    resolve_repo,
    save_health_state,
    store_dir,
    store_lock,
)
from switchbay.project_kg_health_git import commits_ahead as commits_ahead
from switchbay.project_kg_health_git import resolve_tip as resolve_tip
from switchbay.project_kg_health_view import (
    build_current_state,
    delete_current_state,
    page_current_state,
    read_current_state_for_agents,
    read_page_for_audit,
    rebuild_current_state,
)

log = logging.getLogger("switchbay.project_kg_health")

TICK_S = 15.0

_clock: Callable[[], float] = time.time
_running: dict[str, bool] = {}


def set_clock(fn: Callable[[], float] | None) -> None:
    """Override the wall clock. Tests use this for the quiet-period debounce."""
    global _clock
    _clock = fn or time.time


def _now() -> float:
    return float(_clock())


def add_page(workspace: Path, rel: str, text: str) -> Path:
    path = _add_page(workspace, rel, text)
    rebuild_current_state(workspace)
    return path


def change_log(workspace: Path, page: str | None = None):
    return read_change_log(workspace, page)


def pass_is_due(
    *,
    watermark: str,
    tip: str,
    ahead: int,
    merges: int,
    threshold: int = DEFAULT_COMMIT_THRESHOLD,
) -> tuple[bool, str]:
    if not tip or not watermark or tip == watermark:
        return False, ""
    if merges >= 1:
        return True, "merge"
    if ahead >= threshold:
        return True, "threshold"
    return False, ""


def quiet_period_elapsed(
    *,
    last_commit_at: float,
    now: float,
    quiet_minutes: int = DEFAULT_QUIET_MINUTES,
) -> bool:
    if quiet_minutes <= 0:
        return True
    if last_commit_at <= 0:
        return False
    return (now - last_commit_at) >= (quiet_minutes * 60.0)


def _save_if_changed(workspace: Path, before: HealthState, after: HealthState) -> HealthState:
    if before != after:
        save_health_state(workspace, after)
    return after


def _reanchor_watermark(workspace: Path, state: HealthState, tip: str) -> HealthState:
    log.info("project KG watermark is unreachable; re-anchoring at HEAD")
    return state.replace(
        watermark=tip,
        due=False,
        due_reason="",
        last_tip=tip,
    )


def observe_branch(workspace: Path, *, now: float | None = None) -> HealthState:
    """Refresh due/quiet bookkeeping from the tracked branch. Does not run the pass."""
    now = _now() if now is None else now
    before = load_health_state(workspace)
    state = before
    repo = resolve_repo(workspace, state)
    if repo is None:
        return _save_if_changed(workspace, before, state.replace(due=False, due_reason=""))
    branch = git_resolve_branch(repo, state.branch)
    try:
        tip = resolve_tip(repo, branch)
    except GitReadError:
        return state
    if not state.watermark:
        return _save_if_changed(
            workspace, before, state.replace(watermark=tip, due=False, due_reason="", last_tip=tip),
        )
    if not commit_exists(repo, state.watermark):
        return _save_if_changed(workspace, before, _reanchor_watermark(workspace, state, tip))
    if tip != state.last_tip:
        state = state.replace(last_tip=tip)
    try:
        ahead = commits_ahead(repo, state.watermark, tip)
        merges = merge_commits_ahead(repo, state.watermark, tip)
    except GitReadError:
        if not commit_exists(repo, state.watermark):
            return _save_if_changed(workspace, before, _reanchor_watermark(workspace, state, tip))
        return _save_if_changed(workspace, before, state)
    due, reason = pass_is_due(
        watermark=state.watermark,
        tip=tip,
        ahead=ahead,
        merges=merges,
        threshold=state.commit_threshold,
    )
    return _save_if_changed(workspace, before, state.replace(due=due, due_reason=reason))


def should_run_scheduled_pass(workspace: Path, *, now: float | None = None) -> bool:
    now = _now() if now is None else now
    state = observe_branch(workspace, now=now)
    if not state.due:
        return False
    repo = resolve_repo(workspace, state)
    if repo is None:
        return False
    branch = git_resolve_branch(repo, state.branch)
    try:
        tip = resolve_tip(repo, branch)
        last_at = last_commit_unix(repo, tip)
    except GitReadError:
        return False
    return quiet_period_elapsed(
        last_commit_at=last_at,
        now=now,
        quiet_minutes=state.quiet_minutes,
    )


def _norm_pair(old: str, new: str) -> tuple[str, str]:
    return (" ".join(old.split()).casefold(), " ".join(new.split()).casefold())


def _workspace_key(workspace: Path) -> str:
    try:
        return str(Path(workspace).resolve())
    except OSError:
        return str(workspace)


def run_health_pass(workspace: Path) -> dict[str, Any]:
    """Inspect the tracked branch and update companion pages. Never writes the code repo."""
    key = _workspace_key(workspace)
    if _running.get(key):
        return {"ok": False, "error": "health pass already running", "running": True}
    _running[key] = True
    try:
        with store_lock(workspace):
            return _run_health_pass_locked(workspace)
    finally:
        _running[key] = False


def _run_health_pass_locked(workspace: Path) -> dict[str, Any]:
    ensure_store(workspace)
    state = load_health_state(workspace)
    repo = resolve_repo(workspace, state)
    if repo is None:
        rebuild_current_state(workspace)
        return {"ok": False, "error": "no tracked git repo", "appended": 0, "updated": 0}

    hooks_before = hooks_fingerprint(repo)
    branch = git_resolve_branch(repo, state.branch)
    tip = resolve_tip(repo, branch)
    watermark = state.watermark or tip
    if watermark and not commit_exists(repo, watermark):
        log.info("project KG watermark is unreachable; re-anchoring at HEAD")
        watermark = tip

    provenance = repo_provenance(repo, branch)
    pr = find_pr_number(repo, watermark, tip) if watermark != tip else None
    date = format_change_date()
    timestamp = utcnow().replace(microsecond=0).isoformat().replace("+00:00", "Z")
    decisions = load_decisions(workspace)
    updated = 0
    diff_cache: dict[str, str] = {}
    branch_name = provenance.get("branch") or ""
    worktree = provenance.get("worktree") or ""

    for path in list_pages(workspace):
        rel = page_rel(path, workspace)
        before = path.read_bytes()
        parsed = split_page(before.decode("utf-8"), rel=rel)
        start = watermark
        if parsed.blocks:
            start = full_sha(repo, range_start_for_page(parsed, watermark))
            if start and not commit_exists(repo, start):
                start = watermark
            migrated = migrate_errata_unlocked(
                workspace,
                rel,
                date=date,
                branch=branch_name,
                worktree=worktree,
                timestamp=timestamp,
            )
            updated += migrated
            before = path.read_bytes()
            parsed = split_page(before.decode("utf-8"), rel=rel)
        page_text = path.read_text(encoding="utf-8")
        if is_decision_record(rel, page_text) and reconcile_decision_pointer_unlocked(workspace, rel):
            updated += 1
        if start == tip:
            continue
        if start not in diff_cache:
            try:
                diff_cache[start] = git_diff(repo, start, tip)
            except GitReadError:
                diff_cache[start] = git_diff(repo, watermark, tip) if watermark != tip else ""
        hunks = parse_unified_diff(diff_cache[start])
        stale = stale_claims_for_page(parsed, hunks, decisions)
        page_text = path.read_text(encoding="utf-8")
        decision = is_decision_record(rel, page_text)
        if decision:
            latest = latest_logged_statement(workspace, rel)
            if latest:
                replacement = stale_replacement_for_statement(latest, hunks, decisions)
                if replacement and all(_norm_pair(latest, replacement) != _norm_pair(old, new) for old, new in stale):
                    stale.append((latest, replacement))
        for superseded, current in stale:
            if decision:
                changed = apply_decision_update_unlocked(
                    workspace,
                    rel,
                    old_text=superseded,
                    new_text=current,
                    date=date,
                    commit_from=start,
                    commit_to=tip,
                    pr=pr,
                    branch=branch_name,
                    worktree=worktree,
                    timestamp=timestamp,
                )
            else:
                changed = apply_living_update_unlocked(
                    workspace,
                    rel,
                    old_text=superseded,
                    new_text=current,
                    date=date,
                    commit_from=start,
                    commit_to=tip,
                    pr=pr,
                    branch=branch_name,
                    worktree=worktree,
                    timestamp=timestamp,
                )
            if changed:
                updated += 1

    rebuild_current_state(workspace)
    save_health_state(workspace, state.replace(
        watermark=tip,
        due=False,
        due_reason="",
        last_tip=tip,
        last_pass_at=timestamp,
    ))

    if hooks_fingerprint(repo) != hooks_before:
        raise RuntimeError("health pass touched .git/hooks")
    return {
        "ok": True,
        "appended": updated,
        "updated": updated,
        "pages": len(list_pages(workspace)),
    }


def public_status(workspace: Path) -> dict[str, Any]:
    """UI/API status. Omits the watermark and any commit counts."""
    state = load_health_state(workspace)
    repo = resolve_repo(workspace, state)
    pages = list_pages(workspace)
    errata = 0
    for path in pages:
        parsed = split_page(path.read_text(encoding="utf-8"), rel=page_rel(path, workspace))
        errata += len(parsed.blocks)
    changes = len(read_change_log(workspace))
    return {
        "available": repo is not None and bool(pages),
        "running": bool(_running.get(_workspace_key(workspace))),
        "due": bool(state.due),
        "last_pass_at": state.last_pass_at,
        "pages": len(pages),
        "errata_blocks": errata,
        "changes": changes,
    }


# HTTP names re-exported for the daemon.
from switchbay.project_kg_health_http import (  # noqa: E402
    handle_project_kg_current_state,
    handle_project_kg_health_check_now,
    handle_project_kg_health_get,
    handle_project_kg_page_state,
    project_kg_health_loop,
    register_routes,
)

__all__ = [
    "DEFAULT_COMMIT_THRESHOLD",
    "DEFAULT_QUIET_MINUTES",
    "GitReadError",
    "add_page",
    "change_log",
    "claim_matches_line",
    "configure_workspace",
    "current_state_json_path",
    "current_state_md_path",
    "decisions_path",
    "delete_current_state",
    "extract_claims",
    "format_errata_block",
    "format_errata_date",
    "git_readonly",
    "is_decision_record",
    "hooks_fingerprint",
    "load_health_state",
    "observe_branch",
    "page_current_state",
    "pages_dir",
    "porcelain_status",
    "public_status",
    "read_current_state_for_agents",
    "read_page_for_audit",
    "rebuild_current_state",
    "register_routes",
    "resolve_repo",
    "resolve_tip",
    "resolve_tip",
    "run_health_pass",
    "save_health_state",
    "set_clock",
    "set_utcnow",
    "should_run_scheduled_pass",
    "split_page",
    "store_dir",
    "commits_ahead",
]
