"""Permission gate for rail-spawned agent subprocesses.

Claude Code and Codex both run under tight built-in allowlists (the
former via `--settings permissions.allow`, the latter via
`--sandbox workspace-write`). Anything outside those defaults
auto-denies — which protects the user but also means routine ops
like `pip install`, `npm test`, or writing outside the cwd can't
happen at all from the rail.

This module bridges the gap with an inline rail dialog:

  · agent's PreToolUse hook (claude-code) or sandbox-denial path
    (codex) calls `request(...)` to register a pending permission.
  · `request(...)` awaits an asyncio.Event and returns the verdict
    once the user clicks Approve / Deny in the rail.
  · `decide(...)` from the frontend resolves that Event.
  · "Approve + remember" persists the pattern under
    `<workspace>/.workbench/state/permission-allow.json`, so future
    matching calls short-circuit without re-prompting.

The store is in-memory for the live request set, on-disk for the
remembered patterns. Restarting the daemon drops in-flight prompts
(safe — the hook subprocess times out and the agent retries) but
preserves remembered approvals.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import fnmatch
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from . import atomicio, ce_toolscope

log = logging.getLogger("switchbay.permissions")


ALLOW_FILE = "permission-allow.json"

# Native CLI web tools and Switch Bay research tools — never on the
# builtin allow floor, never session-cached, never remembered. They
# hit a once/deny card only when the workspace web policy is on.
# Grok's internal names are web_search / web_fetch; Claude uses
# WebSearch / WebFetch. Codex's hosted web search does not go through
# its hooks, so the rail cannot card it: native search is always
# disabled (the `_codex:web-search` sentinel is ignored).
WEB_SEARCH_TOOLS = frozenset({
    "WebSearch", "WebFetch", "web_search", "web_fetch",
})
RESEARCH_EGRESS_TOOLS = frozenset({
    "research_search", "research_fetch",
})
# Act commits, a new browser host, and a limit pause. Once/deny:
# remember and session are ignored, the same way as web egress.
# act_change is not here — a reversible change can be remembered
# per site and verb.
ACT_PROTECTED_TOOLS = frozenset({
    "act_commit", "act_navigate", "act_limit",
})
CODEX_WEB_SEARCH_SENTINEL = "_codex:web-search"


def is_web_search_tool(tool: str) -> bool:
    return str(tool or "") in WEB_SEARCH_TOOLS


def _tool_basename(tool: str) -> str:
    t = str(tool or "")
    if t.startswith("mcp__"):
        parts = t.split("__")
        if len(parts) >= 3:
            return parts[-1]
    if t.startswith("switchbay__"):
        return t.split("__", 1)[-1]
    return t


def is_protected_egress(tool: str) -> bool:
    """True for native web search/fetch, research_*, Act commits, and MCP aliases."""
    t = str(tool or "")
    if t in WEB_SEARCH_TOOLS or t in RESEARCH_EGRESS_TOOLS or t in ACT_PROTECTED_TOOLS:
        return True
    if t == CODEX_WEB_SEARCH_SENTINEL:
        return True
    base = _tool_basename(t)
    if base in WEB_SEARCH_TOOLS or base in RESEARCH_EGRESS_TOOLS or base in ACT_PROTECTED_TOOLS:
        return True
    low = base.lower().replace("-", "_")
    if low in {"websearch", "webfetch", "web_search", "web_fetch"}:
        return True
    return False


def is_protected_pattern(pattern: str) -> bool:
    p = str(pattern or "").strip()
    if not p:
        return False
    if p == CODEX_WEB_SEARCH_SENTINEL:
        return True
    tool = p.split("(", 1)[0]
    return is_protected_egress(tool)


_HTTP_URL_RE = re.compile(r"https?://", re.IGNORECASE)
_CE_URL_TOOLS = frozenset({"ce_run", "ce_ingest"})
_FETCH_SCRIPT_HINT = re.compile(
    r"(fetch|download|http|url)", re.IGNORECASE,
)
_CE_NETWORK_SCRIPTS = frozenset({
    "identifier_resolve.py",
})
_CE_RESOLVE_LOCAL_MODES = frozenset({"status", "review"})

# Unforgeable in-process consent. Never constructed from payload/env.
_CONSENT_MARK = object()
_invocation_consent: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "switchbay_web_invocation_consent", default=False,
)


class TrustedConsent:
    """Invocation-local consent that JSON/env cannot represent."""

    __slots__ = ("_mark",)

    def __init__(self, mark: object) -> None:
        self._mark = mark


def trusted_consent() -> TrustedConsent:
    return TrustedConsent(_CONSENT_MARK)


def is_trusted_consent(obj: Any) -> bool:
    return isinstance(obj, TrustedConsent) and obj._mark is _CONSENT_MARK


def invocation_approved() -> bool:
    return bool(_invocation_consent.get())


@contextlib.contextmanager
def approved_invocation():
    token = _invocation_consent.set(True)
    try:
        yield
    finally:
        _invocation_consent.reset(token)


def _payload_has_http_url(payload: dict[str, Any] | None) -> bool:
    data = payload or {}
    for key in ("url", "href", "path", "directory", "uri"):
        val = str(data.get(key) or "").strip()
        if val.lower().startswith(("http://", "https://")):
            return True
    args = data.get("args")
    if isinstance(args, str):
        blob = args
    elif isinstance(args, list):
        blob = " ".join(str(a) for a in args)
    else:
        blob = ""
    script = str(data.get("script") or "")
    return bool(_HTTP_URL_RE.search(blob) or _HTTP_URL_RE.search(script))


def needs_web_consent(tool: str, tool_input: dict[str, Any] | None = None) -> bool:
    """True when this call may hit the network and needs a once/deny card."""
    if is_protected_egress(tool):
        return True
    base = _tool_basename(tool)
    if base in _CE_URL_TOOLS or str(tool or "") in _CE_URL_TOOLS:
        payload = tool_input or {}
        script = Path(str(payload.get("script") or "")).name
        if script and not script.endswith(".py"):
            script = f"{script}.py"
        args = payload.get("args")
        if isinstance(args, str):
            arg_list = args.split()
        elif isinstance(args, list):
            arg_list = [str(a) for a in args]
        else:
            arg_list = []
        if script == "identifier_resolve.py":
            # Network only on `run --yes`. status/review are local.
            tokens = {a.strip() for a in arg_list}
            if tokens & _CE_RESOLVE_LOCAL_MODES and "run" not in tokens:
                return False
            return "run" in tokens and ("--yes" in tokens or "-y" in tokens)
        if script in _CE_NETWORK_SCRIPTS or _FETCH_SCRIPT_HINT.search(script):
            return True
        return _payload_has_http_url(payload)
    return False


def strip_forged_approval(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Drop model-supplied approval flags. Never treat them as consent."""
    data = dict(payload or {})
    for key in ("_approved", "approved", "_consent", "consent", "_web_approved"):
        data.pop(key, None)
    return data


