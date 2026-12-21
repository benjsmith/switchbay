"""Auto-mode allowlist is global unless a workspace keeps a local override."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from aiohttp import web

from switchbay.agents import orchestration_policy as policy
from switchbay.httpapi import settings as settings_api


def _orch_path(workspace: Path) -> Path:
    return workspace / ".workbench" / "state" / "orchestration.json"


def test_new_workspace_inherits_global_allowlist(tmp_path: Path):
    policy.set_denied_models(["openai/gpt-4o"])
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    assert policy.get_denied_models_scope(fresh) == "global"
    assert policy.get_denied_models(fresh) == ["openai/gpt-4o"]
    assert not _orch_path(fresh).is_file()


def test_global_edit_reaches_workspaces_without_override(tmp_path: Path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    policy.set_denied_models(["anthropic/opus"], workspace=a)
    assert policy.get_denied_models(b) == ["anthropic/opus"]
    policy.set_denied_models(["anthropic/opus", "openai/gpt-4o"], workspace=b)
    assert policy.get_denied_models(a) == ["anthropic/opus", "openai/gpt-4o"]


def test_local_override_wins_and_global_switch_restores_inheritance(tmp_path: Path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    policy.set_denied_models(["openai/gpt-4o"])
    assert policy.set_denied_models_scope(a, "local") == "local"
    assert policy.get_denied_models_scope(a) == "local"
    assert policy.get_denied_models(a) == ["openai/gpt-4o"]
    policy.set_denied_models(["mlx/qwen"], workspace=a)
    assert policy.get_denied_models(a) == ["mlx/qwen"]
    assert policy.get_denied_models(b) == ["openai/gpt-4o"]
    policy.set_denied_models(["anthropic/opus"])
    assert policy.get_denied_models(a) == ["mlx/qwen"]
    assert policy.get_denied_models(b) == ["anthropic/opus"]
    assert policy.set_denied_models_scope(a, "global") == "global"
    assert policy.get_denied_models_scope(a) == "global"
    assert policy.get_denied_models(a) == ["anthropic/opus"]
    assert policy.get_denied_models() == ["anthropic/opus"]
    saved = json.loads(_orch_path(a).read_text(encoding="utf-8")) if _orch_path(a).is_file() else {}
    assert "denied_models" not in saved


def test_existing_workspace_file_stays_a_local_override(tmp_path: Path):
    ws = tmp_path / "legacy"
    path = _orch_path(ws)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"denied_models": ["openai/gpt-4o"]}), encoding="utf-8")
    policy.set_denied_models(["anthropic/opus"])
    assert policy.get_denied_models_scope(ws) == "local"
    assert policy.get_denied_models(ws) == ["openai/gpt-4o"]
    other = tmp_path / "other"
    other.mkdir()
    assert policy.get_denied_models(other) == ["anthropic/opus"]


def test_workspace_file_without_denied_models_inherits(tmp_path: Path):
    ws = tmp_path / "learned"
    path = _orch_path(ws)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"note": "kept"}), encoding="utf-8")
    policy.set_denied_models(["openai/gpt-4o"])
    assert policy.get_denied_models_scope(ws) == "global"
    assert policy.get_denied_models(ws) == ["openai/gpt-4o"]


def _settings_app(workspace: Path) -> web.Application:
    app = web.Application()
    app["workspace"] = workspace
    app.router.add_get("/api/settings", settings_api.handle_settings_get)
    app.router.add_post("/api/settings", settings_api.handle_settings_post)
    app.router.add_get("/api/orchestration/models", settings_api.handle_orchestration_models_get)
    app.router.add_post("/api/orchestration/models", settings_api.handle_orchestration_models_post)
    return app


@pytest.mark.asyncio
async def test_settings_and_models_api_share_scope(tmp_path: Path, monkeypatch):
    from switchbay import media_settings

    monkeypatch.setattr(media_settings, "status_payload", lambda: {})
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    async with TestClient(TestServer(_settings_app(a))) as client:
        r = await client.post("/api/settings", json={
            "orchestration_denied_models": ["openai/gpt-4o"],
        })
        assert r.status == 200
        body = await r.json()
        assert body["orchestration_denied_models"] == ["openai/gpt-4o"]
        assert body["orchestration_denied_models_scope"] == "global"

        models = await (await client.get("/api/orchestration/models")).json()
        assert models["denied"] == ["openai/gpt-4o"]
        assert models["scope"] == "global"

        r = await client.post("/api/orchestration/models", json={"scope": "local"})
        assert r.status == 200
        local = await r.json()
        assert local["scope"] == "local"
        assert local["denied"] == ["openai/gpt-4o"]

        r = await client.post("/api/orchestration/models", json={
            "denied": ["mlx/qwen"],
        })
        assert (await r.json())["denied"] == ["mlx/qwen"]

    async with TestClient(TestServer(_settings_app(b))) as client:
        body = await (await client.get("/api/settings")).json()
        assert body["orchestration_denied_models"] == ["openai/gpt-4o"]
        assert body["orchestration_denied_models_scope"] == "global"

    async with TestClient(TestServer(_settings_app(a))) as client:
        r = await client.post("/api/settings", json={
            "orchestration_denied_models_scope": "global",
        })
        body = await r.json()
        assert body["orchestration_denied_models_scope"] == "global"
        assert body["orchestration_denied_models"] == ["openai/gpt-4o"]
        r = await client.post("/api/settings", json={
            "orchestration_denied_models_scope": "desk",
        })
        assert r.status == 400
