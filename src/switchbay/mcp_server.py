"""Minimal MCP (Model Context Protocol) server exposing switchbay's
tool registry to subprocess agents like claude-code.

Spawned by claude_code via `--mcp-config` (see claude_code.py). The
workspace path travels in via env var `CSWY_WORKSPACE` so this
process can execute tools against the right directory without a
network round-trip back to the daemon.

Protocol: JSON-RPC 2.0 over stdio, line-delimited (one message per
line). Implements just enough of the MCP spec to expose tools/list
and tools/call — initialize and the `notifications/initialized`
hello are also wired so claude-code completes its handshake.

We don't depend on the `mcp` package: the protocol is small enough
that a few hundred lines of dataclass-free Python keeps the runtime
surface tight (no extra wheel to ship). If we ever need richer
features (resources, prompts, sampling), switching to the official
SDK is mechanical.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

# We import lazily so this module loads cleanly even if the user runs
# `python -m switchbay.mcp_server` without uv-syncing — the import
# error then surfaces on the first tool call rather than at startup.
log = logging.getLogger("switchbay.mcp_server")


PROTOCOL_VERSION = "2025-06-18"
SERVER_NAME = "switchbay"
SERVER_VERSION = "0.3.2"

# Bump when Copilot-facing tool schemas change. The VS Code extension
# writes this into `.vscode/mcp.json` and the MCP definition `version`
# so Copilot drops a cached tools/list (it keys cache on version).
MCP_SCHEMA_REV = "0.3.3"

_SCALAR_TYPES = frozenset({"string", "number", "integer", "boolean", "null"})


def _send(msg: dict[str, Any]) -> None:
    """Write one JSON-RPC line. flush() so claude-code reads
    immediately — buffered stdout would deadlock the handshake."""
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def _err(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": code, "message": message},
    }


def _ok(msg_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _type_includes_array(type_field: Any) -> bool:
    if type_field == "array":
        return True
    return isinstance(type_field, list) and "array" in type_field


def _is_scalar_schema(node: Any) -> bool:
    if not isinstance(node, dict):
        return False
    t = node.get("type")
    if t in _SCALAR_TYPES:
        return True
    if isinstance(t, list) and t and all(x in _SCALAR_TYPES for x in t):
        return True
    return False


def _ensure_array_items(node: Any) -> Any:
    """Make ``inputSchema`` acceptable to VS Code Copilot Chat.

    Copilot rejects the *entire* MCP server if any tool has
    ``type: array`` without ``items`` (error: "array type must have
    items"). It has also been observed to drop ``items`` from *nested*
    arrays when converting MCP schemas, which then fails the same check
    and poisons every Copilot turn (including ``/curate``).

    So we recursively attach ``items``, and collapse arrays of
    objects/arrays to a JSON string. One level of scalar arrays is all
    Copilot reliably keeps.
    """
    if isinstance(node, list):
        return [_ensure_array_items(x) for x in node]
    if not isinstance(node, dict):
        return node

    out = {k: _ensure_array_items(v) for k, v in node.items()}
    if not _type_includes_array(out.get("type")):
        if "prefixItems" in out and "items" not in out:
            out["type"] = "array"
            out["items"] = {"type": "string"}
        return out

    items = out.get("items")
    if items is None or isinstance(items, list):
        # Tuple / prefixItems schemas still need a single ``items`` node.
        out["items"] = {"type": "string"}
        return out
    if not _is_scalar_schema(items):
        desc = str(out.get("description") or "").strip()
        extra = "JSON array."
        return {
            "type": "string",
            "description": f"{desc} {extra}".strip() if desc else extra,
        }
    return out


def copilot_schema_violations(node: Any, path: str = "$") -> list[str]:
    """Return paths of array schemas Copilot Chat would reject."""
    found: list[str] = []
    if isinstance(node, dict):
        if _type_includes_array(node.get("type")):
            if "items" not in node:
                found.append(f"{path}: array missing items")
            elif not _is_scalar_schema(node.get("items")):
                found.append(f"{path}: nested non-scalar array")
        for key, val in node.items():
            found.extend(copilot_schema_violations(val, f"{path}.{key}"))
    elif isinstance(node, list):
        for i, val in enumerate(node):
            found.extend(copilot_schema_violations(val, f"{path}[{i}]"))
    return found


def _list_tools(allowed: list[str], workspace: Path | None = None) -> dict[str, Any]:
    from . import playwright_cli, tools  # lazy import; see module docstring
    if workspace is not None:
        from . import act_browser
        allowed = act_browser.visible_tools(workspace, list(allowed))
    browser_on = playwright_cli.browser_use_enabled()
    out: list[dict[str, Any]] = []
    for name in allowed:
        if name == playwright_cli.TOOL_NAME and not browser_on:
            continue
        t = tools.REGISTRY.get(name)
        if t is None:
            continue
        out.append({
            "name": t.name,
            "description": t.description,
            "inputSchema": _ensure_array_items(t.input_schema),
        })
    return {"tools": out}


def _activity_detail(name: str, args: dict[str, Any]) -> str:
    for key in ("query", "title", "page", "path", "detail"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return f"{name}: {val.strip()[:180]}"
    return name


def write_mcp_activity(workspace: Path, name: str, args: dict[str, Any] | None) -> None:
    """Heartbeat for the VS Code Agent Dashboard (Copilot Chat has no tool bus)."""
    try:
        from . import atomicio
        rec = {
            "at": time.time(),
            "tool": name,
            "detail": _activity_detail(name, args or {}),
        }
        path = workspace / ".workbench" / "state" / "mcp-activity.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        atomicio.write_json_atomic(path, rec)
    except Exception:  # noqa: BLE001
        log.debug("mcp activity write skipped", exc_info=True)


def _request_web_approval(
    workspace: Path, name: str, args: dict[str, Any],
) -> str:
    """Long-poll the daemon permission card. Fail closed on errors."""
    import urllib.error
    import urllib.request
    port = os.environ.get("CSWY_DAEMON_PORT") or "8765"
    body = json.dumps({
        "provider": "mcp",
        "tool": name,
        "input": args,
        "cwd": str(workspace),
        "origin_thread": os.environ.get("CSWY_THREAD_ID") or "",
        "turn_id": (
            os.environ.get("CSWY_TURN_ID") or os.environ.get("CSWY_RUN_ID") or ""
        ),
    }).encode()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/permission/request",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=95) as resp:
            payload = json.loads(resp.read().decode("utf-8") or "{}")
    except (urllib.error.URLError, OSError, json.JSONDecodeError, TimeoutError):
        return "deny"
    return str(payload.get("decision") or "deny")


_RECORD: Any = None
_RECORD_LOADED = False


def _bridge_record(workspace: Path) -> Any:
    """The run's tool-call record, when the spawn passed the run in
    CSWY_RUN_ID / CSWY_ATTEMPT_ID / CSWY_RECORD_THREAD. None otherwise (an
    MCP client outside Switchbay): tools then run unrecorded."""
    global _RECORD, _RECORD_LOADED
    if not _RECORD_LOADED:
        from .tool_calls import BridgeRecord
        _RECORD = BridgeRecord.from_env(workspace, os.environ)
        _RECORD_LOADED = True
    return _RECORD


def _call_tool(workspace: Path, name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Execute a registry tool and shape the result into MCP's
    content-block contract. Errors come back with isError=True so the
    calling agent sees them as tool failures, not protocol errors.

    Inside a Switchbay run the call is recorded first, and a call an
    earlier attempt of the run already made is not run again."""
    from . import tools  # lazy import
    from .tool_calls import skipped_content

    write_mcp_activity(workspace, name, args or {})
    record = _bridge_record(workspace)
    try:
        if record is None:
            result = tools.execute(name, workspace, args or {})
        else:
            result, taken = record.call(
                name, args or {}, lambda: tools.execute(name, workspace, args or {}),
            )
            if taken is not None:
                return {
                    "content": [{"type": "text", "text": skipped_content(name, taken)}],
                    "isError": False,
                }
    except KeyError:
        return {
            "content": [{"type": "text", "text": f"unknown tool: {name}"}],
            "isError": True,
        }
    except Exception as e:  # noqa: BLE001
        log.exception("tool %s crashed", name)
        return {
            "content": [{"type": "text", "text": f"error: {e}"}],
            "isError": True,
        }
    text = result if isinstance(result, str) else json.dumps(result, indent=2)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": False,
    }


