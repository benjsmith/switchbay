"""The long-lived Playwright process for one workspace.

Node is its own session, so stopping it also stops Chromium.
"""

from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .act_record import _user_hosts

OP_TIMEOUT_S = 25
_hosts: dict[str, "Host"] = {}
_hosts_lock = threading.Lock()

class ScriptTransport:
    """The long-lived Node process. One call does not spawn another."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.proc: subprocess.Popen[str] | None = None
        self._lines: queue.Queue[str] = queue.Queue()
        self._id = 0
        self._lock = threading.Lock()

    def _start(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            return
        from . import playwright_cli
        script = Path(__file__).resolve().parent / "helpers" / "act_browser.js"
        module = playwright_cli.install_prefix() / "node_modules" / "playwright"
        profile = self.workspace / ".workbench" / "act" / "profile"
        downloads = self.workspace / ".workbench" / "act" / "downloads"
        profile.mkdir(parents=True, exist_ok=True)
        downloads.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        for key in list(env):
            upper = key.upper()
            if upper.endswith(("_API_KEY", "_TOKEN", "_SECRET", "_PASSWORD")):
                env.pop(key, None)
        env["ACT_PLAYWRIGHT_MODULE"] = str(module)
        env["ACT_PROFILE_DIR"] = str(profile)
        env["ACT_DOWNLOADS_DIR"] = str(downloads)
        try:
            self.proc = subprocess.Popen(
                ["node", str(script)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                text=True,
                bufsize=1,
                start_new_session=(os.name != "nt"),
            )
        except OSError as exc:
            raise RuntimeError(
                "The Act browser needs Node.js and the pinned Playwright "
                "1.65.1 install."
            ) from exc
        threading.Thread(target=self._read, name="act-browser", daemon=True).start()

    def _read(self) -> None:
        proc = self.proc
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            self._lines.put(line)

    def call(self, op: str, payload: dict[str, Any], timeout: float = OP_TIMEOUT_S) -> dict[str, Any]:
        with self._lock:
            self._start()
            proc = self.proc
            if proc is None or proc.stdin is None or proc.poll() is not None:
                raise RuntimeError("Act browser is not running")
            self._id += 1
            msg_id = self._id
            body = {"id": msg_id, "op": op, **payload}
            proc.stdin.write(json.dumps(body) + "\n")
            proc.stdin.flush()
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.close()
                    raise RuntimeError("Act browser timed out")
                try:
                    line = self._lines.get(timeout=remaining)
                except queue.Empty:
                    self.close()
                    raise RuntimeError("Act browser timed out") from None
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if data.get("id") == msg_id:
                    return data if isinstance(data, dict) else {"ok": False, "error": "bad reply"}

    def close(self) -> None:
        proc = self.proc
        self.proc = None
        if proc is None:
            return
        if proc.poll() is None:
            _stop_process(proc)
        else:
            _stop_process(proc)


def _stop_process(proc: subprocess.Popen[str]) -> None:
    """Stop Node and the Chromium it started. They share a process group."""
    if proc.poll() is not None:
        return
    if proc.stdin is not None:
        try:
            proc.stdin.write(json.dumps({"id": 0, "op": "stop"}) + "\n")
            proc.stdin.flush()
        except OSError:
            pass
    try:
        proc.wait(timeout=2)
        return
    except subprocess.TimeoutExpired:
        pass
    _signal_group(proc, signal.SIGTERM)
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        _signal_group(proc, signal.SIGKILL)


def _signal_group(proc: subprocess.Popen[str], sig: int) -> None:
    if os.name != "nt" and proc.pid and hasattr(os, "killpg"):
        try:
            os.killpg(proc.pid, sig)
            return
        except OSError:
            pass
    try:
        proc.send_signal(sig)
    except OSError:
        pass


def open_transport(workspace: Path) -> ScriptTransport:
    return ScriptTransport(workspace)


class Host:
    def __init__(self, workspace: Path, transport: Any) -> None:
        self.workspace = workspace
        self.transport = transport
        self.grants: dict[str, set[str]] = {}
        self.model_refs: dict[str, tuple[str, str, int, str]] = {}
        self.bound = False
        self.step_n = 0
        self.lock = threading.Lock()
        self.stopped = False

    def call(self, op: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            if self.stopped:
                return {"ok": False, "error": "Act browser is stopped"}
            return self.transport.call(op, payload)

    def allow(self, run_id: str, host: str) -> None:
        if host:
            self.grants.setdefault(run_id, set()).add(host.lower())

    def allowed_hosts(self, run_id: str) -> set[str]:
        return set(self.grants.get(run_id, ())) | _user_hosts(self.workspace)

    def close(self) -> None:
        self.stopped = True
        self.grants.clear()
        self.model_refs.clear()
        self.bound = False
        closer = getattr(self.transport, "close", None)
        if closer is not None:
            closer()

    def remember(self, tree: list[dict[str, Any]]) -> None:
        """The refs just shown to the model. Later snapshots must not reuse them."""
        self.model_refs = {
            str(node.get("ref")): _identity(node)
            for node in tree
            if node.get("ref")
        }
        self.bound = True


def _identity(node: dict[str, Any]) -> tuple[str, str, int, str]:
    return (
        str(node.get("role") or ""),
        str(node.get("name") or ""),
        int(node.get("sibling") or 0),
        str(node.get("form") or ""),
    )


def _resolve_ref(host: Host, tree: list[dict[str, Any]], ref: str) -> tuple[dict[str, Any], str]:
    """The element the model named, on the current tree.

    Refs are renumbered on every snapshot. The binding is role, name,
    sibling and form from when the model was shown the ref. Zero matches
    or more than one means the control changed, and the step must not run.
    """
    if not ref:
        return {}, ""
    if not host.bound:
        host.remember(tree)
    ident = host.model_refs.get(ref)
    if ident is None:
        return {}, "ref is not in the latest snapshot"
    matches = [node for node in tree if _identity(node) == ident]
    if len(matches) != 1:
        return {}, "the target changed"
    return dict(matches[0]), ""


def _host(workspace: Path) -> Host:
    key = str(workspace.resolve())
    with _hosts_lock:
        host = _hosts.get(key)
        if host is None or host.stopped:
            host = Host(workspace, open_transport(workspace))
            _hosts[key] = host
        return host


def stop_workspace(workspace: Path) -> None:
    key = str(workspace.resolve())
    with _hosts_lock:
        host = _hosts.pop(key, None)
    if host is not None:
        host.close()


def stop_all() -> None:
    with _hosts_lock:
        hosts = list(_hosts.values())
        _hosts.clear()
    for host in hosts:
        host.close()


# ── User policy files ───────────────────────────────────────────────


