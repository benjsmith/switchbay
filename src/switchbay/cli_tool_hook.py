"""Log the tools a subscription CLI runs itself.

Claude Code and Codex run their own shell, file-edit and web tools
inside the CLI. Both can call a command at the start and end of every
such tool call (hooks). Switch Bay points them at the generated script
that calls ``main`` here, which writes one row per event to the
workspace log under the run's id:

* ``cli_tool_called`` when the CLI is about to run a tool (Codex only;
  Claude Code's start-of-call hook is the permission hook);
* ``cli_tool_result`` when the tool returned, or failed.

The rows are a log, nothing more: they are never matched against a later
call (that is what ``tool_calls`` does for the Switch Bay tools the CLI
reaches through the MCP bridge, which this module skips so they are not
logged twice). A retry reads them back to tell the new launch what the
earlier ones already did (``llmgateway.cli_record``).

Calls the CLI makes on its own servers, such as Codex's hosted web
search, do not go through hooks and are not logged.

A hook must never break the CLI's tool call: every failure here is
swallowed and the exit code is always 0.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

from . import tool_calls

CALLED = "cli_tool_called"
RESULT = "cli_tool_result"
KINDS = (CALLED, RESULT)

# One field of a payload is cut here; a whole row stays small enough
# that a long shell session does not bloat the log.
_FIELD_CAP = 1000
_OUTPUT_CAP = 600
_BRIDGE_PREFIX = "mcp__switchbay"


def _clip(value: Any, cap: int = _FIELD_CAP) -> Any:
    """``value`` with every string cut to ``cap`` characters."""
    if isinstance(value, str):
        return value if len(value) <= cap else f"{value[:cap]}…({len(value)} chars)"
    if isinstance(value, dict):
        return {str(k): _clip(v, cap) for k, v in list(value.items())[:40]}
    if isinstance(value, (list, tuple)):
        return [_clip(v, cap) for v in list(value)[:40]]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _clip(str(value), cap)


def _excerpt(value: Any) -> str:
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(value)
    return text if len(text) <= _OUTPUT_CAP else f"{text[:_OUTPUT_CAP]}…({len(text)} chars)"


def _is_bridge_tool(name: str) -> bool:
    """A Switch Bay tool reached through the MCP bridge: recorded there."""
    return name.startswith(_BRIDGE_PREFIX)


def _failed(provider: str, event: str, response: Any) -> bool | None:
    """True/False when the event says how the tool ended, else None.

    Claude Code runs PostToolUse only for a call that succeeded and
    PostToolUseFailure for one that failed. Codex runs PostToolUse for
    every call that produced output, a non-zero shell exit included, so
    there the outcome is only known when the response carries it."""
    if event == "PostToolUseFailure":
        return True
    if isinstance(response, dict):
        if response.get("is_error") is True or response.get("isError") is True:
            return True
        code = response.get("exit_code", response.get("exitCode"))
        if isinstance(code, int):
            return code != 0
    if provider == "claude-code":
        return False
    return None


def row_for(provider: str, event: Mapping[str, Any], environ: Mapping[str, str]) -> dict[str, Any] | None:
    """The row to write for one hook event, or None when the event is
    not one to log (no run, not a tool event, a bridged Switch Bay tool)."""
    run_id = str(environ.get(tool_calls.RUN_ENV) or "").strip()
    attempt = str(environ.get(tool_calls.ATTEMPT_ENV) or "").strip()
    thread_id = str(environ.get(tool_calls.THREAD_ENV) or "").strip()
    if not (run_id and attempt and thread_id):
        return None
    hook = str(event.get("hook_event_name") or "")
    name = str(event.get("tool_name") or "")
    if hook not in ("PreToolUse", "PostToolUse", "PostToolUseFailure") or not name:
        return None
    if _is_bridge_tool(name):
        return None
    payload: dict[str, Any] = {
        "provider": provider, "attempt": attempt, "name": name,
        "tool_use_id": str(event.get("tool_use_id") or ""),
        "input": _clip(event.get("tool_input")),
        "hide_from_rail": True,
    }
    if hook == "PreToolUse":
        kind = CALLED
    else:
        kind = RESULT
        response = event.get("tool_response")
        if hook == "PostToolUseFailure":
            response = event.get("error", response)
        failed = _failed(provider, hook, event.get("tool_response"))
        payload["failed"] = failed
        payload["output"] = _excerpt(response) if response is not None else ""
    return {
        "thread": thread_id, "run": run_id, "kind": kind, "payload": payload,
        "summary": f"{name} {'called' if kind == CALLED else 'returned'}",
        "ref": payload["tool_use_id"] or None,
    }


def main(provider: str, workspace: str, stdin_text: str, environ: Mapping[str, str] | None = None) -> None:
    """Write the row for one hook event. Never raises."""
    try:
        event = json.loads(stdin_text or "{}")
        if not isinstance(event, dict):
            return
        row = row_for(provider, event, os.environ if environ is None else environ)
        if row is None:
            return
        from . import conversations

        conversations.append_event(
            Path(workspace), row["thread"], row["kind"], row["summary"],
            source=f"agent:{provider}", actor=provider, ref_id=row["ref"],
            run_id=row["run"], payload=row["payload"],
        )
    except Exception:  # noqa: BLE001 — a log line never blocks a tool call
        return


def earlier_calls(workspace: Path, run_id: str, attempt: str) -> list[dict[str, Any]]:
    """The CLI-run tool calls of this run's other attempts, oldest first.
    Each entry has the call's name, input, provider, attempt and its
    outcome: ``done``, ``failed``, ``returned`` (it returned; the CLI did not say
    whether it worked), or None when no result was logged."""
    from . import conversations

    calls: list[dict[str, Any]] = []
    open_by_id: dict[tuple[str, str], dict[str, Any]] = {}
    for row in conversations.run_cli_tool_rows(workspace, run_id):
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        att = str(payload.get("attempt") or "")
        if att == attempt:
            continue
        tid = str(payload.get("tool_use_id") or "")
        if row["kind"] == CALLED:
            entry = {
                "provider": payload.get("provider"), "attempt": att,
                "name": payload.get("name"), "input": payload.get("input"),
                "outcome": None,
            }
            calls.append(entry)
            if tid:
                open_by_id[(att, tid)] = entry
        elif row["kind"] == RESULT:
            entry = open_by_id.get((att, tid)) if tid else None
            if entry is None:
                entry = {
                    "provider": payload.get("provider"), "attempt": att,
                    "name": payload.get("name"), "input": payload.get("input"),
                    "outcome": None,
                }
                calls.append(entry)
            failed = payload.get("failed")
            entry["outcome"] = "failed" if failed else ("done" if failed is False else "returned")
    return calls