def _initialize_response(msg_id: Any) -> dict[str, Any]:
    return _ok(msg_id, {
        "protocolVersion": PROTOCOL_VERSION,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
    })


def main() -> int:
    """Stdio loop. Reads JSON-RPC lines from stdin, dispatches by
    method, writes responses to stdout. Exits cleanly on EOF (claude-
    code closes stdin when the agent's session ends)."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        # stderr only — stdout is the JSON-RPC channel.
        stream=sys.stderr,
    )

    workspace_env = os.environ.get("CSWY_WORKSPACE", "")
    if not workspace_env:
        log.error("CSWY_WORKSPACE env var not set; refusing to start")
        return 2
    workspace = Path(workspace_env)
    if not workspace.is_absolute() or not workspace.is_dir():
        log.error("invalid workspace: %s", workspace_env)
        return 2

    # Allowed tools come from the rail-default agent's allowlist by
    # default; can be overridden via CSWY_ALLOWED_TOOLS (comma-
    # separated) for narrower presets later. CSWY_PROFILE=vscode|plugin
    # uses the daemon-free plugin allowlist so MCP never HTTP-hangs on
    # :8765 when spawned from the VS Code extension.
    raw_allow = os.environ.get("CSWY_ALLOWED_TOOLS")
    if raw_allow:
        allowed = [t.strip() for t in raw_allow.split(",") if t.strip()]
    else:
        from . import plugin_tools
        if plugin_tools.is_plugin_profile():
            allowed = list(plugin_tools.ALLOWED_TOOLS)
        else:
            from .agents import rail_default
            allowed = list(rail_default.ALLOWED_TOOLS)
    log.info("mcp server up: workspace=%s allowed=%s", workspace, allowed)

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            log.warning("malformed JSON: %s", line[:200])
            continue
        method = msg.get("method")
        msg_id = msg.get("id")
        if method == "initialize":
            _send(_initialize_response(msg_id))
        elif method == "notifications/initialized":
            # No id, no response needed — client handshake completion.
            pass
        elif method == "tools/list":
            _send(_ok(msg_id, _list_tools(allowed, workspace)))
        elif method == "tools/call":
            params = msg.get("params") or {}
            tname = str(params.get("name") or "")
            targs = params.get("arguments") or {}
            if not isinstance(targs, dict):
                targs = {}
            from . import act_browser
            visible = act_browser.visible_tools(workspace, list(allowed))
            if tname not in visible:
                _send(_ok(msg_id, {
                    "content": [{
                        "type": "text",
                        "text": f"tool {tname!r} not in allowed set",
                    }],
                    "isError": True,
                }))
                continue
            from . import playwright_cli
            if tname in act_browser.TOOL_NAMES and not act_browser.browser_enabled(workspace):
                _send(_ok(msg_id, {
                    "content": [{
                        "type": "text",
                        "text": "Browser use is off for this workspace.",
                    }],
                    "isError": True,
                }))
                continue
            if (
                tname == playwright_cli.TOOL_NAME
                and not playwright_cli.browser_use_enabled()
            ):
                _send(_ok(msg_id, {
                    "content": [{
                        "type": "text",
                        "text": playwright_cli.block_reason() or "browser use is off",
                    }],
                    "isError": True,
                }))
                continue
            _send(_ok(msg_id, _call_tool(workspace, tname, targs)))
        elif msg_id is not None:
            _send(_err(msg_id, -32601, f"method not found: {method}"))
        # else: notification we don't care about; silent.
    log.info("mcp server: stdin closed; exiting")
    return 0


if __name__ == "__main__":
    sys.exit(main())
