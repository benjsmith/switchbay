"""Generate the per-workspace `.claude/settings.json` allowlist that
constrains the spawned Claude Code CLI to safe, workspace-scoped
operations.

CE pioneered this pattern (its setup.sh writes a workspace's
.claude/settings.json with a long permissions.allow array). Switch Bay
adopts the same shape but writes its OWN file at
`<workspace>/.workbench/state/claude-code-settings.json` and points
the spawned CLI at it via `--settings <path>`. That keeps switchbay's
constraints separate from any CE-managed `.claude/settings.json` the
workspace already has — claude-code stacks settings sources, so both
take effect.

The allowlist is intentionally tight: workspace-scoped Edit/Write/
Read, a curated set of read-only Bash commands, and our daemon tools
(via MCP, when that lands). Anything outside the list auto-denies in
print mode (`-p`), which is the safety floor.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shlex
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path

from .. import ce_toolscope

log = logging.getLogger("switchbay.claude_code_settings")

# The three generated files are rewritten before EVERY spawn. On a
# cloud-synced workspace (~/Documents = iCloud) a rewrite kicks
# fileproviderd into syncing the file, and a second open-for-write
# arriving while that's in flight fails with EDEADLK ("Resource
# deadlock avoided") — seen live when two provider spawns land close
# together (e.g. a chat dispatch + the background thread auto-titler).
# So: serialise writers in-process, skip the write entirely when the
# content is unchanged (the steady state), write via tmp + os.replace
# so the destination is never opened for write, and retry once on a
# transient OSError.
_WRITE_LOCK = threading.Lock()


def _write_if_changed(p: Path, content: str) -> None:
    with _WRITE_LOCK:
        try:
            if p.read_text(encoding="utf-8") == content:
                return
        except OSError:
            pass  # missing / unreadable → write it
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        for attempt in (1, 2):
            try:
                tmp.write_text(content, encoding="utf-8")
                os.replace(tmp, p)
                return
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(0.2)


# Switch Bay-tools MCP server slug — must match the key under
# `mcpServers` in the JSON config. claude-code namespaces tool names
# as `mcp__<server>__<tool>`, so the allowlist below uses
# `mcp__switchbay__*`.
_MCP_SERVER_NAME = "switchbay"

# Bash commands the rail agent may run without a prompt. These are all
# read-only or write-to-workspace-only — no destructive operations,
# no network, no sudo. Anything missing here drops to a permission
# prompt; in `-p` mode that auto-denies.
_BASH_ALLOW = [
    # Inspection / reads — workspace-local only. `find` is intentionally
    # NOT auto-allowed: agents were running `find /Users/…` / `find ~`
    # which trips macOS "access data from other apps" TCC dialogs.
    # Prefer Grep/Glob tools, or `find .` after a card if truly needed.
    # Hard-deny of home/FS-wide scans lives in permissions.hard_deny_reason.
    "Bash(ls:*)",
    "Bash(cat:*)",
    "Bash(head:*)",
    "Bash(tail:*)",
    "Bash(wc:*)",
    "Bash(file:*)",
    "Bash(stat:*)",
    "Bash(grep:*)",
    "Bash(rg:*)",                    # ripgrep
    # awk and sed are not here. awk runs programs of its own
    # (`system()`, `| getline`) and sed has `e` and `w` commands, so a
    # prefix rule on either allows any command. Claude Code's own
    # read-only analysis still lets plain `sed -n` and awk reads through
    # where it can parse them; the rest asks.
    "Bash(tree:*)",
    "Bash(diff:*)",
    "Bash(date)",
    "Bash(pwd)",
    "Bash(echo:*)",
    "Bash(printf:*)",
    "Bash(sort:*)",
    "Bash(uniq:*)",
    "Bash(cut:*)",
    "Bash(tr:*)",
    # xargs is not here: `Bash(xargs:*)` allowed `xargs rm` or
    # `xargs sh -c …`. Claude Code approves a flag-less `xargs <cmd>`
    # when `<cmd>` itself is allowed above, which is the safe subset.
    # Git read-only verbs. These run in the spawn cwd (= the
    # workspace), so they stay workspace-scoped without an explicit
    # path. Write verbs and `git -C <dir>` are NOT here — they come
    # from ce_toolscope, pinned to the wiki repo and workspace root.
    "Bash(git status*)",
    "Bash(git log*)",
    "Bash(git diff*)",
    "Bash(git show*)",
    "Bash(git branch*)",
    "Bash(git rev-parse*)",
    "Bash(git ls-files*)",
    # jq for JSON inspection
    "Bash(jq:*)",
]
# Deliberately NOT auto-allowed (2026-07-24), because each is
# arbitrary code execution wearing a narrow-looking prefix:
#   Bash(uv run python3 *:*) / Bash(uv run python *:*)
#     — ran any python file anywhere on the machine. CE's scripts are
#       now allowed by pinned skill root via ce_toolscope instead.
#   Bash(python3 -c *:*) / Bash(python -c *:*)
#     — inline source is a shell by another name.
#   Bash(git -C *:*)
#     — drove git in any repo on the machine, not just the wiki.
# All four now fall through to the rail approval card.

# Path-independent tool slugs that always go in the allowlist.
_FS_ALLOW_BASE = [
    "Glob",
    "Grep",
    "Read(/tmp/**)",
]


def _fs_allow_for_workspace(workspace: Path) -> list[str]:
    """File-scope tools — both relative and absolute forms because
    claude-code's tool calls vary: Read often passes absolute paths
    (which is what shows up in the rail when it Reads), Edit/Write
    can be either. The allowlist matches the literal file_path string,
    so we emit both `./**` (matches relative) AND `<abs>/**` (matches
    absolute paths that resolve under the workspace)."""
    abs_root = str(workspace.resolve())
    return [
        f"Edit({abs_root}/**)",
        f"Write({abs_root}/**)",
        f"Read({abs_root}/**)",
        "Edit(./**)",
        "Write(./**)",
        "Read(./**)",
    ]

# Auxiliary tools we want available without prompting.
# WebSearch / WebFetch are deliberately NOT here: they must hit the
# PreToolUse hook and the rail approval card.
_AUX_ALLOW = [
    "TodoWrite",
    "Skill",
    "BashOutput",          # read background bash output
    "ExitPlanMode",        # only relevant if anyone re-enables plan
    # Switch Bay's own tools, exposed via the in-tree MCP server.
    # claude-code namespaces them as `mcp__<server>__<tool>`; the
    # wildcard covers recall_rail, register_rule, list_duckdb_starters,
    # etc. as the registry grows.
    f"mcp__{_MCP_SERVER_NAME}__*",
]


def build_settings(workspace: Path, daemon_port: int) -> dict:
    """Return the dict serialised into the settings file for the given
    workspace. Single source of truth — keeps the layout tight so
    future edits stay structured.

    `daemon_port` is baked into the PreToolUse hook so the script can
    POST permission requests back to /api/permission/request. The
    hook script itself lives next to the settings file; see
    `write_permission_hook` below."""
    hook_script = _permission_hook_path(workspace)
    record = {
        "matcher": "*",
        "hooks": [{
            "type": "command",
            "command": tool_hook_command(workspace, "claude-code"),
            "timeout": 20,
        }],
    }
    return {
        "permissions": {
            "allow": [
                *_fs_allow_for_workspace(workspace),
                *_FS_ALLOW_BASE,
                *_BASH_ALLOW,
                # The exact shell shapes CE + curiosity-merge need,
                # pinned to their installed skill roots. Without these
                # the curator can only propose edits — see
                # ce_toolscope's module docstring.
                *ce_toolscope.all_rules(workspace),
                *_AUX_ALLOW,
            ],
            # Belt-and-suspenders: even if a remembered user allow or an
            # older settings file auto-approved `Bash(find:*)`, deny
            # home/root finds at the CLI layer. PreToolUse hard-deny is
            # the authoritative gate; this reduces CLI-side noise.
            "deny": [
                "Bash(find /Users*)",
                "Bash(find /home*)",
                "Bash(find /Volumes*)",
                "Bash(find ~*)",
                "Bash(find $HOME*)",
                "Bash(find / *)",
                "Bash(find /*)",
                "Bash(mdfind*)",
                "Bash(locate /*)",
            ],
        },
        # PreToolUse fires for every tool call before claude-code's own
        # allowlist verdict. The hook answers with
        # `hookSpecificOutput.permissionDecision` (`allow` or `deny`),
        # or `{}` to fall through to the static allowlist. We route the
        # unknowns to switchbay's rail dialog and let the static `allow`
        # list keep handling the obviously-safe cases without prompting.
        # PostToolUse and PostToolUseFailure only log what the tool did
        # (cli_tool_hook); they decide nothing.
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": _command_line(sys.executable, hook_script, daemon_port),
                            "timeout": 100,
                        },
                    ],
                },
            ],
            "PostToolUse": [record],
            "PostToolUseFailure": [record],
        },
    }


def settings_path(workspace: Path) -> Path:
    return workspace / ".workbench" / "state" / "claude-code-settings.json"


def write(workspace: Path, daemon_port: int | None = None) -> Path:
    """Write the settings file for `workspace`. Idempotent — safe to
    call before every spawn so the allowlist always matches the
    current code. Also (re)writes the PreToolUse hook script so an
    updated daemon port + hook body land on the next spawn."""
    if daemon_port is None:
        try:
            daemon_port = int(os.environ.get("CSWY_DAEMON_PORT") or "8765")
        except ValueError:
            daemon_port = 8765
    return _write_internal(workspace, daemon_port)


def _write_internal(workspace: Path, daemon_port: int) -> Path:
    """Write the settings file for `workspace`. Idempotent — safe to
    call before every spawn so the allowlist always matches the
    current code. Also (re)writes the PreToolUse hook script so an
    updated daemon port + hook body land on the next spawn."""
    write_permission_hook(workspace)
    write_tool_hook(workspace)
    p = settings_path(workspace)
    _write_if_changed(
        p, json.dumps(build_settings(workspace, daemon_port), indent=2) + "\n",
    )
    return p


# ── PreToolUse hook script ─────────────────────────────────────────


def _permission_hook_path(workspace: Path) -> Path:
    return workspace / ".workbench" / "state" / "permission-hook.py"


_PERMISSION_HOOK_BODY = r'''#!/usr/bin/env python3
"""Switch Bay PreToolUse hook for spawned agent CLIs.

