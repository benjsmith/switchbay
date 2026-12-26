"""Top-level `switchbay` CLI must forward `sync-server` flags.

`python -m switchbay sync-server --http --host …` used to fail in the
top-level argparse parser (`unrecognized arguments`). The nested
`sync-server` parser never saw those flags, and `--help` showed a stub
usage line instead of the server's own options.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from switchbay.__main__ import main

REPO = Path(__file__).resolve().parents[2]


def _cli_env() -> dict[str, str]:
    env = os.environ.copy()
    src = str(REPO / "src")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = src if not existing else src + os.pathsep + existing
    return env


def test_sync_server_flags_reach_nested_parser(monkeypatch, tmp_path):
    seen: dict[str, object] = {}

    def fake_run_app(app, *, host, port, ssl_context, print):  # noqa: A002
        seen["host"] = host
        seen["port"] = port
        seen["ssl_context"] = ssl_context

    monkeypatch.setattr("switchbay.syncserver.cli.web.run_app", fake_run_app)
    data = tmp_path / "sync-data"
    rc = main([
        "sync-server",
        "--http",
        "--host", "127.0.0.1",
        "--port", "8443",
        "--data", str(data),
    ])
    assert rc == 0
    assert seen == {
        "host": "127.0.0.1",
        "port": 8443,
        "ssl_context": None,
    }
    assert data.is_dir()


def test_sync_server_default_port_is_8443(monkeypatch, tmp_path):
    seen: dict[str, object] = {}

    def fake_run_app(app, *, host, port, ssl_context, print):  # noqa: A002
        seen["port"] = port

    monkeypatch.delenv("SWITCHBAY_SYNC_PORT", raising=False)
    monkeypatch.setattr("switchbay.syncserver.cli.web.run_app", fake_run_app)
    rc = main([
        "sync-server",
        "--http",
        "--host", "127.0.0.1",
        "--data", str(tmp_path / "sync-data"),
    ])
    assert rc == 0
    assert seen["port"] == 8443
    assert seen["port"] != 8788
    assert seen["port"] != 8765
    assert seen["port"] != 8769


def test_sync_server_env_port_and_explicit_port(monkeypatch, tmp_path):
    seen: dict[str, object] = {}

    def fake_run_app(app, *, host, port, ssl_context, print):  # noqa: A002
        seen["port"] = port

    monkeypatch.setenv("SWITCHBAY_SYNC_PORT", "9001")
    monkeypatch.setattr("switchbay.syncserver.cli.web.run_app", fake_run_app)
    rc = main([
        "sync-server",
        "--http",
        "--host", "127.0.0.1",
        "--data", str(tmp_path / "sync-data-env"),
    ])
    assert rc == 0
    assert seen["port"] == 9001

    rc = main([
        "sync-server",
        "--http",
        "--host", "127.0.0.1",
        "--port", "8443",
        "--data", str(tmp_path / "sync-data-flag"),
    ])
    assert rc == 0
    assert seen["port"] == 8443


def test_sync_server_help_through_top_level(capsys):
    with pytest.raises(SystemExit) as exited:
        main(["sync-server", "--help"])
    assert exited.value.code == 0
    out = capsys.readouterr().out
    assert "switchbay sync-server" in out
    for flag in ("--http", "--host", "--port", "--data"):
        assert flag in out
    # The old stub parser advertised a dummy remainder positional named `args`.
    assert "switchbay sync-server [-h] ..." not in out


def test_sync_server_unknown_flag_is_rejected_by_nested_parser(capsys):
    with pytest.raises(SystemExit) as exited:
        main(["sync-server", "--not-a-sync-flag"])
    assert exited.value.code == 2
    err = capsys.readouterr().err
    assert "unrecognized arguments: --not-a-sync-flag" in err
    assert "switchbay sync-server" in err


def test_module_entry_forwards_sync_server_help():
    proc = subprocess.run(
        [sys.executable, "-m", "switchbay", "sync-server", "--help"],
        capture_output=True,
        text=True,
        cwd=REPO,
        env=_cli_env(),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    for flag in ("--http", "--host", "--port", "--data"):
        assert flag in proc.stdout
    assert "unrecognized arguments" not in proc.stderr


def test_module_entry_forwards_sync_server_flags(tmp_path):
    # `--help` after the flags still has to reach the nested parser;
    # starting a real listener is out of scope for this unit test.
    proc = subprocess.run(
        [
            sys.executable, "-m", "switchbay", "sync-server",
            "--http", "--host", "127.0.0.1", "--port", "8443",
            "--data", str(tmp_path / "sync-data"),
            "--help",
        ],
        capture_output=True,
        text=True,
        cwd=REPO,
        env=_cli_env(),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "--http" in proc.stdout
    assert "unrecognized arguments" not in proc.stderr


def test_top_level_help_still_lists_sync_server(capsys):
    with pytest.raises(SystemExit) as exited:
        main(["--help"])
    assert exited.value.code == 0
    out = capsys.readouterr().out
    assert "sync-server" in out
    assert "serve" in out
    assert "service" in out


def test_serve_and_service_flags_still_parse(monkeypatch):
    seen: dict[str, object] = {}

    def fake_run(*, workspace, host, port, preview_port=None):
        seen["serve"] = (str(workspace), host, port, preview_port)
        return 0

    monkeypatch.setattr("switchbay.daemon.run", fake_run)
    monkeypatch.setattr("switchbay.admin_policy.profile", lambda: "open")
    assert main(["serve", "--host", "127.0.0.1", "--port", "8765"]) == 0
    assert seen["serve"][1:] == ("127.0.0.1", 8765, None)

    def fake_service(action, *, enterprise_user=False, skip_browser=False):
        seen["service"] = (action, enterprise_user, skip_browser)
        return 0

    monkeypatch.setattr("switchbay.service.run", fake_service)
    assert main(["service", "status", "--no-browser"]) == 0
    assert seen["service"] == ("status", False, True)