def request_protected_sync(
    workspace: Path,
    tool: str,
    tool_input: dict[str, Any] | None = None,
    *,
    timeout: float | None = None,
) -> str:
    """Long-poll the daemon permission card. Fail closed. Never skip."""
    return request_protected_sync_with_reason(
        workspace, tool, tool_input, timeout=timeout,
    )[0]


def request_protected_sync_with_reason(
    workspace: Path,
    tool: str,
    tool_input: dict[str, Any] | None = None,
    *,
    timeout: float | None = None,
) -> tuple[str, str]:
    """As request_protected_sync, plus the reason for a deny."""
    import urllib.error
    import urllib.request

    port = os.environ.get("CSWY_DAEMON_PORT") or "8765"
    wait = float(timeout if timeout is not None else min(REQUEST_TIMEOUT_S, 120.0))
    from . import thread_modes
    body = json.dumps({
        "provider": "registry",
        "tool": tool,
        "input": tool_input or {},
        "cwd": str(workspace),
        "origin_thread": thread_modes.current() or "",
        "turn_id": thread_modes.current_turn() or "",
    }).encode()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/permission/request",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=wait) as resp:
            payload = json.loads(resp.read().decode("utf-8") or "{}")
    except (urllib.error.URLError, OSError, json.JSONDecodeError, TimeoutError, ValueError):
        return "deny", "approval unavailable (Switch Bay daemon unreachable)"
    if not isinstance(payload, dict):
        return "deny", "approval unavailable (unreadable reply)"
    decision = str(payload.get("decision") or "deny")
    if decision == "approve":
        return "approve", ""
    return "deny", str(payload.get("reason") or "denied in the Switch Bay rail")


# Generous: a single-user local app shouldn't auto-deny while the user
# reads the request or works through a backlog of prompts from several
# concurrent agents. 30 min; the frontend is told when it lapses so the
# card never lingers as a dead "pending" row.
REQUEST_TIMEOUT_S = 1800.0


@dataclass
class PendingRequest:
    """One in-flight permission request. The `event` is set when the
    user clicks Approve / Deny in the rail; `decision` then carries
    'approve' | 'deny' (and `remember` if the pattern should persist)."""
    req_id: str
    workspace: str
    provider: str
    tool: str
    tool_input: dict[str, Any]
    run_id: str | None
    pattern: str
    created_at: float
    thread_id: str | None = None
    """Rail thread that owns the requesting CLI session, when the
    daemon spawned it for one. None = external session (bench,
    scripts, background agents) — the card renders out-of-thread."""
    origin: str | None = None
    """Human label for where an external request came from (its cwd,
    home-compacted). None for thread-owned requests."""
    origin_path: str | None = None
    """Absolute cwd of an external session, when known — lets the UI
    open a shell there to watch it. None for thread-owned requests or
    old hooks that don't forward cwd."""
    wait_id: str = ""
    """Set by the Act call that is blocked on this card. A disconnect
    withdraws that card and no other."""
    event: asyncio.Event = field(default_factory=asyncio.Event)
    decision: str | None = None
    remember: bool = False
    reason: str = ""
    """Why a deny happened, passed back to the agent: the user's own
    words from the rail, or a note that the request timed out."""


# Single shared registry — request ids are universally unique, no need
# to scope by app instance.
_PENDING: dict[str, PendingRequest] = {}

# Session-scoped allows (in-memory, per workspace): cleared on daemon
# restart. "Allow all Read this session" lands here rather than the
# persisted allow-list, so it doesn't outlive the run.
_SESSION_ALLOW: dict[str, set[str]] = {}


# ── On-disk remembered allow list ─────────────────────────────────


def _allow_path(workspace: Path) -> Path:
    return workspace / ".workbench" / "state" / ALLOW_FILE


def _load_allow(workspace: Path) -> list[str]:
    p = _allow_path(workspace)
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(raw, list):
        return []
    return [str(x) for x in raw if isinstance(x, str)]


def _save_allow(workspace: Path, patterns: list[str]) -> None:
    p = _allow_path(workspace)
    p.parent.mkdir(parents=True, exist_ok=True)
    # De-dup while preserving order so the user-facing list stays
    # stable across approvals.
    seen: set[str] = set()
    out: list[str] = []
    for pat in patterns:
        if pat in seen:
            continue
        seen.add(pat)
        out.append(pat)
    atomicio.write_json_atomic(p, out)


def list_allowed(workspace: Path) -> list[str]:
    return _load_allow(workspace)


def list_session_allowed(workspace: Path) -> list[str]:
    """Session allows for this workspace, in a stable order.

    These last until the daemon restarts. They are not written to disk.
    """
    return sorted(_SESSION_ALLOW.get(str(workspace), ()))


def revoke(workspace: Path, pattern: str) -> None:
    """Drop one remembered pattern. Settings panel calls this when the
    user wants to take an approval back."""
    cur = _load_allow(workspace)
    _save_allow(workspace, [p for p in cur if p != pattern])


def revoke_session(workspace: Path, pattern: str) -> None:
    """Drop one session allow. The remembered list on disk is left as it is."""
    bucket = _SESSION_ALLOW.get(str(workspace))
    if not bucket:
        return
    bucket.discard(pattern)
    if not bucket:
        _SESSION_ALLOW.pop(str(workspace), None)


# Codex's spawn reads this sentinel from the remembered list. It is the
# sandbox control, not a pattern you promote or demote.
CODEX_FULL_ACCESS = "_codex:full-access"
SCOPE_FILE = "permission-scopes.json"


class ScopeError(ValueError):
    """The review page asked for a scope change that cannot be done."""


@dataclass
class _TurnGrants:
    patterns: list[str]
    bound: str | None


# Turn grants are in memory. A grant bound to a run lasts for that run.
# An unbound grant waits for the next run, then lasts for that run only.
# Restarting the daemon drops them.
_TURN: dict[str, dict[str, _TurnGrants]] = {}


def _scope_path(workspace: Path) -> Path:
    return workspace / ".workbench" / "state" / SCOPE_FILE


def _load_thread_grants(workspace: Path) -> dict[str, list[str]]:
    p = _scope_path(workspace)
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    threads = raw.get("threads") if isinstance(raw, dict) else None
    if not isinstance(threads, dict):
        return {}
    out: dict[str, list[str]] = {}
    for tid, pats in threads.items():
        if not isinstance(tid, str) or not tid or not isinstance(pats, list):
            continue
        out[tid] = [str(x) for x in pats if isinstance(x, str) and x]
    return out


