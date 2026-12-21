"""Append-only preview audit log: six events, no environment secrets."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from switchbay import preview_approval, preview_audit, preview_manifest
from switchbay.preview_runtime import PreviewRuntime


def _secret_in(value: object, secret: str) -> bool:
    if isinstance(value, str):
        return secret in value
    if isinstance(value, dict):
        return any(
            _secret_in(key, secret) or _secret_in(item, secret)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_secret_in(item, secret) for item in value)
    return False


@pytest.mark.asyncio
async def test_audit_log_records_all_six_lifecycle_events(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "index.html").write_text("<html><body>ok</body></html>\n", encoding="utf-8")
    secret = "super-secret-value"
    preview_manifest.declare_preview_server(
        ws,
        {
            "id": "web",
            "title": "Web",
            "static_dir": ".",
            "cwd": ".",
            "env": {"API_TOKEN": secret},
            "default": True,
        },
        declared_by={"kind": "agent", "thread_id": "thread-1"},
    )
    entry = preview_manifest.load_preview_manifest(ws).servers[0]
    approved = preview_approval.record_approval(ws, entry, "allow_always", actor="local")
    assert approved.status == "approved"

    runtime = PreviewRuntime(preview_port=0)
    try:
        await runtime.start_server(ws, entry)
        await runtime.restart_server(ws, entry)
        await runtime.stop_server(ws, entry)
    finally:
        await runtime.stop_server(ws, entry)

    preview_manifest.declare_preview_server(
        ws,
        {
            "id": "blocked",
            "title": "Blocked",
            "static_dir": ".",
            "cwd": ".",
            "env": {"API_TOKEN": secret},
        },
    )
    blocked = next(
        row for row in preview_manifest.load_preview_manifest(ws).servers
        if row["id"] == "blocked"
    )
    denied = preview_approval.record_approval(ws, blocked, "deny", actor="local")
    assert denied.status == "denied"

    rows = preview_audit.read_events()
    events = [row["event"] for row in rows]
    for name in ("declared", "approved", "denied", "started", "restarted", "stopped"):
        assert name in events

    raw = preview_audit.audit_path().read_text(encoding="utf-8")
    assert secret not in raw
    assert "API_TOKEN" in raw
    for row in rows:
        assert row["timestamp"].endswith("Z")
        assert row["workspace"] == str(ws.resolve())
        assert row["actor"] == "local"
        assert "env" not in row
        assert secret not in json.dumps(row)
        assert "API_TOKEN" in row["env_keys"]
        assert row["resolved"] is True
        assert isinstance(row["fingerprint"], str) and len(row["fingerprint"]) == 64
    declared = next(row for row in rows if row["event"] == "declared" and row["server_id"] == "web")
    assert declared["thread_id"] == "thread-1"
    approved_row = next(row for row in rows if row["event"] == "approved")
    assert approved_row["policy_decision"] == "user_allow_always"
    denied_row = next(row for row in rows if row["event"] == "denied")
    assert denied_row["policy_decision"] == "user_deny"
    assert denied_row["server_id"] == "blocked"


def test_audit_log_is_append_only_and_forwards_to_a_sink(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "package.json").write_text(
        json.dumps({"name": "app", "scripts": {"dev": "vite"}}),
        encoding="utf-8",
    )
    entry = {
        "id": "web",
        "command": ["npm", "run", "dev"],
        "cwd": ".",
        "env": {"API_TOKEN": "super-secret-value"},
    }
    seen: list[dict] = []
    preview_audit.clear_sinks()
    preview_audit.add_sink(seen.append)
    try:
        first = preview_audit.record_server_event(
            ws, entry, "declared", actor="local", thread_id="thread-9",
        )
        path = preview_audit.audit_path()
        first_text = path.read_text(encoding="utf-8")
        second = preview_audit.record_server_event(
            ws, entry, "started", actor="local", policy_decision="org_allow",
        )
        text = path.read_text(encoding="utf-8")
    finally:
        preview_audit.clear_sinks()

    assert text.startswith(first_text)
    assert text.count("\n") == 2
    assert first["event"] == "declared"
    assert second["event"] == "started"
    assert [row["event"] for row in seen] == ["declared", "started"]
    assert not _secret_in(seen, "super-secret-value")
    assert "super-secret-value" not in text
    assert seen[0]["env_keys"] == ["API_TOKEN"]
    assert seen[0]["thread_id"] == "thread-9"
    assert seen[1]["policy_decision"] == "org_allow"
    assert path == preview_audit.audit_path()
    assert path.parent.name == "preview"
    assert path.name == "audit.jsonl"


def _block_audit_file() -> Path:
    path = preview_audit.audit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.mkdir()
    return path


def test_enterprise_audit_failure_does_not_record_approval(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    from switchbay import admin_policy
    admin_policy.reset_cache()
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "package.json").write_text(
        json.dumps({"name": "app", "scripts": {"dev": "vite"}}),
        encoding="utf-8",
    )
    entry = {"id": "web", "command": ["npm", "run", "dev"], "cwd": "."}
    blocked = _block_audit_file()
    try:
        with pytest.raises(preview_audit.PreviewAuditError):
            preview_approval.record_approval(ws, entry, "allow_always")
    finally:
        blocked.rmdir()
    assert not preview_approval.approvals_path(ws).exists()


def test_open_audit_failure_still_records_approval(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    from switchbay import admin_policy
    admin_policy.reset_cache()
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "package.json").write_text(
        json.dumps({"name": "app", "scripts": {"dev": "vite"}}),
        encoding="utf-8",
    )
    entry = {"id": "web", "command": ["npm", "run", "dev"], "cwd": "."}
    blocked = _block_audit_file()
    try:
        decision = preview_approval.record_approval(ws, entry, "allow_always", actor="user")
    finally:
        blocked.rmdir()
    assert decision.status == "approved"
    store = json.loads(preview_approval.approvals_path(ws).read_text(encoding="utf-8"))
    assert store["servers"]["web"]["actor"] == "user"


_HTTP_SERVER = """\
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return

ThreadingHTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
"""


@pytest.mark.asyncio
async def test_supervisor_stop_writes_stopped_audit(tmp_path: Path) -> None:
    import sys
    from switchbay.preview_supervisor import PreviewSupervisor
    from switchbay.preview_types import PreviewServerSpec

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "server.py").write_text(_HTTP_SERVER, encoding="utf-8")
    spec = PreviewServerSpec.from_mapping({
        "id": "web",
        "command": [sys.executable, "server.py"],
        "cwd": ".",
        "ready_path": "/",
        "start_timeout_seconds": 8,
    })
    supervisor = PreviewSupervisor()
    try:
        started = await supervisor.start(ws, spec)
        assert started.state.value == "running"
        await supervisor.stop(ws, "web")
    finally:
        await supervisor.stop_all()
    stopped = [row for row in preview_audit.read_events() if row["event"] == "stopped"]
    assert len(stopped) == 1
    assert stopped[0]["server_id"] == "web"
    assert stopped[0]["actor"] == "local"
    assert stopped[0]["resolved"] is True
