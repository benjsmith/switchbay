"""Tool-call key: a retried or resumed run does not run a tool again.

Before a tool runs, a ``tool_called`` row is written with a key made of
the run id, the tool name and the normalised input. A later attempt of
the same run (a provider retry, which keeps the failed run's id, or a
resumed orchestration node) that asks for a call with the same key gets
the recorded result instead of a second run. Rows from the current
attempt never match, so a model that deliberately repeats a call within
one attempt still runs it. The tool bridges (the MCP server that CLI
agents such as Grok Build use, and Pi's tool server) keep the same record
through ``BridgeRecord``. A tool whose row was written but whose result
was not (the process stopped after the row landed) is not run again
either: the row is written before the tool starts, so the tool may
already have done its work.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

from . import conversations

CALLED = "tool_called"


def new_attempt() -> str:
    return f"att-{uuid.uuid4().hex[:12]}"


def call_key(run_id: str, name: str, tool_input: Any) -> str:
    """run id + tool name + input with sorted keys and no whitespace."""
    canon = json.dumps(
        tool_input if tool_input is not None else {},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str,
    )
    raw = "\x00".join((run_id, name, canon)).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class Ledger:
    """The tool rows one attempt of a run can match against.

    Loaded once per attempt. Each earlier-attempt row is used at most
    once, so an earlier attempt that made the same call twice lets the
    retry skip both, and a third identical call runs.
    """

    def __init__(self, workspace: Path, run_id: str, attempt: str) -> None:
        self.workspace = workspace
        self.run_id = run_id
        self.attempt = attempt
        self._earlier: dict[str, list[str]] = {}
        self._results: dict[str, Any] = {}
        for row in conversations.run_tool_rows(workspace, run_id):
            payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
            ref = str(row.get("ref_id") or "")
            if row["kind"] == CALLED:
                if payload.get("attempt") == attempt:
                    continue
                key = str(payload.get("key") or "")
                if key:
                    self._earlier.setdefault(key, []).append(ref)
            elif row["kind"] == "tool_result" and ref:
                self._results[ref] = payload

    def take(self, name: str, tool_input: Any) -> dict[str, Any] | None:
        """The recorded outcome when an earlier attempt already made this
        call, else None. A taken row does not match again."""
        refs = self._earlier.get(call_key(self.run_id, name, tool_input))
        if not refs:
            return None
        ref = refs.pop(0)
        recorded = self._results.get(ref)
        return {"ref_id": ref, "result": recorded}

    def record(self, thread_id: str, name: str, tool_input: Any, tool_use_id: str) -> None:
        """Write the ``tool_called`` row. Call before the tool runs."""
        conversations.append_event(
            self.workspace, thread_id, CALLED, f"{name} called",
            source="rail", actor=name, ref_id=tool_use_id, run_id=self.run_id,
            payload={
                "key": call_key(self.run_id, name, tool_input),
                "attempt": self.attempt,
                "hide_from_rail": True,
            },
        )


def skipped_content(name: str, taken: dict[str, Any]) -> str:
    """What the model sees for a call that was not run again."""
    recorded = taken.get("result")
    if isinstance(recorded, dict):
        if "output" in recorded:
            body = json.dumps(recorded["output"], default=str)
        elif "content" in recorded:
            body = str(recorded["content"])
        else:
            body = json.dumps(recorded, default=str)
        return (
            f"{name} already ran with these arguments in an earlier attempt "
            f"of this run and was not run again. Its result: {body}"
        )
    return (
        f"{name} already ran with these arguments in an earlier attempt of "
        "this run and was not run again. Its result was not recorded; check "
        "its effect before relying on it."
    )


# ── Tool bridges ─────────────────────────────────────────────────────
# Grok Build, Claude Code and the other CLI agents call Switchbay tools
# through the MCP server; Pi calls them through pi_tool_server. Those run
# in a child process, so the spawn passes the run in these variables.
RUN_ENV = "CSWY_RUN_ID"
ATTEMPT_ENV = "CSWY_ATTEMPT_ID"
THREAD_ENV = "CSWY_RECORD_THREAD"
TURN_ENV = "CSWY_TURN_ID"


def record_env(run_id: str | None, attempt: str | None, thread_id: str | None) -> dict[str, str]:
    """Variables a spawn sets so its tool bridge records calls. Empty
    when any part is missing: the bridge then runs tools unrecorded."""
    if not (run_id and attempt and thread_id):
        return {}
    return {RUN_ENV: run_id, ATTEMPT_ENV: attempt, THREAD_ENV: thread_id}


class BridgeRecord:
    """The tool-call record for one bridge process (one CLI turn or one
    Pi session). Same rows and key as the chat and node loops."""

    def __init__(self, workspace: Path, run_id: str, attempt: str, thread_id: str) -> None:
        self.workspace = workspace
        self.run_id = run_id
        self.attempt = attempt
        self.thread_id = thread_id
        self._ledger: Ledger | None = None

    @classmethod
    def from_env(cls, workspace: Path, environ: Any) -> "BridgeRecord | None":
        run_id = str(environ.get(RUN_ENV) or "").strip()
        attempt = str(environ.get(ATTEMPT_ENV) or "").strip()
        thread_id = str(environ.get(THREAD_ENV) or "").strip()
        if not (run_id and attempt and thread_id):
            return None
        return cls(workspace, run_id, attempt, thread_id)

    def _get_ledger(self) -> Ledger:
        if self._ledger is None:
            self._ledger = Ledger(self.workspace, self.run_id, self.attempt)
        return self._ledger

    def call(self, name: str, tool_input: Any, run: Any) -> tuple[Any, dict[str, Any] | None]:
        """Run ``run()`` unless an earlier attempt already made this call.

        Returns ``(output, None)`` after a run, or ``(None, taken)`` when
        the call was skipped; ``skipped_content(name, taken)`` is the text
        to hand back. A ``tool_result`` row follows every run, including
        one that raised (the exception is re-raised after the row).
        """
        ledger = self._get_ledger()
        taken = ledger.take(name, tool_input)
        if taken is not None:
            return None, taken
        ref = f"bridge-{uuid.uuid4().hex[:16]}"
        ledger.record(self.thread_id, name, tool_input, ref)
        try:
            out = run()
        except Exception as exc:
            self._result(name, ref, {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:400]})
            raise
        ok = not (isinstance(out, dict) and out.get("ok") is False)
        self._result(name, ref, {"ok": ok, "output": out})
        return out, None

    def _result(self, name: str, ref: str, payload: dict[str, Any]) -> None:
        conversations.append_event(
            self.workspace, self.thread_id, "tool_result", f"{name} (bridge)",
            source="bridge", actor=name, ref_id=ref, run_id=self.run_id,
            payload={**payload, "hide_from_rail": True},
        )