def _save_thread_grants(workspace: Path, threads: dict[str, list[str]]) -> None:
    p = _scope_path(workspace)
    p.parent.mkdir(parents=True, exist_ok=True)
    clean = {tid: pats for tid, pats in threads.items() if pats}
    atomicio.write_json_atomic(p, {"threads": clean})


def list_thread_grants(workspace: Path, thread_id: str | None) -> list[str]:
    if not thread_id:
        return []
    return list(_load_thread_grants(workspace).get(thread_id, []))


def forget_thread_grants(workspace: Path, thread_ids: list[str]) -> None:
    """Drop thread and turn grants for threads that have been purged."""
    if not thread_ids:
        return
    threads = _load_thread_grants(workspace)
    changed = False
    for tid in thread_ids:
        if tid in threads:
            threads.pop(tid, None)
            changed = True
        _set_turn_bucket(workspace, tid, None)
    if changed:
        _save_thread_grants(workspace, threads)


def _add_thread_grant(workspace: Path, thread_id: str, pattern: str) -> None:
    threads = _load_thread_grants(workspace)
    cur = list(threads.get(thread_id, []))
    if pattern not in cur:
        cur.append(pattern)
    threads[thread_id] = cur
    _save_thread_grants(workspace, threads)


def _drop_thread_grant(workspace: Path, thread_id: str, pattern: str) -> bool:
    threads = _load_thread_grants(workspace)
    cur = list(threads.get(thread_id, []))
    if pattern not in cur:
        return False
    threads[thread_id] = [p for p in cur if p != pattern]
    _save_thread_grants(workspace, threads)
    return True


def _turn_bucket(workspace: Path, thread_id: str) -> _TurnGrants | None:
    return _TURN.get(str(workspace), {}).get(thread_id)


def _set_turn_bucket(workspace: Path, thread_id: str, bucket: _TurnGrants | None) -> None:
    ws = str(workspace)
    by_thread = _TURN.setdefault(ws, {})
    if bucket is None or not bucket.patterns:
        by_thread.pop(thread_id, None)
        if not by_thread:
            _TURN.pop(ws, None)
        return
    by_thread[thread_id] = bucket


def list_turn_grants(workspace: Path, thread_id: str | None) -> list[str]:
    """Turn grants for this thread. Reading the list does not delete them."""
    if not thread_id:
        return []
    bucket = _turn_bucket(workspace, thread_id)
    if bucket is None:
        return []
    return list(bucket.patterns)


def note_run_started(workspace: Path, thread_id: str | None, run_id: str | None) -> None:
    """Bind an idle turn grant to the top-level run that just started.

    A quiet run uses the grant up. It does not wait for a later
    permission check, and a child node does not get its own turn.
    """
    if not thread_id or not run_id:
        return
    bucket = _turn_bucket(workspace, thread_id)
    if bucket is None or bucket.bound is not None:
        return
    bucket.bound = run_id


def end_turn(workspace: Path, thread_id: str | None, run_id: str | None) -> None:
    """Drop turn grants that were bound to this daemon run.

    An unbound grant is still waiting for the next turn, so it stays.
    """
    if not thread_id or not run_id:
        return
    bucket = _turn_bucket(workspace, thread_id)
    if bucket is None or bucket.bound != run_id:
        return
    _set_turn_bucket(workspace, thread_id, None)


def _add_turn_grant(
    workspace: Path, thread_id: str, pattern: str, run_id: str | None,
) -> None:
    existing = _turn_bucket(workspace, thread_id)
    if existing is not None and existing.bound and run_id and existing.bound != run_id:
        existing = None
    if existing is None:
        existing = _TurnGrants([], run_id)
    if run_id and existing.bound is None:
        existing.bound = run_id
    if pattern not in existing.patterns:
        existing.patterns.append(pattern)
    _set_turn_bucket(workspace, thread_id, existing)


def _match_turn(workspace: Path, thread_id: str, turn_id: str | None) -> list[str]:
    """Patterns for this daemon run.

    No turn id does not match and does not delete. A different id means
    the previous turn ended, so that grant is dropped and does not apply.
    """
    bucket = _turn_bucket(workspace, thread_id)
    if bucket is None or not turn_id:
        return []
    if bucket.bound is None:
        bucket.bound = turn_id
        return list(bucket.patterns)
    if bucket.bound == turn_id:
        return list(bucket.patterns)
    _set_turn_bucket(workspace, thread_id, None)
    return []


def _drop_turn_grant(workspace: Path, thread_id: str, pattern: str) -> bool:
    bucket = _turn_bucket(workspace, thread_id)
    if bucket is None or pattern not in bucket.patterns:
        return False
    bucket.patterns = [p for p in bucket.patterns if p != pattern]
    _set_turn_bucket(workspace, thread_id, bucket)
    return True


def _require_pattern(pattern: str) -> str:
    pat = str(pattern or "").strip()
    if not pat:
        raise ScopeError("pattern required")
    if pat == CODEX_FULL_ACCESS:
        raise ScopeError("the Codex sandbox stays on its own control")
    if is_protected_pattern(pat):
        raise ScopeError("web egress cannot be granted as a pattern")
    return pat


def _has_workspace_grant(workspace: Path, pattern: str, *, session: bool) -> bool:
    if session:
        return pattern in _SESSION_ALLOW.get(str(workspace), ())
    return pattern in _load_allow(workspace)


ScopeName = Literal["turn", "thread", "workspace"]
ScopeAction = Literal["promote", "demote", "rescind"]


def _need_thread(thread_id: str | None) -> str:
    if not thread_id:
        raise ScopeError("open a thread first")
    return thread_id


def _rescind(
    workspace: Path, pattern: str, scope: ScopeName,
    thread_id: str | None, *, session: bool,
) -> None:
    if scope == "turn":
        tid = _need_thread(thread_id)
        if not _drop_turn_grant(workspace, tid, pattern):
            raise ScopeError("that turn grant is not listed")
        return
    if scope == "thread":
        tid = _need_thread(thread_id)
        if not _drop_thread_grant(workspace, tid, pattern):
            raise ScopeError("that thread grant is not listed")
        return
    if not _has_workspace_grant(workspace, pattern, session=session):
        raise ScopeError("that workspace grant is not listed")
    if session:
        revoke_session(workspace, pattern)
    else:
        revoke(workspace, pattern)


