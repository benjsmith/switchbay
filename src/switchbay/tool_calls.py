"""Tool-call key: a retried or resumed run does not run a tool again.

Before a tool runs, a ``tool_called`` row is written with a key made of
the run id, the tool name and the normalised input. A later attempt of
the same run (a provider retry, which keeps the failed run's id, or a
resumed orchestration node) that asks for a call with the same key gets
the recorded result instead of a second run. Rows from the current
attempt never match, so a model that deliberately repeats a call within
one attempt still runs it. A tool whose row was written but whose result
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
