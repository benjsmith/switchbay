"""Scrubbed preview environment and spec validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from switchbay.preview_env import allocate_loopback_port, build_scrubbed_env, parse_env_file
from switchbay.preview_types import PreviewServerSpec, PreviewSupervisorError


def test_parse_env_file(tmp_path: Path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "# comment\nexport FOO=bar\nQUOTED=\"hello world\"\nEMPTY=\n",
        encoding="utf-8",
    )
    parsed = parse_env_file(env_path)
    assert parsed["FOO"] == "bar"
    assert parsed["QUOTED"] == "hello world"


def test_supervisor_port_and_base_path_win_over_env_files(tmp_path: Path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / ".env").write_text(
        "PORT=1\nSWITCHBAY_PREVIEW_BASE_PATH=/hijack/\nFROM_FILE=ok\n",
        encoding="utf-8",
    )
    env = build_scrubbed_env(
        port=43210,
        base_path="/_sb/game/",
        workspace=workspace,
        env_files=[".env"],
        extra_env={"PORT": "9", "SWITCHBAY_PREVIEW_BASE_PATH": "/nope/", "FROM_SPEC": "yes"},
        source={"PATH": "/bin", "HOME": "/tmp", "XAI_API_KEY": "secret"},
    )
    assert env["PORT"] == "43210"
    assert env["SWITCHBAY_PREVIEW_BASE_PATH"] == "/_sb/game/"
    assert env["FROM_FILE"] == "ok"
    assert env["FROM_SPEC"] == "yes"
    assert "XAI_API_KEY" not in env


def test_allocate_loopback_port_is_bindable():
    port = allocate_loopback_port()
    sock = __import__("socket").socket()
    try:
        sock.bind(("127.0.0.1", port))
    finally:
        sock.close()


def test_spec_rejects_string_command_and_bad_ready_path():
    with pytest.raises(PreviewSupervisorError, match="list of strings"):
        PreviewServerSpec.from_mapping({"id": "web", "command": "python -m http.server"})
    with pytest.raises(PreviewSupervisorError, match="ready_path"):
        PreviewServerSpec.from_mapping({
            "id": "web",
            "argv": ["python", "-c", "pass"],
            "ready_path": "/health check",
        })
    with pytest.raises(PreviewSupervisorError, match="start_timeout_seconds"):
        PreviewServerSpec.from_mapping({
            "id": "web",
            "argv": ["python", "-c", "pass"],
            "start_timeout_seconds": 0,
        })
