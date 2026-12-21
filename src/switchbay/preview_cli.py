"""``switchbay preview`` CLI and session environment for Live Preview.

Built-in terminals and rail CLI sessions export:

    SWITCHBAY_WORKSPACE=<resolved workspace>
    SWITCHBAY_PREVIEW_URL=http://<label>.localhost:<preview_port>/

Start / stop / restart / open talk to the local daemon so approval,
supervision, and audit stay on the daemon path.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from .preview_labels import (
    DEFAULT_DAEMON_PORT,
    DEFAULT_PREVIEW_PORT,
    DEFAULT_SERVER_ID,
    PreviewProxyError,
    companion_preview_url,
    default_preview_url,
    resolve_workspace,
)

PREVIEW_ACTIONS = ("url", "start", "stop", "restart", "open")
_DAEMON_TIMEOUT_S = 15.0


def preview_listen_port() -> int:
    """Preview listener port: ``SWITCHBAY_PREVIEW_PORT`` or 8769."""
    raw = (os.environ.get("SWITCHBAY_PREVIEW_PORT") or "").strip()
    if not raw:
        return DEFAULT_PREVIEW_PORT
    try:
        port = int(raw)
    except ValueError as exc:
        raise PreviewProxyError(f"invalid SWITCHBAY_PREVIEW_PORT: {raw!r}") from exc
    if port < 1 or port > 65535:
        raise PreviewProxyError(f"invalid SWITCHBAY_PREVIEW_PORT: {raw!r}")
    return port


def preview_session_env(workspace: Path) -> dict[str, str]:
    """Non-secret env vars for terminals and rail CLI sessions."""
    resolved = resolve_workspace(workspace)
    return {
        "SWITCHBAY_WORKSPACE": str(resolved),
        "SWITCHBAY_PREVIEW_URL": default_preview_url(
            resolved, port=preview_listen_port()
        ),
    }


def with_preview_session_env(
    env: dict[str, str],
    workspace: Path,
) -> dict[str, str]:
    """Return *env* plus the preview session variables."""
    out = dict(env)
    out.update(preview_session_env(workspace))
    return out


def daemon_base_url() -> str:
    """Local daemon origin. ``SWITCHBAY_DAEMON_URL`` wins when set."""
    override = (os.environ.get("SWITCHBAY_DAEMON_URL") or "").strip()
    if override:
        return override.rstrip("/")
    raw_port = (os.environ.get("SWITCHBAY_DAEMON_PORT") or "").strip()
    port = DEFAULT_DAEMON_PORT
    if raw_port:
        try:
            port = int(raw_port)
        except ValueError:
            port = DEFAULT_DAEMON_PORT
    return f"http://127.0.0.1:{port}"


def resolve_cli_workspace(explicit: Path | None) -> Path:
    """``--workspace``, else ``SWITCHBAY_WORKSPACE``, else cwd."""
    if explicit is not None:
        return resolve_workspace(explicit)
    env = (os.environ.get("SWITCHBAY_WORKSPACE") or "").strip()
    if env:
        return resolve_workspace(Path(env))
    return resolve_workspace(Path.cwd())


def preview_url_for(workspace: Path, server_id: str | None) -> str:
    """Public preview URL for the default server or a companion id."""
    port = preview_listen_port()
    if server_id and server_id != DEFAULT_SERVER_ID:
        return companion_preview_url(workspace, server_id, port=port)
    return default_preview_url(workspace, port=port)


def build_preview_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="switchbay preview")
    sub = parser.add_subparsers(dest="action", required=True)
    for action in PREVIEW_ACTIONS:
        item = sub.add_parser(action, help=_action_help(action))
        item.add_argument("--server", default=None, help="Preview server id.")
        item.add_argument(
            "--workspace",
            type=Path,
            default=None,
            help="Workspace folder (default: SWITCHBAY_WORKSPACE or cwd).",
        )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_preview_parser()
    args = parser.parse_args(argv)
    try:
        workspace = resolve_cli_workspace(args.workspace)
        server_id = args.server
        if args.action == "url":
            print(preview_url_for(workspace, server_id))
            return 0
        return _daemon_action(args.action, workspace, server_id)
    except PreviewProxyError as exc:
        print(str(exc), file=sys.stderr)
        return 2


def _action_help(action: str) -> str:
    return {
        "url": "Print the Live Preview URL.",
        "start": "Ask the daemon to start a preview server.",
        "stop": "Ask the daemon to stop a preview server.",
        "restart": "Ask the daemon to restart a preview server.",
        "open": "Ask the daemon to show the Live Preview tab.",
    }[action]


def _daemon_action(action: str, workspace: Path, server_id: str | None) -> int:
    payload: dict[str, Any] = {"workspace": str(workspace)}
    if server_id:
        payload["server"] = server_id
    url = urljoin(daemon_base_url() + "/", f"api/preview/{action}")
    status, body = _post_json(url, payload)
    if status < 0:
        print(body, file=sys.stderr)
        return 1
    if status == 403:
        print(_approval_message(body), file=sys.stderr)
        return 3
    if status >= 400:
        detail = _error_detail(body) or f"daemon returned HTTP {status}"
        print(detail, file=sys.stderr)
        return 1
    text = body.strip()
    if text:
        print(text)
    return 0


def _post_json(url: str, payload: dict[str, Any]) -> tuple[int, str]:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=_DAEMON_TIMEOUT_S) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        return int(exc.code), raw
    except urllib.error.URLError as exc:
        return -1, f"could not reach Switch Bay daemon at {url}: {exc.reason}"


def _approval_message(body: str) -> str:
    detail = _error_detail(body)
    parsed = _parse_json_object(body)
    status = ""
    if parsed is not None:
        status = str(parsed.get("status") or parsed.get("error") or "")
    if status == "denied" or "denied" in (detail or "").lower():
        return (
            "Preview command was denied. Approve the exact command in "
            "Switch Bay before starting this server."
        )
    if detail:
        return (
            "Preview command needs approval in Switch Bay: "
            f"{detail} Approve the exact command, then retry."
        )
    return (
        "Preview command needs approval in Switch Bay. Open the workspace, "
        "approve the exact command, then retry."
    )


def _error_detail(body: str) -> str:
    parsed = _parse_json_object(body)
    if parsed is None:
        return body.strip()
    for key in ("message", "error", "detail", "reason"):
        value = parsed.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return body.strip()


def _parse_json_object(body: str) -> dict[str, Any] | None:
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None