def _promote(
    workspace: Path, pattern: str, scope: ScopeName,
    thread_id: str | None, *, session: bool,
) -> None:
    if scope == "workspace":
        if not session:
            raise ScopeError("already the widest scope")
        if not _has_workspace_grant(workspace, pattern, session=True):
            raise ScopeError("that session grant is not listed")
        revoke_session(workspace, pattern)
        add_pattern(workspace, pattern)
        return
    tid = _need_thread(thread_id)
    if scope == "turn":
        if not _drop_turn_grant(workspace, tid, pattern):
            raise ScopeError("that turn grant is not listed")
        _add_thread_grant(workspace, tid, pattern)
        return
    if pattern not in list_thread_grants(workspace, tid):
        raise ScopeError("that thread grant is not listed")
    _drop_thread_grant(workspace, tid, pattern)
    add_pattern(workspace, pattern)


def _demote(
    workspace: Path, pattern: str, scope: ScopeName,
    thread_id: str | None, run_id: str | None, *, session: bool,
) -> None:
    if scope == "turn":
        raise ScopeError("already the narrowest scope")
    tid = _need_thread(thread_id)
    if scope == "thread":
        if not _drop_thread_grant(workspace, tid, pattern):
            raise ScopeError("that thread grant is not listed")
        _add_turn_grant(workspace, tid, pattern, run_id)
        return
    if not _has_workspace_grant(workspace, pattern, session=session):
        raise ScopeError("that workspace grant is not listed")
    if session:
        revoke_session(workspace, pattern)
    else:
        revoke(workspace, pattern)
    _add_thread_grant(workspace, tid, pattern)


def change_scope(
    workspace: Path,
    *,
    pattern: str,
    scope: ScopeName,
    action: ScopeAction,
    thread_id: str | None,
    run_id: str | None = None,
    session: bool = False,
) -> None:
    """Promote, demote, or rescind one grant.

    Promote widens one step: turn → thread → workspace. A session
    grant is already workspace-wide; promoting it keeps the pattern
    after the daemon restarts. Demote narrows one step onto the
    visible thread, then onto that thread's current turn. ``run_id``
    is the daemon run id for that turn. Rescind removes the grant.
    """
    pat = _require_pattern(pattern)
    if scope not in ("turn", "thread", "workspace"):
        raise ScopeError("scope must be turn, thread, or workspace")
    if action not in ("promote", "demote", "rescind"):
        raise ScopeError("action must be promote, demote, or rescind")
    if action == "rescind":
        _rescind(workspace, pat, scope, thread_id, session=session)
        return
    if action == "promote":
        try:
            from switchbay.sync.group import is_linked_side_thread
            if is_linked_side_thread(workspace, thread_id) and scope == "thread":
                raise ScopeError("a linked side-thread cannot widen a grant past this thread")
        except ScopeError:
            raise
        except Exception:  # noqa: BLE001
            pass
        _promote(workspace, pat, scope, thread_id, session=session)
        return
    _demote(workspace, pat, scope, thread_id, run_id, session=session)


def scope_listing(
    workspace: Path,
    *,
    thread_id: str | None,
    run_id: str | None,
) -> dict[str, Any]:
    """The three review sections, plus the lists the older clients read.

    ``patterns`` is the remembered file, including the Codex sentinel.
    ``session`` lasts until the daemon restarts. The sections below
    are what Settings → Permissions shows.
    """
    remembered = [
        p for p in list_allowed(workspace) if p != CODEX_FULL_ACCESS
    ]
    session = list_session_allowed(workspace)
    return {
        "patterns": list_allowed(workspace),
        "session": session,
        "thread_id": thread_id,
        "turn": [
            {"pattern": p, "session": False}
            for p in list_turn_grants(workspace, thread_id)
        ],
        "thread": [
            {"pattern": p, "session": False}
            for p in list_thread_grants(workspace, thread_id)
        ],
        "workspace": [
            *[{"pattern": p, "session": False} for p in remembered],
            *[{"pattern": p, "session": True} for p in session],
        ],
    }


def add_pattern(workspace: Path, pattern: str) -> list[str]:
    """Append a pattern to the workspace's allow list without going
    through the request/decide dance. Used by Settings UI controls
    (e.g. the Codex elevated-sandbox toggle) that directly express
    "I want this pattern allowed forever". Returns the new list.

    Protected egress patterns are ignored — web search/fetch must
    never become a remembered blanket grant.
    """
    cur = _load_allow(workspace)
    if is_protected_pattern(pattern):
        return cur
    if pattern not in cur:
        cur.append(pattern)
    _save_allow(workspace, cur)
    return cur


# ── Pattern matching ──────────────────────────────────────────────


# File-read tool ids. Claude's is ``Read``. Grok 1.0.78's hook sends
# ``read_file`` (ReadFileInput's JSON field is ``target_file``).
# ``hashline_read`` is that same read with hashline formatting, also
# marked read-only. Writes (``write_file``, ``search_replace``, Edit,
# Write) are not in this set.
_WORKSPACE_READ_TOOLS = frozenset({
    "Read",
    "read_file",
    "hashline_read",
})
_READ_PATH_KEYS = ("target_file", "file_path", "path")


