"""``switchbay preview`` CLI, mock daemon, and session env export."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from switchbay.__main__ import main
from switchbay import daemon
from switchbay.httpapi import terminal as terminal_http
from switchbay.kernel.harness import NodeRequest
from switchbay.kernel import harness_pi
from switchbay.preview_cli import preview_url_for
from switchbay.preview_proxy import companion_preview_url, default_preview_url
from switchbay.preview_session_env import preview_session_env, with_preview_session_env
from switchbay.terminals import session_env

from .test_subscription_launchers import KIND, LAUNCHERS, _drain, _req, cli  # noqa: F401


def _workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "cli-ws"
    ws.mkdir()
    return ws


class _MockDaemon:
    def __init__(self, handler):
        self.handler = handler
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.port = 0

    def start(self) -> None:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    body = json.loads(raw.decode("utf-8"))
                except json.JSONDecodeError:
                    body = {}
                status, payload = outer.handler(self.path, body)
                data = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, _format: str, *_args) -> None:
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self.httpd.server_address[1])
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
        if self.thread is not None:
            self.thread.join(timeout=2)


def test_preview_url_default_and_companion(tmp_path: Path, capsys, monkeypatch):
    ws = _workspace(tmp_path)
    monkeypatch.delenv("SWITCHBAY_PREVIEW_PORT", raising=False)
    rc = main(["preview", "url", "--workspace", str(ws)])
    assert rc == 0
    assert capsys.readouterr().out.strip() == default_preview_url(ws)
    rc = main(["preview", "url", "--workspace", str(ws), "--server", "telemetry"])
    assert rc == 0
    assert capsys.readouterr().out.strip() == companion_preview_url(ws, "telemetry")


def test_preview_url_respects_preview_port_and_env_workspace(
    tmp_path: Path, capsys, monkeypatch
):
    ws = _workspace(tmp_path)
    monkeypatch.setenv("SWITCHBAY_PREVIEW_PORT", "9001")
    monkeypatch.setenv("SWITCHBAY_WORKSPACE", str(ws))
    rc = main(["preview", "url"])
    assert rc == 0
    assert capsys.readouterr().out.strip() == default_preview_url(ws, port=9001)
    assert preview_url_for(ws, None) == default_preview_url(ws, port=9001)


def test_preview_cli_reports_invalid_preview_port(tmp_path: Path, capsys, monkeypatch):
    ws = _workspace(tmp_path)
    monkeypatch.setenv("SWITCHBAY_PREVIEW_PORT", "not-a-port")
    rc = main(["preview", "url", "--workspace", str(ws)])
    assert rc != 0
    err = capsys.readouterr().err
    assert "SWITCHBAY_PREVIEW_PORT" in err


def test_preview_start_stop_restart_open_against_mock_daemon(
    tmp_path: Path, monkeypatch, capsys
):
    ws = _workspace(tmp_path)
    seen: list[tuple[str, dict]] = []

    def handler(path: str, body: dict):
        action = path.rsplit("/", 1)[-1]
        seen.append((action, body))
        return 200, {"ok": True, "action": action}

    server = _MockDaemon(handler)
    server.start()
    try:
        monkeypatch.setenv("SWITCHBAY_DAEMON_URL", f"http://127.0.0.1:{server.port}")
        for action in ("start", "stop", "restart", "open"):
            rc = main([
                "preview",
                action,
                "--workspace",
                str(ws),
                "--server",
                "telemetry",
            ])
            assert rc == 0
        assert [item[0] for item in seen] == ["start", "stop", "restart", "open"]
        for _action, body in seen:
            assert Path(body["workspace"]) == ws.resolve()
            assert body["server_id"] == "telemetry"
            assert "server" not in body
        out = capsys.readouterr().out
        assert '"ok": true' in out or '"ok":true' in out.replace(" ", "")
    finally:
        server.close()


def test_preview_start_reports_approval_needed(
    tmp_path: Path, monkeypatch, capsys
):
    ws = _workspace(tmp_path)

    def handler(_path: str, _body: dict):
        return 403, {"status": "needs_approval", "message": "npm run dev"}

    server = _MockDaemon(handler)
    server.start()
    try:
        monkeypatch.setenv("SWITCHBAY_DAEMON_URL", f"http://127.0.0.1:{server.port}")
        rc = main(["preview", "start", "--workspace", str(ws)])
        assert rc != 0
        err = capsys.readouterr().err.lower()
        assert "approval" in err
        assert "npm run dev" in err
    finally:
        server.close()


def test_preview_start_reports_denied(tmp_path: Path, monkeypatch, capsys):
    ws = _workspace(tmp_path)

    def handler(_path: str, _body: dict):
        return 403, {"status": "denied"}

    server = _MockDaemon(handler)
    server.start()
    try:
        monkeypatch.setenv("SWITCHBAY_DAEMON_URL", f"http://127.0.0.1:{server.port}")
        rc = main(["preview", "start", "--workspace", str(ws)])
        assert rc != 0
        err = capsys.readouterr().err.lower()
        assert "denied" in err
    finally:
        server.close()


def test_terminal_session_env_exports_preview_vars(tmp_path: Path, monkeypatch):
    ws = _workspace(tmp_path)
    monkeypatch.delenv("SWITCHBAY_PREVIEW_PORT", raising=False)
    env = session_env(cwd=ws, workspace=ws)
    expected = preview_session_env(ws)
    assert env["SWITCHBAY_WORKSPACE"] == expected["SWITCHBAY_WORKSPACE"]
    assert env["SWITCHBAY_PREVIEW_URL"] == expected["SWITCHBAY_PREVIEW_URL"]
    assert env["SWITCHBAY_WORKSPACE"] == str(ws.resolve())
    assert env["SWITCHBAY_PREVIEW_URL"].startswith("http://")
    assert env["SWITCHBAY_PREVIEW_URL"].endswith(".localhost:8769/")
    assert "PYTHONPATH" not in env


def test_session_env_falls_back_when_preview_port_is_invalid(
    tmp_path: Path, monkeypatch
):
    ws = _workspace(tmp_path)
    monkeypatch.setenv("SWITCHBAY_PREVIEW_PORT", "bogus")
    env = session_env(cwd=ws, workspace=ws)
    rail = with_preview_session_env({"PATH": "/usr/bin"}, ws)
    assert env["SWITCHBAY_PREVIEW_URL"] == default_preview_url(ws, port=8769)
    assert rail["SWITCHBAY_PREVIEW_URL"] == default_preview_url(ws, port=8769)
    assert env["SWITCHBAY_WORKSPACE"] == str(ws.resolve())


def test_rail_cli_env_helper_exports_preview_vars(tmp_path: Path):
    ws = _workspace(tmp_path)
    env = with_preview_session_env({"PATH": "/usr/bin"}, ws)
    assert env["SWITCHBAY_WORKSPACE"] == str(ws.resolve())
    assert env["SWITCHBAY_PREVIEW_URL"] == default_preview_url(ws)
    assert env["PATH"] == "/usr/bin"


def test_pi_spawn_env_exports_preview_vars(tmp_path: Path, monkeypatch):
    ws = _workspace(tmp_path)
    monkeypatch.delenv("SWITCHBAY_PREVIEW_PORT", raising=False)
    req = NodeRequest(
        package_id="curator",
        system="",
        user="task",
        tools=[],
        provider_id="xai",
        model=None,
        workspace=ws,
    )
    env = harness_pi.spawn_env(req)
    assert env["SWITCHBAY_WORKSPACE"] == str(ws.resolve())
    assert env["SWITCHBAY_PREVIEW_URL"] == default_preview_url(ws)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", LAUNCHERS)
async def test_rail_cli_spawn_exports_preview_vars(cli, monkeypatch, provider):
    ws, _calls = cli
    monkeypatch.setenv("FAKE_KIND", KIND[provider])
    monkeypatch.delenv("SWITCHBAY_PREVIEW_PORT", raising=False)
    captured: dict[str, str] = {}
    current = asyncio.create_subprocess_exec

    async def capture_exec(*args, **kwargs):
        env = kwargs.get("env") or {}
        captured["SWITCHBAY_WORKSPACE"] = env.get("SWITCHBAY_WORKSPACE", "")
        captured["SWITCHBAY_PREVIEW_URL"] = env.get("SWITCHBAY_PREVIEW_URL", "")
        return await current(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture_exec)
    await _drain(provider, _req(ws))
    assert captured["SWITCHBAY_WORKSPACE"] == str(ws.resolve())
    assert captured["SWITCHBAY_PREVIEW_URL"] == default_preview_url(ws)


@pytest.mark.asyncio
async def test_http_terminal_spawn_passes_workspace_into_session_env(
    tmp_path: Path, monkeypatch
):
    ws = _workspace(tmp_path)
    captured: dict[str, object] = {}

    class _Session:
        id = "term1"
        argv = ["bash"]
        name = "bash"

    def fake_spawn(**kwargs):
        captured.update(kwargs)
        env = session_env(
            cwd=kwargs["cwd"],
            extra_env=kwargs.get("extra_env"),
            workspace=kwargs.get("workspace"),
        )
        captured["env"] = env
        return _Session()

    async def _noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(terminal_http.terminals, "spawn", fake_spawn)
    monkeypatch.setattr(terminal_http.terminals, "pty_available", lambda: True)
    monkeypatch.setattr(terminal_http.terminals, "start_reader", lambda _session: None)
    monkeypatch.setattr(terminal_http, "_attach_term_callbacks", _noop)
    # Patch daemon names. _daemon_ns resolves them at call time; setting
    # attributes on that proxy would pin the looked-up functions.
    monkeypatch.setattr(daemon, "_broadcast", _noop)
    monkeypatch.setattr(daemon, "_append_event", lambda *_a, **_k: None)
    monkeypatch.setattr(daemon, "_remember_run_workspace", lambda *_a, **_k: None)
    monkeypatch.setattr(daemon, "_remember_run_thread", lambda *_a, **_k: None)
    monkeypatch.setattr(
        terminal_http.admin_policy, "feature_enabled", lambda _name: True
    )

    app = {"workspace": ws}
    await terminal_http._spawn_pty_for_thread(app, "thread-1")
    assert captured["workspace"] == ws
    env = captured["env"]
    assert isinstance(env, dict)
    assert env["SWITCHBAY_WORKSPACE"] == str(ws.resolve())
    assert env["SWITCHBAY_PREVIEW_URL"] == default_preview_url(ws)