Runs once per tool invocation. Reads the CLI's event JSON from stdin,
POSTs `{provider, tool, input, run_id, cwd, origin_thread}` to
switchbay's /api/permission/request, long-polls for the verdict, and
prints the verdict back on stdout so the CLI can act on it.

`origin_thread` (env CSWY_THREAD_ID, set by the daemon's spawn) tells
the daemon which rail thread owns this CLI session; `cwd` identifies
the origin workspace. Sessions spawned outside the daemon (bench,
scripts) have neither — the rail shows their cards out-of-thread.

TWO DIALECTS (2026-07-24). The same script serves claude-code and
grok, which disagree on both halves of the contract:

                  claude-code                grok
  stdin keys      tool_name / tool_input     toolName / toolInput
                  session_id                 sessionId
  approve verdict hookSpecificOutput:        {"decision":"allow"}
                  permissionDecision "allow"
  deny verdict    permissionDecision "deny"  {"decision":"deny"}
                  plus exit code 2
  on hook error   falls through to the       FAILS OPEN — the tool
                  CLI's static allowlist     call proceeds

That last row is the dangerous one. For grok, "no output" means
"allow", so every failure path here must print an explicit deny
instead of falling silent. We detect the dialect from the payload
shape and set CSWY_HOOK_DIALECT at spawn time as a backstop.

Stay small + dependency-free — this runs in a foreign subprocess that
might not have switchbay on PYTHONPATH.
"""
import json
import os
import sys
import urllib.error
import urllib.request

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
# Must exceed permissions.REQUEST_TIMEOUT_S's practical wait: whoever
# kills us first decides, and for grok a kill means auto-approve.
TIMEOUT = float(os.environ.get("CSWY_HOOK_TIMEOUT") or "95")

try:
    raw = sys.stdin.read()
    payload = json.loads(raw or "{}")
except Exception:
    payload = {}

# camelCase keys are grok's; snake_case are claude-code's.
grok = "toolName" in payload or "hookEventName" in payload
if os.environ.get("CSWY_HOOK_DIALECT") == "grok":
    grok = True

tool = str(payload.get("tool_name") or payload.get("toolName") or "")
tool_input = payload.get("tool_input") or payload.get("toolInput") or {}
session = str(payload.get("session_id") or payload.get("sessionId") or "")
provider = os.environ.get("CSWY_HOOK_PROVIDER") or (
    "grok-build" if grok else "claude-code")


def emit(verdict, reason=""):
    """Print in the caller's dialect and exit. `verdict` is one of
    'approve' | 'deny' | 'passthrough'."""
    if not grok:
        # claude-code reads hookSpecificOutput.permissionDecision; the
        # older top-level {"decision": "approve"|"deny"} is deprecated.
        # {} = no override, fall through to its static allowlist.
        if verdict == "passthrough":
            print("{}")
            sys.exit(0)
        why = reason or ("approved by switchbay rail" if verdict == "approve"
                         else "denied by switchbay rail")
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow" if verdict == "approve" else "deny",
            "permissionDecisionReason": why,
        }}))
        if verdict != "approve":
            # Exit code 2 blocks the call on its own, for a CLI version
            # that does not read the JSON; the reason goes to the model.
            sys.stderr.write(why + "\n")
            sys.exit(2)
        sys.exit(0)
    if verdict == "approve":
        out = {"decision": "allow"}
    elif verdict == "passthrough":
        # grok has no fallthrough and fails open, so a passthrough
        # there must become an explicit deny.
        out = {"decision": "deny", "reason": reason}
    else:
        out = {"decision": "deny", "reason": reason or "denied by switchbay rail"}
    print(json.dumps(out))
    sys.exit(0)


# Empty tool name → nothing to adjudicate.
if not tool:
    emit("passthrough", "switchbay: unrecognised tool call")

req_body = json.dumps({
    "provider": provider,
    "tool": tool,
    "input": tool_input,
    "run_id": session,
    "turn_id": os.environ.get("CSWY_TURN_ID") or os.environ.get("CSWY_RUN_ID") or "",
    "cwd": str(payload.get("cwd") or payload.get("workspaceRoot") or ""),
    "origin_thread": os.environ.get("CSWY_THREAD_ID") or "",
}).encode()

PROTECTED = {
    "WebSearch", "WebFetch", "web_search", "web_fetch",
    "research_search", "research_fetch",
}

def _basename(name):
    n = str(name or "")
    return n.split("__")[-1] if "__" in n else n

def _protected(name):
    n = str(name or "")
    if n in PROTECTED:
        return True
    return _basename(n) in PROTECTED

def _mcp_registry_gated(name):
    # Native hook + MCP server would card twice. Registry tools are
    # gated at tools.execute; the hook must not also card them.
    n = str(name or "")
    if n.startswith("mcp__") or n.startswith("switchbay__"):
        return _basename(n) in PROTECTED
    return False

if _mcp_registry_gated(tool):
    emit("passthrough", "switchbay: registry tool gated at execution")

try:
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}/api/permission/request",
        data=req_body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        body = json.loads(resp.read().decode("utf-8") or "{}")
except (urllib.error.URLError, OSError, json.JSONDecodeError):
    # Daemon unreachable or timed out. Protected web egress fails
    # closed. Other tools: claude-code falls through to its static
    # allowlist; grok would fail open, so deny explicitly.
    if _protected(tool):
        emit("deny", "switchbay: web egress denied (daemon unreachable)")
    emit("passthrough", "switchbay: approval unavailable (daemon unreachable)")

decision = body.get("decision") or "deny"
if decision == "approve":
    emit("approve")
elif decision == "skip":
    # Source muted in the rail — Switch Bay stops mediating.
    # Protected egress must never fall through to the CLI allowlist.
    if _protected(tool):
        emit("deny", "switchbay: web egress denied")
    emit("passthrough", "switchbay: mediation muted")
else:
    emit("deny", str(body.get("reason") or ""))
'''


def write_permission_hook(workspace: Path) -> Path:
    p = _permission_hook_path(workspace)
    _write_if_changed(p, _PERMISSION_HOOK_BODY)
    try:
        p.chmod(0o755)
    except OSError:
        pass
    return p


# ── Tool log hook script ───────────────────────────────────────────


def _command_line(*argv: object) -> str:
    """One hook command string: the CLIs run it through a shell."""
    parts = [str(a) for a in argv]
    if os.name == "nt":
        return subprocess.list2cmdline(parts)
    return shlex.join(parts)


def _tool_hook_path(workspace: Path) -> Path:
    return workspace / ".workbench" / "state" / "cli-tool-hook.py"


def tool_hook_command(workspace: Path, provider: str) -> str:
    """The hook command that logs the CLI's own tool calls for
    ``provider`` (see ``switchbay.cli_tool_hook``)."""
    return _command_line(
        sys.executable, _tool_hook_path(workspace), _mcp_pythonpath(),
        str(workspace.resolve()), provider,
    )


_TOOL_HOOK_BODY = r'''#!/usr/bin/env python3
"""Switch Bay tool-call log hook for Claude Code and Codex.

Reads one hook event from stdin and writes a row to the workspace log
through switchbay.cli_tool_hook. Logging only: it never prints a
decision and always exits 0.

argv: <switchbay src dir> <workspace> <provider id>
"""
import sys

try:
    sys.path.insert(0, sys.argv[1])
    from switchbay import cli_tool_hook

    cli_tool_hook.main(sys.argv[3], sys.argv[2], sys.stdin.read())
except Exception:
    pass
sys.exit(0)
'''


def write_tool_hook(workspace: Path) -> Path:
    p = _tool_hook_path(workspace)
    _write_if_changed(p, _TOOL_HOOK_BODY)
    try:
        p.chmod(0o755)
    except OSError:
        pass
    return p


# ── MCP config ─────────────────────────────────────────────────────


def mcp_config_path(workspace: Path) -> Path:
    return workspace / ".workbench" / "state" / "claude-code-mcp.json"


def _mcp_pythonpath() -> str:
    """Resolve a PYTHONPATH that finds the `switchbay` package so the
    spawned MCP server can `import switchbay.tools`. We use the same
    src/ that's already on the daemon's path; falls back to whatever
    the parent process exposes if not set."""
    here = Path(__file__).resolve()
    # Walk up from llmgateway/ to src/switchbay/llmgateway/ → src/.
    src = here.parent.parent.parent
    return str(src)


MCP_SERVER_NAME = _MCP_SERVER_NAME


def isolation_server_name(allowed_tools: Sequence[str] | None) -> str:
    """Grok project toml is shared; unique names keep per-package env."""
    if not allowed_tools:
        return MCP_SERVER_NAME
    names = sorted({str(t).strip() for t in allowed_tools if str(t).strip()})
    if not names:
        return MCP_SERVER_NAME
    digest = hashlib.sha1(",".join(names).encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
    return f"{MCP_SERVER_NAME}_{digest}"


def mcp_server_spec(
    workspace: Path, *, allowed_tools: Sequence[str] | None = None,
    record_env: dict[str, str] | None = None,
) -> dict:
    """Provider-agnostic spawn descriptor for switchbay's MCP server:
    `{command, args, env}`. Talks JSON-RPC over stdio. PYTHONPATH
    points at switchbay's src so the server can import the tool
    registry without uv-syncing inside a foreign cwd. Consumed by
    claude-code (wrapped in `mcpServers` JSON) and by codex (folded
    into TOML `-c mcp_servers.<name>.…` overrides)."""
    env = {
        "CSWY_WORKSPACE": str(workspace.resolve()),
        "PYTHONPATH": _mcp_pythonpath(),
        # Surface any keychain backend the parent set so tools
        # that read secrets (none today, but future-proof) work
        # without re-prompting.
        "PATH": os.environ.get("PATH", ""),
        # ask_thread routes through the daemon's local A2A
        # endpoint — the MCP subprocess needs to know the port.
        "CSWY_DAEMON_PORT": os.environ.get("CSWY_DAEMON_PORT", "8765"),
    }
    if allowed_tools is not None:
        env["CSWY_ALLOWED_TOOLS"] = ",".join(
            str(t).strip() for t in allowed_tools if str(t).strip()
        )
    # Run, attempt and thread for the tool-call record
    # (``tool_calls.record_env``). Set in the spec itself so the bridge
    # gets them whether or not the CLI passes its own environment on.
    env.update(record_env or {})
    # The tool process does not inherit the CLI's CSWY_THREAD_ID.
    # The record names the thread CSWY_RECORD_THREAD; copy it across.
    thread = (record_env or {}).get("CSWY_RECORD_THREAD") or ""
    if thread:
        env["CSWY_THREAD_ID"] = thread
    return {
        "command": sys.executable,
        "args": ["-m", "switchbay.mcp_server"],
        "env": env,
    }


def build_mcp_config(
    workspace: Path, *, allowed_tools: Sequence[str] | None = None,
    record_env: dict[str, str] | None = None,
) -> dict:
    """claude-code's `mcpServers` JSON shape: the first-party switchbay
    server plus any user-registered MCP servers (mcpstore). The
    switchbay entry always wins on a name clash (mcpstore rejects the
    reserved `switchbay` name at add time)."""
    from .. import mcpstore

    servers: dict[str, object] = {
        _MCP_SERVER_NAME: mcp_server_spec(
            workspace, allowed_tools=allowed_tools, record_env=record_env),
    }
    try:
        for name, spec in mcpstore.as_claude_mcp_servers(workspace).items():
            if name != _MCP_SERVER_NAME:
                servers[name] = spec
    except Exception:  # noqa: BLE001 — a bad user entry never breaks a spawn
        log.exception("failed to merge user MCP servers")
    return {"mcpServers": servers}


def write_mcp_config(
    workspace: Path, *, allowed_tools: Sequence[str] | None = None,
    record_env: dict[str, str] | None = None,
) -> Path:
    """Write claude-code-mcp.json — pointed at by --mcp-config.

    Package isolation uses a digest-named file so concurrent family
    nodes do not clobber each other's CSWY_ALLOWED_TOOLS. A launch that
    belongs to a run gets its own file named for the attempt, because
    the file carries that attempt's ids; the caller removes it after.
    """
    if allowed_tools is not None:
        digest = isolation_server_name(allowed_tools)
        p = workspace / ".workbench" / "state" / f"claude-code-mcp-{digest}.json"
    else:
        p = mcp_config_path(workspace)
    attempt = (record_env or {}).get("CSWY_ATTEMPT_ID")
    if attempt:
        safe = "".join(c for c in attempt if c.isalnum() or c in "-_")[:64] or "attempt"
        p = p.with_name(f"{p.stem}-{safe}.json")
    _write_if_changed(
        p,
        json.dumps(
            build_mcp_config(workspace, allowed_tools=allowed_tools, record_env=record_env),
            indent=2,
        ) + "\n",
    )
    return p
