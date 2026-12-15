"""Long-lived tool server for the Pi pack.

Pi used to spawn one Python process per tool call
(python -m switchbay.ce_cli). Each call paid interpreter start and the
tool-registry import again. This server keeps one process per Pi
session and answers tool calls over JSON lines on stdin/stdout:

    python -m switchbay.pi_tool_server --workspace W

    request:  {"id": "7", "tool": "search_wiki", "input": {"query": "x"}}
    response: {"id": "7", "outcome": "ok", "result": {...}}

Calls run one at a time, in arrival order, so two wiki writes never
interleave. Stdin EOF ends the server. The tool allowlist comes from
SWITCHBAY_PACKAGE_TOOLS, the same variable ce_cli honours. Inputs that
name files outside the workspace or inside a .git directory are
refused before the tool runs (pi_scope).

Inside a Switchbay run (CSWY_RUN_ID, CSWY_ATTEMPT_ID and CSWY_RECORD_THREAD
set by the spawn) every call is recorded before it runs, and a call an
earlier attempt of the run already made answers with outcome "skipped"
and the recorded result instead of running again.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Literal

from .ce_cli import parse_allowlist
from .pi_scope import out_of_scope

Outcome = Literal["ok", "tool_error", "skipped", "refused", "bad_request", "crashed"]


@dataclass(frozen=True)
class Request:
    id: str
    tool: str
    input: dict[str, Any]


@dataclass(frozen=True)
class Response:
    id: str
    outcome: Outcome
    result: Any = None
    error: str = ""

    def to_line(self) -> str:
        body: dict[str, Any] = {"id": self.id, "outcome": self.outcome}
        if self.outcome in ("ok", "tool_error", "skipped"):
            body["result"] = self.result
        if self.error:
            body["error"] = self.error
        return json.dumps(body, default=str) + "\n"


def parse_request(line: str) -> Request | Response:
    """Trust boundary: everything on stdin comes from the Pi extension."""
    try:
        raw = json.loads(line)
    except json.JSONDecodeError as exc:
        return Response(id="", outcome="bad_request", error=f"not JSON: {exc}")
    if not isinstance(raw, dict):
        return Response(id="", outcome="bad_request", error="request must be an object")
    rid = raw.get("id")
    tool = raw.get("tool")
    payload = raw.get("input", {})
    if not isinstance(rid, str) or not rid:
        return Response(id="", outcome="bad_request", error="id must be a non-empty string")
    if not isinstance(tool, str) or not tool:
        return Response(id=rid, outcome="bad_request", error="tool must be a non-empty string")
    if not isinstance(payload, dict):
        return Response(id=rid, outcome="bad_request", error="input must be an object")
    return Request(id=rid, tool=tool, input=payload)


def _known_tools() -> set[str]:
    from . import tools
    from .ce_tools import CE_TOOL_NAMES
    return set(tools.REGISTRY) | set(CE_TOOL_NAMES)


def run_call(
    req: Request, workspace: Path, allowed: set[str] | None, record: Any = None,
) -> Response:
    """Run one call. With a ``record`` (a ``tool_calls.BridgeRecord``)
    the call is recorded first, and a call an earlier attempt of the run
    already made comes back as ``skipped`` without running."""
    from . import tools
    if req.tool not in _known_tools():
        return Response(id=req.id, outcome="refused", error=f"unknown tool: {req.tool}")
    if allowed is not None and req.tool not in allowed:
        return Response(
            id=req.id, outcome="refused",
            error=f"tool {req.tool!r} is not on this package allowlist",
        )
    outside = out_of_scope(req.tool, req.input, workspace)
    if outside:
        return Response(id=req.id, outcome="refused", error=outside)
    try:
        if record is None:
            out = tools.execute(req.tool, workspace, req.input)
        else:
            out, taken = record.call(
                req.tool, req.input, lambda: tools.execute(req.tool, workspace, req.input),
            )
            if taken is not None:
                from .tool_calls import skipped_content
                return Response(
                    id=req.id, outcome="skipped",
                    result={"text": skipped_content(req.tool, taken)},
                )
    except Exception as exc:  # noqa: BLE001 - a tool bug is reported to the model, not fatal to the session
        return Response(id=req.id, outcome="crashed", error=f"{type(exc).__name__}: {exc}"[:400])
    if isinstance(out, dict):
        failed = out.get("ok") is False
        return Response(id=req.id, outcome="tool_error" if failed else "ok", result=out)
    return Response(id=req.id, outcome="ok", result={"text": str(out)})


def serve(
    stdin: IO[str], out: IO[str], workspace: Path, allowed: set[str] | None,
    record: Any = None,
) -> int:
    """Answer requests until EOF. Tool prints go to stderr, never the protocol stream."""
    for line in stdin:
        if not line.strip():
            continue
        parsed = parse_request(line)
        if isinstance(parsed, Response):
            response = parsed
        else:
            with contextlib.redirect_stdout(sys.stderr):
                response = run_call(parsed, workspace, allowed, record)
        out.write(response.to_line())
        out.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="switchbay.pi_tool_server")
    p.add_argument("--workspace", type=Path, required=True)
    args = p.parse_args(argv)
    workspace = args.workspace.resolve()
    if not workspace.is_dir():
        print(f"workspace is not a directory: {workspace}", file=sys.stderr)
        return 2
    allowed = parse_allowlist(os.environ.get("SWITCHBAY_PACKAGE_TOOLS"))
    # Keep a private handle on the real stdout so a tool that writes to
    # sys.stdout (or fd 1 through print) cannot corrupt the protocol.
    protocol = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    from .tool_calls import BridgeRecord
    record = BridgeRecord.from_env(workspace, os.environ)
    return serve(sys.stdin, protocol, workspace, allowed, record)


if __name__ == "__main__":
    sys.exit(main())
