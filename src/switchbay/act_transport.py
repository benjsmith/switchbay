"""The long-lived Playwright process for one workspace.

Playwright starts Chromium in its own session, so stopping Node's
process group does not reach it. The driver records the browser pid
and signals that process, and any children still listed under Node.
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

from . import act_tiers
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
        _stop_process(proc, self.workspace)
        _stop_recorded_browser(self.workspace)


# Windows has no SIGKILL. SIGTERM there ends the process.
_FORCE = getattr(signal, "SIGKILL", signal.SIGTERM)


def _process_rows() -> list[tuple[int, int, str]]:
    """pid, parent pid, and command line for every visible process."""
    if Path("/proc").is_dir():
        return _rows_proc()
    if os.name == "nt":
        return _rows_windows()
    return _rows_ps()


def _rows_proc() -> list[tuple[int, int, str]]:
    rows: list[tuple[int, int, str]] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text(encoding="utf-8", errors="replace")
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        cut = stat.rfind(")")
        if cut < 0:
            continue
        fields = stat[cut + 2:].split()
        if len(fields) < 2:
            continue
        try:
            ppid = int(fields[1])
        except ValueError:
            continue
        cmd = raw.replace(b"\x00", b" ").decode("utf-8", "replace")
        rows.append((int(entry.name), ppid, cmd))
    return rows


def _rows_ps() -> list[tuple[int, int, str]]:
    try:
        out = subprocess.run(
            ["ps", "-ax", "-o", "pid=,ppid=,command="],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows: list[tuple[int, int, str]] = []
    for line in out.stdout.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 2:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        rows.append((pid, ppid, parts[2] if len(parts) > 2 else ""))
    return rows


def _windows_text(raw: bytes) -> str:
    """PowerShell 5 writes UTF-16 when its stdout is a pipe."""
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace")
    if b"\x00" in raw[:80]:
        return raw.decode("utf-16-le", "replace")
    return raw.decode("utf-8", "replace")


def _rows_windows() -> list[tuple[int, int, str]]:
    # A single-quoted PowerShell string does not turn `t into a tab,
    # so the fields are separated by a character the command line will
    # not contain.
    script = (
        "Get-CimInstance Win32_Process | ForEach-Object { "
        "$s = [char]31; "
        "Write-Output ($_.ProcessId.ToString() + $s + "
        "$_.ParentProcessId.ToString() + $s + [string]$_.CommandLine) }"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True, timeout=20, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows: list[tuple[int, int, str]] = []
    for line in _windows_text(out.stdout).splitlines():
        parts = line.split("\x1f", 2)
        if len(parts) < 2:
            continue
        try:
            pid = int(parts[0].lstrip("\ufeff").strip())
            ppid = int(parts[1].strip())
        except ValueError:
            continue
        rows.append((pid, ppid, parts[2] if len(parts) > 2 else ""))
    return rows


def _descendants(pid: int) -> list[int]:
    """Child processes, including Chromium when it has its own group.

    Playwright starts the browser in a new session, so killing Node's
    group does not reach it. The parent link still does, while Node
    is alive. Linux reads /proc; macOS reads ps; Windows reads the
    process table.
    """
    if not pid:
        return []
    children: dict[int, list[int]] = {}
    for child, parent, _cmd in _process_rows():
        children.setdefault(parent, []).append(child)
    out: list[int] = []
    stack = list(children.get(pid, []))
    while stack:
        cur = stack.pop()
        out.append(cur)
        stack.extend(children.get(cur, []))
    return out


def _signal_pid(pid: int, sig: int) -> None:
    if not pid:
        return
    try:
        os.kill(pid, sig)
    except OSError:
        pass


def _profile_pids(workspace: Path) -> list[int]:
    """Chromium processes launched against this workspace's profile.

    Playwright does not put them in Node's process group, and
    ``browser.process()`` is not available on a persistent context in
    Playwright 1.65.1. The profile path is on Chromium's command line.
    A recorded pid is signalled only when that process still looks
    like a browser, so a stale file cannot kill an unrelated pid.
    """
    profile = str(workspace / ".workbench" / "act" / "profile")
    rows = _process_rows()
    found = [pid for pid, _parent, cmd in rows if profile in cmd]
    recorded = _browser_pid(workspace)
    command = next((cmd for pid, _parent, cmd in rows if pid == recorded), "")
    if recorded and recorded not in found and _browser_command(command):
        found.append(recorded)
    return found


def _browser_command(command: str) -> bool:
    text = command.lower()
    return any(mark in text for mark in ("chrom", "msedge", "playwright"))


def _browser_pid(workspace: Path) -> int:
    path = workspace / ".workbench" / "act" / "profile" / "browser.pid"
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def _stop_recorded_browser(workspace: Path) -> None:
    """Stop Chromium for this profile, whatever process group it is in."""
    pids = _profile_pids(workspace)
    if not pids:
        return
    extra: list[int] = []
    for pid in pids:
        extra.extend(_descendants(pid))
    for item in [*pids, *extra]:
        _signal_pid(item, signal.SIGTERM)
    for item in [*pids, *extra]:
        _signal_pid(item, _FORCE)
    try:
        (workspace / ".workbench" / "act" / "profile" / "browser.pid").unlink()
    except OSError:
        pass


def _stop_process(proc: subprocess.Popen[str], workspace: Path | None = None) -> None:
    """Stop Node and the Chromium processes it started."""
    kids = _descendants(proc.pid or 0)
    if workspace is not None:
        for recorded in _profile_pids(workspace):
            if recorded not in kids and recorded != proc.pid:
                kids.append(recorded)
                kids.extend(pid for pid in _descendants(recorded) if pid not in kids)
    if proc.poll() is None and proc.stdin is not None:
        try:
            proc.stdin.write(json.dumps({"id": 0, "op": "stop"}) + "\n")
            proc.stdin.flush()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            _signal_group(proc, signal.SIGTERM)
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                _signal_group(proc, _FORCE)
    for pid in kids:
        _signal_pid(pid, signal.SIGTERM)
    for pid in kids:
        _signal_pid(pid, _FORCE)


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


def clear_daemon_tabs(host: Any) -> str | None:
    """Close background tabs on this daemon. Leave if the active tab is there."""
    try:
        data = host.call("tabs", {"action": "list"})
    except RuntimeError:
        data = {}
    tabs = data.get("tabs") if isinstance(data, dict) else None
    if not isinstance(tabs, list):
        tabs = []
    active = False
    for index in range(len(tabs) - 1, -1, -1):
        tab = tabs[index] if isinstance(tabs[index], dict) else {}
        if not act_tiers._own_daemon(str(tab.get("url") or "")):
            continue
        if tab.get("active"):
            active = True
            continue
        try:
            host.call("tabs", {"action": "close", "index": index})
        except RuntimeError:
            break
    if not active:
        try:
            shown = host.call("url", {})
        except RuntimeError:
            shown = {}
        url = str(shown.get("url") or "") if isinstance(shown, dict) else ""
        active = act_tiers._own_daemon(url)
    if not active:
        return None
    try:
        host.call("leave", {})
    except RuntimeError:
        pass
    return act_tiers.OWN_UI


def open_transport(workspace: Path) -> ScriptTransport:
    return ScriptTransport(workspace)


class Host:
    def __init__(self, workspace: Path, transport: Any) -> None:
        self.workspace = workspace
        self.transport = transport
        self.grants: dict[str, set[str]] = {}
        self.model_refs: dict[str, dict[str, tuple[str, str, int, str]]] = {}
        self.bound: set[str] = set()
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
        self.bound.clear()
        closer = getattr(self.transport, "close", None)
        if closer is not None:
            closer()

    def remember(self, tree: list[dict[str, Any]], seat: str) -> None:
        """Refs just shown to this seat. Another seat keeps its own."""
        self.model_refs[seat] = {
            str(node.get("ref")): _identity(node)
            for node in tree
            if node.get("ref")
        }
        self.bound.add(seat)


def _identity(node: dict[str, Any]) -> tuple[str, str, int, str]:
    return (
        str(node.get("role") or ""),
        str(node.get("name") or ""),
        int(node.get("sibling") or 0),
        str(node.get("form") or ""),
    )


def _resolve_ref(
    host: Host, tree: list[dict[str, Any]], ref: str, seat: str,
) -> tuple[dict[str, Any], str]:
    """The element this seat named, on the current tree.

    Refs are renumbered on every snapshot. The binding is role, name,
    sibling and form from when this seat was shown the ref. Another
    seat's observe does not replace it. Zero matches or more than one
    means the control changed, and the step must not run.
    """
    if not ref:
        return {}, ""
    if seat not in host.bound:
        host.remember(tree, seat)
    ident = host.model_refs.get(seat, {}).get(ref)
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


