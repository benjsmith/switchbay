"""Launch log for the subscription CLI providers.

Grok Build, Claude Code, Codex and Muse Code run as separate programs.
Switch Bay sees what they stream back, but the tools they run themselves
(their shell, file edits, web requests) stay inside the CLI. So for every
launch that belongs to a run, Switch Bay writes two rows:

* ``cli_invoked`` when the CLI starts, with the command line (the prompt
  and instructions replaced by placeholders) and the attempt;
* ``cli_ended`` when it stops, with how it ended: finished, failed (with
  the error and exit code) or stopped before it finished.

A launch with an invoked row and no ended row was cut off with Switch
Bay itself (a crash or a kill). Before a retry or a resumed node launches
again under the same run id, ``recorded`` reads the earlier attempts'
rows and adds a note to the instructions, so the agent checks what the
earlier launch already did instead of redoing it blind.

Switch Bay tools a CLI calls through the MCP bridge have their own,
finer record (``tool_calls``): those are skipped on a retry.

Claude Code and Codex also log the tools they run themselves (shell,
file edits, MCP servers of the user's) through hooks
(``cli_tool_hook``). That log is shown to the retry but never used to
skip a call. Codex's hosted web search and Grok Build's and Muse Code's
own tools are not logged.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Iterable

from . import base

log = logging.getLogger(__name__)

INVOKED = "cli_invoked"
ENDED = "cli_ended"
_ARG_CAP = 300

# Providers whose Switch Bay tools go through the MCP bridge and so are
# recorded per call. Muse Code has no MCP support: it only gets the
# launch log.
LABELS = {
    "grok-build": "Grok Build",
    "claude-code": "Claude Code",
    "openai-codex": "Codex",
    "muse-code": "Muse Code",
}
BRIDGED = frozenset({"grok-build", "claude-code", "openai-codex"})
# Providers whose own tools are logged through hooks.
HOOK_LOGGED = frozenset({"claude-code", "openai-codex"})
_CALLS_SHOWN = 20
_CALL_LINE_CAP = 160


def command_text(argv: Iterable[str], hidden: dict[str, str | None] | None = None) -> list[str]:
    """argv as it is logged: each hidden value (prompt, instructions) is
    replaced by its placeholder and long arguments are shortened."""
    swap = {v: k for k, v in (hidden or {}).items() if v}
    out: list[str] = []
    for arg in argv:
        arg = str(arg)
        if arg in swap:
            out.append(swap[arg])
        elif len(arg) > _ARG_CAP:
            out.append(f"{arg[:_ARG_CAP]}…({len(arg)} chars)")
        else:
            out.append(arg)
    return out


class Invocation:
    """The launch log for one provider call that belongs to a run."""

    def __init__(self, provider: str, workspace: Path, run_id: str, attempt: str, thread_id: str) -> None:
        self.provider = provider
        self.workspace = workspace
        self.run_id = run_id
        self.attempt = attempt
        self.thread_id = thread_id
        self.launches = 0
        self.returncode: int | None = None
        self.done = False
        self._ended = False

    @classmethod
    def for_request(cls, provider: str, req: base.ChatRequest) -> "Invocation | None":
        if not (req.run_id and req.attempt_id and req.record_thread and req.workspace):
            return None
        return cls(provider, Path(req.workspace), req.run_id, req.attempt_id, req.record_thread)

    def _append(self, kind: str, summary: str, payload: dict[str, Any]) -> None:
        from .. import conversations

        try:
            conversations.append_event(
                self.workspace, self.thread_id, kind, summary,
                source=f"agent:{self.provider}", actor=self.provider,
                run_id=self.run_id,
                payload={**payload, "provider": self.provider, "attempt": self.attempt,
                         "hide_from_rail": True},
            )
        except Exception:  # noqa: BLE001 — the log never blocks a launch
            log.exception("could not write %s for run %s", kind, self.run_id)

    async def started(self, argv: Iterable[str], *, prompt: str | None = None,
                      system: str | None = None) -> None:
        """Log a launch. Call right before the CLI process starts."""
        if self.launches and not self._ended:
            # A second launch in one call (Codex falls back to a fresh
            # session when it cannot resume): close the first one.
            await asyncio.to_thread(self.ended, "failed", "replaced by a fresh launch")
        self.launches += 1
        self._ended = False
        self.returncode = None
        command = command_text(argv, {"<prompt>": prompt, "<instructions>": system})
        await asyncio.to_thread(
            self._append, INVOKED, f"{LABELS.get(self.provider, self.provider)} started",
            {"command": command, "at": time.time()},
        )

    def ended(self, outcome: str, detail: str = "") -> None:
        if self._ended or not self.launches:
            return
        self._ended = True
        self._append(
            ENDED, f"{LABELS.get(self.provider, self.provider)} {outcome}",
            {"outcome": outcome, "returncode": self.returncode, "detail": detail[:400],
             "at": time.time()},
        )


def earlier_launches(workspace: Path, run_id: str, attempt: str) -> list[dict[str, Any]]:
    """Launches of this run by other attempts, oldest first, each with
    its ending (None when no ended row was written)."""
    from .. import conversations

    launches: list[dict[str, Any]] = []
    by_attempt: dict[str, list[dict[str, Any]]] = {}
    for row in conversations.run_cli_rows(workspace, run_id):
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        att = str(payload.get("attempt") or "")
        if att == attempt:
            continue
        if row["kind"] == INVOKED:
            entry = {"provider": payload.get("provider"), "command": payload.get("command") or [],
                     "at": payload.get("at"), "attempt": att, "end": None}
            launches.append(entry)
            by_attempt.setdefault(att, []).append(entry)
        elif row["kind"] == ENDED:
            for entry in by_attempt.get(att, []):
                if entry["end"] is None:
                    entry["end"] = payload
    return launches


def _when(at: Any) -> str:
    try:
        return datetime.fromtimestamp(float(at)).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    except (TypeError, ValueError, OverflowError, OSError):
        return "an unknown time"


def _ending(end: dict[str, Any] | None) -> str:
    if not end:
        return "no recorded end: it was cut off while running, so some of its work may be done"
    outcome = end.get("outcome")
    rc = end.get("returncode")
    if outcome == "finished":
        return "finished"
    if outcome == "failed":
        detail = str(end.get("detail") or "").strip()
        code = f" (exit code {rc})" if rc not in (None, 0) else ""
        return f"failed{code}: {detail}" if detail else f"failed{code}"
    return "stopped before it finished"


def _call_text(call: dict[str, Any]) -> str:
    """One earlier tool call as a short line: name, main argument, outcome."""
    name = str(call.get("name") or "tool")
    args = call.get("input")
    detail = ""
    if isinstance(args, dict):
        for key in ("command", "file_path", "path", "url", "query", "pattern"):
            if isinstance(args.get(key), str) and args[key]:
                detail = args[key]
                break
        else:
            detail = json.dumps(args, ensure_ascii=False, default=str)
    elif args is not None:
        detail = str(args)
    detail = " ".join(detail.split())
    outcome = {
        "done": "done", "failed": "failed", "returned": "returned (outcome not reported)",
    }.get(str(call.get("outcome")), "no result logged: cut off or not seen")
    line = f"{name} {detail}".strip()
    if len(line) > _CALL_LINE_CAP:
        line = line[:_CALL_LINE_CAP] + "…"
    return f"{line} — {outcome}"


def retry_note(
    provider: str, launches: list[dict[str, Any]],
    tool_calls: list[dict[str, Any]] | None = None,
) -> str:
    """Instructions text for a launch that follows earlier attempts.
    ``tool_calls`` are the earlier attempts' own-tool calls from the hook
    log (Claude Code and Codex)."""
    if not launches:
        return ""
    lines = ["Earlier attempts of this run already launched a coding agent:"]
    for entry in launches:
        label = LABELS.get(str(entry.get("provider")), str(entry.get("provider") or "an agent"))
        cmd = " ".join(str(a) for a in entry.get("command") or [])
        lines.append(f"- {_when(entry.get('at'))}, {label}: `{cmd}`. Outcome: {_ending(entry.get('end'))}.")
    if provider in BRIDGED:
        lines.append(
            "Switch Bay tools those attempts called were recorded. If you call one again "
            "with the same arguments it is not run again; you get the recorded result."
        )
    if provider in HOOK_LOGGED:
        calls = tool_calls or []
        if calls:
            shown = calls[-_CALLS_SHOWN:]
            lines.append("Shell commands, file edits and other tools they ran themselves, oldest first:")
            if len(calls) > len(shown):
                lines.append(f"({len(calls) - len(shown)} earlier calls not shown)")
            lines.extend(f"- {_call_text(c)}" for c in shown)
        else:
            lines.append("No calls of their own tools were logged.")
        lines.append(
            "That list is a log, not a guard: these calls are not skipped if you make them "
            "again, and web searches the agent ran itself are not in it. Before you redo a "
            "step, check the workspace for its effect, and do not repeat a step that is "
            "already done. Say which steps you skipped."
        )
    else:
        lines.append(
            "What they did with their own tools (shell commands, file edits, web requests) "
            "was not recorded. Before you redo a step, check the workspace for its effect, "
            "and do not repeat a step that is already done. Say which steps you skipped."
        )
    return "\n".join(lines)


def with_retry_note(provider: str, req: base.ChatRequest) -> base.ChatRequest:
    if not (req.run_id and req.attempt_id and req.workspace):
        return req
    try:
        launches = earlier_launches(Path(req.workspace), req.run_id, req.attempt_id)
    except Exception:  # noqa: BLE001 — a missing log never blocks a launch
        log.exception("could not read earlier launches for run %s", req.run_id)
        return req
    calls: list[dict[str, Any]] = []
    if launches and provider in HOOK_LOGGED:
        try:
            from .. import cli_tool_hook

            calls = [c for c in cli_tool_hook.earlier_calls(Path(req.workspace), req.run_id, req.attempt_id)
                     if c.get("provider") == provider]
        except Exception:  # noqa: BLE001 — a missing log never blocks a launch
            log.exception("could not read earlier tool calls for run %s", req.run_id)
    note = retry_note(provider, launches, calls)
    if not note:
        return req
    system = f"{req.system}\n\n{note}" if req.system else note
    return dataclasses.replace(req, system=system)


Inner = Callable[[base.ChatRequest, "Invocation | None"], AsyncIterator[base.ChunkEvent]]


async def recorded(provider: str, req: base.ChatRequest, inner: Inner) -> AsyncIterator[base.ChunkEvent]:
    """Run ``inner`` with the launch log and the retry note. ``inner``
    calls ``inv.started(argv, …)`` right before it starts the CLI and
    sets ``inv.returncode`` once the process has exited."""
    req = await asyncio.to_thread(with_retry_note, provider, req)
    inv = Invocation.for_request(provider, req)
    stream = inner(req, inv)
    try:
        async for ev in stream:
            if inv is not None and isinstance(ev, base.DoneChunk):
                inv.done = True
            yield ev
    except base.ProviderError as exc:
        if inv is not None:
            inv.ended("failed", str(exc))
        raise
    except (asyncio.CancelledError, GeneratorExit):
        if inv is not None:
            inv.ended("finished" if inv.done else "stopped")
        raise
    except Exception as exc:
        if inv is not None:
            inv.ended("failed", f"{type(exc).__name__}: {exc}")
        raise
    else:
        if inv is not None:
            inv.ended("finished" if inv.done else "stopped")
    finally:
        await stream.aclose()
