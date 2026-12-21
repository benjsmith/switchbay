"""Auto-mode allowlist is global unless a workspace keeps a local override."""

from __future__ import annotations

import json
import threading
import time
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
    assert not _orch_path(a).is_file()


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


def test_empty_local_override_does_not_inherit_global(tmp_path: Path):
    ws = tmp_path / "empty-local"
    path = _orch_path(ws)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"denied_models": []}), encoding="utf-8")
    policy.set_denied_models(["openai/gpt-4o"])
    assert policy.get_denied_models_scope(ws) == "local"
    assert policy.get_denied_models(ws) == []


def test_switching_to_global_keeps_unrelated_workspace_keys(tmp_path: Path):
    ws = tmp_path / "kept"
    path = _orch_path(ws)
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"denied_models": ["mlx/qwen"], "note": "kept"}),
        encoding="utf-8",
    )
    policy.set_denied_models(["openai/gpt-4o"])
    assert policy.set_denied_models_scope(ws, "global") == "global"
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved == {"note": "kept"}
    assert policy.get_denied_models(ws) == ["openai/gpt-4o"]


def test_unknown_scope_raises_and_keeps_local_override(tmp_path: Path):
    ws = tmp_path / "strict"
    ws.mkdir()
    policy.set_denied_models(["openai/gpt-4o"])
    policy.set_denied_models_scope(ws, "local")
    policy.set_denied_models(["mlx/qwen"], workspace=ws)
    with pytest.raises(ValueError, match="scope must be global or local"):
        policy.set_denied_models_scope(ws, "desk")
    assert policy.get_denied_models_scope(ws) == "local"
    assert policy.get_denied_models(ws) == ["mlx/qwen"]


def test_set_model_allowed_and_deny_provider_follow_scope(tmp_path: Path, monkeypatch):
    catalog = [
        {"key": "github_copilot/gpt-5.4", "provider": "github_copilot", "allowed": True},
        {"key": "github_copilot/gpt-4o", "provider": "github_copilot", "allowed": True},
        {"key": "mlx/qwen", "provider": "mlx", "allowed": True},
    ]

    def _catalog(*, workspace=None, **_k):
        blocked = set(policy.get_denied_models(workspace))
        return [{**row, "allowed": row["key"] not in blocked} for row in catalog]

    monkeypatch.setattr(policy, "list_orchestrator_catalog", _catalog)
    shared = tmp_path / "shared"
    local = tmp_path / "local"
    shared.mkdir()
    local.mkdir()
    policy.set_denied_models([])
    policy.set_model_allowed("github_copilot/gpt-4o", False, workspace=shared)
    assert policy.get_denied_models_scope(shared) == "global"
    assert "github_copilot/gpt-4o" in policy.get_denied_models()
    assert not _orch_path(shared).is_file()

    policy.set_denied_models_scope(local, "local")
    policy.set_model_allowed("mlx/qwen", False, workspace=local)
    policy.set_model_allowed("mlx/qwen", True, workspace=local)
    policy.deny_provider("github_copilot", workspace=local)
    assert policy.get_denied_models_scope(local) == "local"
    assert "github_copilot/gpt-5.4" in policy.get_denied_models(local)
    assert "github_copilot/gpt-4o" in policy.get_denied_models(local)
    assert "mlx/qwen" not in policy.get_denied_models(local)
    assert "github_copilot/gpt-5.4" not in policy.get_denied_models()
    assert "github_copilot/gpt-5.4" not in policy.get_denied_models(shared)
    policy.deny_provider("mlx", workspace=shared)
    assert "mlx/qwen" in policy.get_denied_models()
    assert policy.get_denied_models_scope(shared) == "global"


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
        r = await client.post("/api/orchestration/models", json={"scope": "desk"})
        assert r.status == 400


def _install_slow_catalog(monkeypatch, keys: list[str]) -> None:
    catalog = (
        [{"key": key, "provider": "prov", "allowed": True} for key in keys]
        + [{"key": "keep/last", "provider": "keep", "allowed": True}]
    )
    real_get = policy.get_denied_models

    def _slow_get(workspace=None):
        denied = real_get(workspace)
        time.sleep(0.02)
        return denied

    def _catalog(*, workspace=None, **_k):
        blocked = set(real_get(workspace))
        return [{**row, "allowed": row["key"] not in blocked} for row in catalog]

    monkeypatch.setattr(policy, "get_denied_models", _slow_get)
    monkeypatch.setattr(policy, "list_orchestrator_catalog", _catalog)


def _deny_keys_concurrently(keys: list[str], workspace: Path | None) -> None:
    barrier = threading.Barrier(len(keys))
    errors: list[BaseException] = []

    def _deny(key: str) -> None:
        try:
            barrier.wait(timeout=5)
            policy.set_model_allowed(key, False, workspace=workspace)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_deny, args=(key,)) for key in keys]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()
    assert errors == []


def test_concurrent_denies_keep_every_key_global(monkeypatch):
    keys = [f"prov/m{i}" for i in range(8)]
    policy.set_denied_models([])
    _install_slow_catalog(monkeypatch, keys)
    _deny_keys_concurrently(keys, None)
    denied = set(policy.get_denied_models())
    assert set(keys) <= denied
    assert "keep/last" not in denied


def test_concurrent_denies_keep_every_key_local(tmp_path: Path, monkeypatch):
    keys = [f"prov/m{i}" for i in range(8)]
    ws = tmp_path / "local"
    ws.mkdir()
    policy.set_denied_models([])
    policy.set_denied_models_scope(ws, "local")
    _install_slow_catalog(monkeypatch, keys)
    _deny_keys_concurrently(keys, ws)
    denied = set(policy.get_denied_models(ws))
    assert set(keys) <= denied
    assert "keep/last" not in denied
    assert policy.get_denied_models_scope(ws) == "local"
    assert policy.get_denied_models() == []