def _workspace_read_paths(tool_input: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for key in _READ_PATH_KEYS:
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            found.append(val.strip())
    return found


def _path_inside_workspace(workspace: Path, raw: str) -> bool:
    """True when ``raw`` resolves to a path under ``workspace``.

    Relative paths resolve against the workspace, so
    ``.workbench/uploads/…`` is inside. ``..`` and symlinks that
    leave the workspace are not.
    """
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = workspace / candidate
    try:
        resolved = candidate.resolve()
        resolved.relative_to(workspace.resolve())
    except (OSError, ValueError):
        return False
    return True


def workspace_read_allows(
    workspace: Path, tool: str, tool_input: dict[str, Any],
) -> bool:
    """True when this call only reads files inside ``workspace``."""
    if tool not in _WORKSPACE_READ_TOOLS:
        return False
    paths = _workspace_read_paths(tool_input)
    if not paths:
        return False
    return all(_path_inside_workspace(workspace, p) for p in paths)


def pattern_for(tool: str, tool_input: dict[str, Any]) -> str:
    """Canonical wildcard pattern derived from a tool call. Matches
    claude-code's allowlist syntax for familiarity:

        Bash(npm test*)       — bash command prefix
        Bash(<exact>)         — bash command exact
        Read(<abs-path>)      — file-scope tools
        Edit(<abs-path>)
        Write(<abs-path>)

    Anything else: `<Tool>(<input-excerpt>)`.
    """
    if tool == "Bash":
        cmd = str(tool_input.get("command") or "").strip()
        # Prefix-match the binary + first arg so `npm test --watch`
        # is covered by the same approval that grants `npm test`.
        head = " ".join(cmd.split()[:2])
        return f"Bash({head}*)" if head else f"Bash({cmd[:40]})"
    if tool in (
        "Read", "Edit", "Write", "NotebookEdit", "read_file", "hashline_read",
    ):
        path = str(
            tool_input.get("file_path")
            or tool_input.get("target_file")
            or tool_input.get("path")
            or ""
        )
        # An empty path must not become ``Read(*)``: the allow check is
        # symmetric, and ``Read(*)`` matches every workspace Read grant.
        if not path:
            return f"{tool}(*)"
        shown = "Read" if tool in _WORKSPACE_READ_TOOLS else tool
        return f"{shown}({path})"
    if tool == "act_change":
        host = str(tool_input.get("host") or "").strip().lower()
        verb = str(tool_input.get("verb") or "").strip().lower()
        return f"act-change({host} {verb})"
    if tool in ACT_PROTECTED_TOOLS:
        host = str(tool_input.get("host") or "").strip().lower()
        verb = str(tool_input.get("verb") or tool_input.get("limit") or "").strip().lower()
        return f"{tool}({host} {verb})"
    if tool == "Orchestration":
        action = str(tool_input.get("action") or "").strip() or "unknown"
        return f"Orchestration({action})"
    if is_web_search_tool(tool):
        if tool in {"WebFetch", "web_fetch"}:
            url = str(tool_input.get("url") or tool_input.get("href") or "")[:120]
            return f"{tool}({url})" if url else f"{tool}(*)"
        q = str(tool_input.get("query") or tool_input.get("q") or "")[:80]
        return f"{tool}({q})" if q else f"{tool}(*)"
    # Generic shape — include a short input excerpt so the user can
    # tell two calls apart.
    blob = json.dumps(tool_input, sort_keys=True)[:80]
    return f"{tool}({blob})"


def _builtin_allow(workspace: Path) -> list[str]:
    """Patterns approved WITHOUT asking, ever — the zero-friction
    floor (added 2026-07-05 after a wiki question cost five approval
    cards). Only provably-safe read paths belong here:

      · mcp__switchbay__* — our own tool registry: curated,
        read-mostly, workspace-scoped by construction (this is what
        makes the wiki tools promptless).
      · Skill / TodoWrite / BashOutput — the CLI's bookkeeping + doc
        loads; reading a SKILL.md is not an action.
      · Grep / Glob — read-only search primitives.
      · Read under THIS workspace — reading workspace files IS the
        grounding path; an approval card for it is pure friction.

    Bash deliberately stays out of this list: shell commands keep the
    card (and the agent is steered to the wiki tools instead). The one
    exception is handled separately in `ce_scope_allows` — CE's and
    curiosity-merge's own scripts, matched on the FULL command rather
    than the two-token pattern this list is compared against."""
    ws = str(workspace.resolve()).rstrip("/")
    out = [
        "mcp__switchbay__*",
        # Grok strips the `mcp__` prefix and names MCP calls
        # `switchbay__<tool>` (the server slug is unambiguous — it's
        # our own registry), so match that form too or grok's
        # propose_*/wiki tools would card on every call.
        "switchbay__*",
        "Skill(*)",
        "TodoWrite(*)",
        "BashOutput(*)",
        "Grep(*)",
        "Glob(*)",
        # claude-code's internal deferred-tool schema lookup — pure
        # metadata read; carding it (seen live: the wiki-tools
        # ToolSearch select) is friction with zero safety value.
        "ToolSearch(*)",
        f"Read({ws}/*)",
    ]
    # Global skill installs (Read only). Cat/head of SKILL.md must not
    # trip the home-scan hard-deny — the rail is allowed to see these.
    try:
        from . import skillkit
        for root in skillkit.skill_read_roots():
            out.append(f"Read({root}/*)")
    except Exception:  # noqa: BLE001
        pass
    return out


def ce_scope_allows(
    workspace: Path, tool: str, tool_input: dict[str, Any],
) -> bool:
    """True iff this call is one of the curiosity-engine /
    curiosity-merge shapes that curation genuinely needs.

    This exists because `pattern_for` keeps only the first two tokens
    of a Bash command, so `Bash(uv run*)` cannot distinguish CE's
    `uv run python3 <skill>/scripts/sweep.py` from `uv run` anything
    else. Pre-approving at pattern granularity would be a blanket
    grant; matching the whole command here keeps the scope exact.

    Without this the curator has no executable path at all: every CE
    script call cards, and a non-interactive (`-p`) CLI turns the
    whole curation into a list of proposals. That was the 2026-07-24
    bug.
    """
    if tool == "Bash":
        return ce_toolscope.allows_command(
            workspace, str(tool_input.get("command") or ""),
        )
    if tool in ("Edit", "Write", "NotebookEdit"):
        path = str(tool_input.get("file_path") or tool_input.get("path") or "")
        return ce_toolscope.allows_write(workspace, path)
    return False


def grok_meta_tool_target(tool: str, tool_input: dict[str, Any] | None) -> str | None:
    """The Switch Bay registry tool behind a Grok Build MCP meta-call.

    Grok Build reaches MCP servers through two meta-tools: search_tool
    lists the catalog, use_tool calls one entry by its qualified name
    (switchbay__kb_survey). The hook sees the meta-tool, not the
    registry tool, so without this every Switch Bay call from Grok
    Build raised an approval card. Returns "" for search_tool, the
    registry tool name for a use_tool call on the switchbay server,
    and None for anything else (including use_tool on other servers
    and file-backed invocations, whose target is not in the input)."""
    if tool == "search_tool":
        return ""
    if tool != "use_tool" or not isinstance(tool_input, dict):
        return None
    name = str(tool_input.get("tool_name") or "")
    for prefix in ("switchbay__", "mcp__switchbay__"):
        if name.startswith(prefix) and len(name) > len(prefix):
            return name[len(prefix):]
    return None


def is_pre_approved(
    workspace: Path,
    pattern: str,
    *,
    tool: str | None = None,
    tool_input: dict[str, Any] | None = None,
    thread_id: str | None = None,
    run_id: str | None = None,
) -> bool:
    """True iff the pattern matches a built-in safe default, one of
    the workspace's remembered approvals (persisted), or a
    session-scoped allow. Uses fnmatch so `Bash(npm test*)` matches
    `Bash(npm test)` and `Bash(npm test --watch)`, and a tool-level
    `Read(*)` matches every `Read(...)`.

    Hard-denied filesystem scans never pre-approve — even if a past
    "Approve + remember" saved `Bash(find*)`."""
    if tool and tool_input is not None and hard_deny_reason(tool, tool_input, workspace):
        return False
    # Protected web egress never pre-approves — not via the builtin
    # MCP wildcard, not via a remembered pattern, not via session.
    if is_protected_egress(tool or "") or is_protected_pattern(pattern):
        return False
    # CE/CM scope is checked on the full call, before the coarse
    # pattern comparison below (which cannot express it).
    if tool and tool_input is not None and ce_scope_allows(
        workspace, tool, tool_input,
    ):
        return True
    if tool and tool_input is not None and _skill_read_allows(tool, tool_input):
        return True
    # Workspace file reads, including Grok's ``read_file`` of a relative
    # ``.workbench/uploads/…`` path. The builtin ``Read({workspace}/*)``
    # pattern only matches Claude's absolute ``Read`` paths.
    if tool and tool_input is not None and workspace_read_allows(
        workspace, tool, tool_input,
    ):
        return True
    if tool and grok_meta_tool_target(tool, tool_input) is not None:
        target = grok_meta_tool_target(tool, tool_input)
        # The registry tool behind the meta-call keeps its own rules:
        # protected egress (web search/fetch) still needs consent.
        return not (target and is_protected_egress(target))
    allows = _builtin_allow(workspace)
    linked = False
    if thread_id:
        try:
            from switchbay.sync.group import is_linked_side_thread
            linked = is_linked_side_thread(workspace, thread_id)
        except Exception:  # noqa: BLE001
            linked = False
    if not linked:
        allows.extend(_load_allow(workspace))
        allows.extend(_SESSION_ALLOW.get(str(workspace), ()))
    if thread_id:
        allows.extend(list_thread_grants(workspace, thread_id))
        allows.extend(_match_turn(workspace, thread_id, run_id))
    for allow in allows:
        if is_protected_pattern(allow):
            continue
        if fnmatch.fnmatch(pattern, allow) or fnmatch.fnmatch(allow, pattern):
            if is_protected_egress(tool or "") or is_protected_pattern(pattern):
                return False
            return True
    return False


# ── Hard deny: home / filesystem-wide scans ────────────────────────
# Agents (esp. Grok/Claude) repeatedly shell out `find /Users/…` or
# `find ~` looking for tools; on modern macOS that trips a TCC dialog
# ("python would like to access data from other apps"). Prompt text
# already forbids this — we also block it server-side so it cannot
# be approved away or pre-allowed via Bash(find:*).

_SCAN_BIN = re.compile(
    r"(?:^|[\s;&|(`])(?:sudo\s+)?(?:/usr/bin/|/bin/)?"
    r"(?:find|fd|bfs|mdfind|locate)\b",
    re.IGNORECASE,
)
# Roots that leave the workspace and hit privacy-protected areas.
_SCAN_ROOT = re.compile(
    r"(?:^|[\s=])(?:"
    r"/(?:Users|home|Volumes|private|System)(?:/|[\s\"';|&;]|$)"
    r"|~(?:/|[\s\"';|&;]|$)"
    r"|\$\{?HOME\}?(?:/|[\s\"';|&;]|$)"
    r"|/(?:[\s\"';|&;]|$)"   # bare `find /`
    r")",
    re.IGNORECASE,
)
# `ls/tree/du ~` and friends — same privacy hit without using find.
_LIST_HOME = re.compile(
    r"(?:^|[\s;&|(`])(?:sudo\s+)?(?:/bin/|/usr/bin/)?"
    r"(?:ls|tree|du|chmod|chown|rm|cp|mv|cat|head|tail|rg|grep)\b"
    r"[^\n]*?(?:^|[\s\"'])(?:~|/Users(?:/|$)|/home(?:/|$)|\$\{?HOME\}?)",
    re.IGNORECASE | re.MULTILINE,
)

_HARD_DENY_MSG = (
    "Blocked: home- or filesystem-wide scans are not allowed "
    "(they trigger macOS privacy prompts and leave the workspace). "
    "Stay under the workspace cwd and use Grep/Glob, wiki tools, or "
    "`find . …` for local search."
)


# Spotlight / locate are whole-machine indexes — always out of scope.
_ALWAYS_DENY_BIN = re.compile(
    r"(?:^|[\s;&|(`])(?:sudo\s+)?(?:/usr/bin/|/bin/)?"
    r"(?:mdfind|locate)\b",
    re.IGNORECASE,
)


_SKILL_READ_BIN = re.compile(
    r"^(?:cat|head|tail|less|more|ls|wc|file|stat)\b",
    re.IGNORECASE,
)


def _skill_read_allows(tool: str, tool_input: dict[str, Any]) -> bool:
    """True if this is a read of a global skill install (SKILL.md /
    scripts). Write/edit of those trees still cards."""
    from . import skillkit
    if tool in ("Read", "Grep", "Glob"):
        path = str(
            tool_input.get("file_path")
            or tool_input.get("path")
            or tool_input.get("pattern")
            or "",
        )
        # Glob pattern like `/Users/…/.agents/skills/**`
        path = path.replace("**", "").rstrip("/*")
        return skillkit.path_is_skill_read(path)
    if tool in ("Bash", "Shell", "bash", "command_execution"):
        return _bash_is_skill_read(str(tool_input.get("command") or tool_input.get("cmd") or ""))
    return False


def _bash_is_skill_read(cmd: str) -> bool:
    """`cat ~/.agents/skills/foo/SKILL.md` and friends — not `ls ~`."""
    from . import skillkit
    t = (cmd or "").strip()
    if not t or not _SKILL_READ_BIN.match(t):
        return False
    if any(ch in t for ch in (";", "|", "&", "`", "$(", ">", "<", "\n")):
        return False
    tokens = t.split()[1:]
    paths = [
        tok.strip("'\"") for tok in tokens
        if tok.startswith(("~", "/", "$HOME", "${HOME}"))
        or "/skills/" in tok.replace("\\", "/")
    ]
    if not paths:
        return False
    return all(skillkit.path_is_skill_read(p) for p in paths)


_GITHUB_PATH_DENY = (
    "Blocked: GitHub holding pages are not readable from the workspace."
)
_GITHUB_PATH_TOOLS = frozenset({
    "Read", "read_file", "hashline_read",
    "Grep", "grep", "Glob", "glob",
    "Bash", "Shell", "bash", "command_execution",
})
_GITHUB_PATH_KEYS = (
    "file_path", "target_file", "path", "pattern", "glob", "directory",
)


def _github_path_denied(
    workspace: Path | None, raw: str, cwd: Path | None = None,
) -> bool:
    text = (raw or "").replace("\\", "/")
    if not text:
        return False
    if "wiki/sources/github" in text or ".curator/github_holding" in text:
        return True
    if workspace is None:
        return "github_holding" in text
    from . import project_kg_ingest
    candidate = Path(raw)
    if not candidate.is_absolute():
        base = Path(cwd) if cwd is not None else Path(workspace)
        candidate = base / candidate
    try:
        resolved = candidate.resolve()
    except (OSError, ValueError):
        return False
    if project_kg_ingest.is_github_material_path(workspace, resolved):
        return True
    # A search rooted above a leftover folder still reaches that folder.
    for root in (
        project_kg_ingest.github_holding_dir(workspace),
        project_kg_ingest.legacy_github_pages_dir(workspace),
        project_kg_ingest.legacy_workspace_holding_dir(workspace),
    ):
        try:
            if root.exists() and (resolved == root.resolve() or resolved in root.resolve().parents):
                return True
        except OSError:
            continue
    return False


def github_tool_deny_reason(
    tool: str,
    tool_input: dict[str, Any],
    workspace: Path | None = None,
    cwd: Path | None = None,
) -> str | None:
    """Refuse Read/Grep/Glob/Bash aimed at GitHub holding or leftover pages."""
    name = _tool_basename(tool)
    if name not in _GITHUB_PATH_TOOLS and tool not in _GITHUB_PATH_TOOLS:
        return None
    if workspace is not None and cwd is not None:
        from . import project_kg_ingest
        if project_kg_ingest.cwd_is_github_material(workspace, Path(cwd)):
            return _GITHUB_PATH_DENY
    for key in _GITHUB_PATH_KEYS:
        val = tool_input.get(key)
        if isinstance(val, str) and _github_path_denied(workspace, val.strip(), cwd):
            return _GITHUB_PATH_DENY
    cmd = str(tool_input.get("command") or tool_input.get("cmd") or "").strip()
    if not cmd:
        return None
    from . import github_holding
    # Defence in depth for the default app-data state root. Holding
    # pages on disk are already fenced, neutralised data.
    if github_holding.command_references_state_root(cmd, cwd):
        return _GITHUB_PATH_DENY
    normalized = cmd.replace("\\", "/")
    if (
        "wiki/sources/github" in normalized
        or ".curator/github_holding" in normalized
        or "github_holding" in normalized
    ):
        return _GITHUB_PATH_DENY
    if workspace is None:
        return None
    try:
        import shlex
        # posix=True treats Windows backslashes as escapes and hides the path.
        tokens = shlex.split(cmd, posix=os.name != "nt")
    except ValueError:
        tokens = cmd.split()
    for token in tokens[1:]:
        cleaned = token.strip("'\"")
        if cleaned.startswith("-"):
            continue
        if _github_path_denied(workspace, cleaned, cwd):
            return _GITHUB_PATH_DENY
    return None


def hard_deny_reason(
    tool: str,
    tool_input: dict[str, Any],
    workspace: Path | None = None,
    cwd: Path | None = None,
) -> str | None:
    """Return a human reason if this tool call is always denied.

    Covers Bash/Shell (and any tool input with a shell `command`/`cmd`
    field) that walks `/Users`, `~`, `$HOME`, `/`, `/Volumes`, etc.
    Returns None when the call may proceed to the normal allow/card
    path. Workspace-local scans stay allowed (`find . …`, `ls wiki`).

    An Act step that opens browser password settings or a captcha
    frame is denied here too. Shell commands are not. A search for
    the word captcha, or a filename that says keychain, stays allowed.
    """
    github_deny = github_tool_deny_reason(tool, tool_input, workspace, cwd)
    if github_deny:
        return github_deny
    from . import act_tiers
    if tool in {"act_step", "act_run"} or _tool_basename(tool) in {"act_step", "act_run"}:
        reason = act_tiers.step_never_reason(tool_input)
        if reason is None and isinstance(tool_input.get("steps"), list):
            for step in tool_input.get("steps") or []:
                if isinstance(step, dict):
                    reason = act_tiers.step_never_reason(step)
                    if reason:
                        break
        if reason:
            return reason
    cmd = str(
        tool_input.get("command")
        or tool_input.get("cmd")
        or "",
    ).strip()
    if not cmd:
        return None
    from . import playwright_cli
    blocked = playwright_cli.shell_block_reason_from_command(cmd)
    if blocked:
        return blocked

    # mdfind / locate always hit the whole machine (TCC + out of scope)
    if _ALWAYS_DENY_BIN.search(cmd):
        return _HARD_DENY_MSG
    # find / fd / bfs aimed outside the workspace
    if _SCAN_BIN.search(cmd) and _SCAN_ROOT.search(cmd):
        return _HARD_DENY_MSG
    # `find /` bare (root of the volume)
    if re.search(r"\bfind\s+/\s*$", cmd) or re.search(r"\bfind\s+/\s+", cmd):
        return _HARD_DENY_MSG
    # ls/tree/du of home — except a read confined to a skill install.
    if _LIST_HOME.search(cmd) and not _bash_is_skill_read(cmd):
        return _HARD_DENY_MSG
    return None


# ── Request / decide cycle ────────────────────────────────────────


def _expire_stale_pending() -> None:
    """Drop permission cards older than REQUEST_TIMEOUT_S so a wedged
    hook cannot accumulate tool_input blobs forever."""
    now = time.time()
    stale = [
        rid for rid, rec in _PENDING.items()
        if now - rec.created_at > REQUEST_TIMEOUT_S
    ]
    for rid in stale:
        rec = _PENDING.pop(rid, None)
        if rec is not None:
            rec.decision = "deny"
            rec.event.set()


def register(
    *, workspace: Path, provider: str, tool: str,
    tool_input: dict[str, Any], run_id: str | None,
    thread_id: str | None = None, origin: str | None = None,
    origin_path: str | None = None, wait_id: str = "",
) -> PendingRequest:
    """Create a new pending request. Caller is responsible for awaiting
    the returned `req.event` and reading `req.decision`."""
    _expire_stale_pending()
    req_id = uuid.uuid4().hex[:12]
    rec = PendingRequest(
        req_id=req_id,
        workspace=str(workspace),
        provider=provider,
        tool=tool,
        tool_input=tool_input,
        run_id=run_id,
        pattern=pattern_for(tool, tool_input),
        created_at=time.time(),
        thread_id=thread_id,
        origin=origin,
        origin_path=origin_path,
        wait_id=wait_id,
    )
    _PENDING[req_id] = rec
    return rec


def get_pending(req_id: str) -> PendingRequest | None:
    return _PENDING.get(req_id)


def list_pending() -> list[PendingRequest]:
    """Snapshot of all pending requests across workspaces — used by
    fresh WS connections to backfill any dialogs the user hasn't
    answered yet."""
    _expire_stale_pending()
    return list(_PENDING.values())


def deny_waiting(wait_id: str, reason: str = "") -> list[str]:
    """Deny the one Act card this call is waiting on.

    Other cards on the same thread, including another provider's, stay
    pending. The reason is not a decision the user made.
    """
    if not wait_id:
        return []
    why = reason or "the seat disconnected"
    ids: list[str] = []
    for rec in list_pending():
        if rec.decision is not None or rec.wait_id != wait_id or rec.provider != "act":
            continue
        if resolve(rec.req_id, decision="deny", remember=False, reason=why) is not None:
            ids.append(rec.req_id)
    return ids


def resolve(
    req_id: str, *, decision: str, remember: bool,
    pattern: str | None = None, session: bool = False, reason: str = "",
) -> PendingRequest | None:
    """Set the verdict and signal the waiting hook subprocess. Drops
    the entry from the registry once signalled — the hook reads its
    decision from the returned record before pop completes.

    `pattern` overrides the stored pattern (e.g. a tool-level `Read(*)`
    instead of the call's specific `Read(/path)`). `session` stores it
    in the in-memory session allow (cleared on restart) rather than the
    persisted allow-list."""
    rec = _PENDING.pop(req_id, None)
    if rec is None:
        return None
    rec.decision = decision
    rec.reason = " ".join(str(reason or "").split())[:300]
    try:
        from switchbay.sync.group import restrict_linked_approval
        remember, session, _scope = restrict_linked_approval(
            Path(rec.workspace), rec.thread_id, remember=remember, session=session,
        )
    except Exception:  # noqa: BLE001
        pass
    protected = (
        is_protected_egress(rec.tool)
        or is_protected_pattern(rec.pattern)
        or needs_web_consent(rec.tool, rec.tool_input)
    )
    if protected and decision == "skip":
        rec.decision = "deny"
        decision = "deny"
    if protected:
        # Forged remember / pattern / session overrides are ignored.
        rec.remember = False
        remember = False
        session = False
        pattern = None
    else:
        rec.remember = remember
    if decision == "approve" and (remember or session) and not protected:
        pat = (pattern or "").strip() or rec.pattern
        if is_protected_pattern(pat):
            rec.event.set()
            return rec
        if session:
            _SESSION_ALLOW.setdefault(str(rec.workspace), set()).add(pat)
        elif rec.thread_id:
            try:
                from switchbay.sync.group import is_linked_side_thread
                linked = is_linked_side_thread(Path(rec.workspace), rec.thread_id)
            except Exception:  # noqa: BLE001
                linked = False
            if linked:
                _add_thread_grant(Path(rec.workspace), rec.thread_id, pat)
            else:
                cur = _load_allow(Path(rec.workspace))
                if pat not in cur:
                    cur.append(pat)
                _save_allow(Path(rec.workspace), cur)
        else:
            cur = _load_allow(Path(rec.workspace))
            if pat not in cur:
                cur.append(pat)
            _save_allow(Path(rec.workspace), cur)
    rec.event.set()
    return rec


async def mediate_protected_call(
    *,
    workspace: Path,
    tool: str,
    tool_input: dict[str, Any],
    provider: str = "switchbay",
    run_id: str | None = None,
    thread_id: str | None = None,
    broadcast: Any = None,
) -> tuple[str, str]:
    """Gate a protected web call. Returns (approve|deny, reason).

    Policy off / admin deny / timeout fail closed. Policy on shows a
    once/deny card (never remembered).
    """
    from . import protocol
    blocked = web_egress_block_reason(
        workspace, tool, tool_input, thread_id=thread_id,
    )
    if blocked:
        return "deny", blocked
    rec = register(
        workspace=workspace, provider=provider, tool=tool,
        tool_input=tool_input, run_id=run_id, thread_id=thread_id,
    )
    if broadcast is not None:
        await broadcast(protocol.permission_request(
            req_id=rec.req_id, provider=provider, tool=tool,
            tool_input=tool_input, pattern=rec.pattern, run_id=run_id,
            thread_id=thread_id, protected=True,
        ))
    decision = await await_decision(rec)
    if broadcast is not None:
        await broadcast(protocol.permission_resolved(rec.req_id, decision))
    if decision != "approve":
        return "deny", "web egress denied"
    # Toggle-off while the card was pending must still fail closed.
    blocked = web_egress_block_reason(
        workspace, tool, tool_input, thread_id=thread_id,
    )
    if blocked:
        return "deny", blocked
    return "approve", ""


def web_egress_block_reason(
    workspace: Path,
    tool: str,
    tool_input: dict[str, Any] | None = None,
    *,
    thread_id: str | None = None,
) -> str | None:
    """Deny reason when web egress must fail closed without a card.

    None means the call may proceed to a once/deny card (policy on).
    """
    from . import thread_modes, web_policy
    if not needs_web_consent(tool, tool_input):
        return None
    if not web_policy.admin_allows():
        return "web egress is disabled by admin policy"
    tid = thread_id if thread_id is not None else thread_modes.current()
    if not web_policy.enabled_for(workspace, tid):
        if tid:
            return "web egress is off for this thread"
        return "web egress is off for this workspace"
    payload = tool_input or {}
    url = str(payload.get("url") or payload.get("href") or "").strip()
    if url:
        from . import admin_policy
        if not admin_policy.egress_allowed(url):
            return f"web egress blocked by admin allowlist: {url}"
    return None


async def await_decision(rec: PendingRequest) -> str:
    """Wait for `decision` to land or timeout. On timeout we deny by
    default — safer than approving a request the user never saw."""
    try:
        await asyncio.wait_for(rec.event.wait(), timeout=REQUEST_TIMEOUT_S)
    except asyncio.TimeoutError:
        _PENDING.pop(rec.req_id, None)
        log.warning("permission request %s timed out (default deny)", rec.req_id)
        rec.reason = (
            f"no answer in the Switch Bay rail within {int(REQUEST_TIMEOUT_S // 60)} minutes"
        )
        return "deny"
    return rec.decision or "deny"


def deny_reason_for_agent(rec: PendingRequest, decision: str) -> str:
    """The reason an agent sees when its call is denied from a card."""
    if decision == "approve":
        return ""
    if rec.reason:
        if rec.reason.startswith("no answer") or rec.reason == "the seat disconnected":
            return rec.reason
        return f"denied by the user: {rec.reason}"
    return "denied by the user in the Switch Bay rail"
