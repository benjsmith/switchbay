"""Enterprise admin policy: provider allow-list + feature flags."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from aiohttp.test_utils import make_mocked_request

from switchbay import admin_policy, daemon, llmgateway, tools, watchfolders, workspaces


@pytest.fixture
def enterprise_env(monkeypatch):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    monkeypatch.delenv("SWITCHBAY_ADMIN_POLICY", raising=False)
    admin_policy.reset_cache()
    yield
    admin_policy.reset_cache()


def test_enterprise_default_allows_copilot_and_local(enterprise_env):
    import sys
    assert admin_policy.provider_allowed("github_copilot")
    assert admin_policy.provider_allowed("llamacpp")
    assert admin_policy.provider_allowed("mlx") is (sys.platform == "darwin")
    assert admin_policy.provider_allowed("ollama")
    assert not admin_policy.provider_allowed("anthropic")
    assert not admin_policy.provider_allowed("claude-code")
    assert not admin_policy.feature_enabled("in_app_update")
    assert not admin_policy.feature_enabled("ce_auto_setup")
    assert admin_policy.feature_enabled("ce_bundled_setup")
    assert not admin_policy.feature_enabled("uv_python_install")
    assert admin_policy.feature_enabled("install_skills_npx")
    assert admin_policy.feature_enabled("interactive_terminal")
    assert admin_policy.feature_enabled("agent_run_command")
    assert not admin_policy.feature_enabled("scan_other_app_caches")
    assert not admin_policy.feature_enabled("hf_model_download")
    assert admin_policy.feature_enabled("user_mcp_servers")
    assert not admin_policy.feature_enabled("pi_harness")
    assert not admin_policy.feature_enabled("browser_use")
    assert not admin_policy.feature_enabled("computer_use")
    assert not admin_policy.feature_enabled("local_voice_download")


def test_open_profile_allows_hosted_apis(monkeypatch):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    admin_policy.reset_cache()
    assert admin_policy.DEFAULT_PROFILE == "open"
    assert admin_policy.provider_allowed("anthropic")
    assert admin_policy.feature_enabled("in_app_update")
    assert admin_policy.feature_enabled("ce_auto_setup")
    assert admin_policy.feature_enabled("hf_model_download")
    assert admin_policy.feature_enabled("pi_harness")
    assert admin_policy.feature_enabled("browser_use")
    assert admin_policy.feature_enabled("computer_use")
    assert admin_policy.feature_enabled("local_voice_download")
    assert llmgateway.default_provider_id() == "anthropic"


def test_default_profile_is_open_without_env(monkeypatch):
    monkeypatch.delenv("SWITCHBAY_PROFILE", raising=False)
    monkeypatch.delenv("SWITCHBAY_ADMIN_POLICY", raising=False)
    admin_policy.reset_cache()
    assert admin_policy.DEFAULT_PROFILE == "open"
    assert admin_policy.profile() == "open"
    assert admin_policy.feature_enabled("hf_model_download")
    assert admin_policy.feature_enabled("local_voice_download")
    assert llmgateway.default_provider_id() == "anthropic"


def test_windows_programdata_candidate_path(monkeypatch):
    monkeypatch.setattr(admin_policy.sys, "platform", "win32")
    monkeypatch.setenv("PROGRAMDATA", r"C:\ProgramData")
    monkeypatch.delenv("SWITCHBAY_ADMIN_POLICY", raising=False)
    joined = [str(p) for p in admin_policy.candidate_paths()]
    assert any("ProgramData" in p and "SwitchBay" in p and p.endswith("admin.json") for p in joined)


def test_baked_overlay_cannot_reenable_update(tmp_path: Path, monkeypatch):
    baked = tmp_path / "install" / "admin.baked.json"
    baked.parent.mkdir()
    baked.write_text(json.dumps({
        "profile": "enterprise",
        "allow_profile_override": False,
        "features": {
            "in_app_update": False,
            "hf_model_download": False,
            "computer_use": False,
        },
    }), encoding="utf-8")
    overlay = tmp_path / "overlay.json"
    overlay.write_text(json.dumps({
        "features": {
            "in_app_update": True,
            "hf_model_download": True,
            "computer_use": True,
        },
    }), encoding="utf-8")
    monkeypatch.setenv("SWITCHBAY_INSTALL_ROOT", str(baked.parent))
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(overlay))
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    admin_policy.reset_cache()
    assert admin_policy.profile() == "enterprise"
    assert not admin_policy.feature_enabled("in_app_update")
    assert not admin_policy.feature_enabled("hf_model_download")
    assert not admin_policy.feature_enabled("computer_use")


def test_skills_allowlist(tmp_path: Path, monkeypatch, enterprise_env):
    p = tmp_path / "admin.json"
    p.write_text(json.dumps({
        "profile": "enterprise",
        "skills": {"allowlist": ["benjsmith/*", "https://git.example.com/*"]},
    }), encoding="utf-8")
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(p))
    admin_policy.reset_cache()
    assert admin_policy.skills_ref_allowed("benjsmith/curiosity-engine")
    assert not admin_policy.skills_ref_allowed("evil/malware")


def test_mlx_denied_on_non_darwin(monkeypatch, enterprise_env):
    monkeypatch.setattr(admin_policy.sys, "platform", "win32")
    assert not admin_policy.provider_allowed("mlx")
    assert admin_policy.provider_allowed("github_copilot")
    assert admin_policy.provider_allowed("ollama")


def test_admin_can_enable_hf_downloads(tmp_path: Path, monkeypatch, enterprise_env):
    p = tmp_path / "admin.json"
    p.write_text(json.dumps({
        "profile": "enterprise",
        "features": {"hf_model_download": True},
    }), encoding="utf-8")
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(p))
    admin_policy.reset_cache()
    assert admin_policy.feature_enabled("hf_model_download")
    assert not admin_policy.feature_enabled("in_app_update")


def test_file_can_reenable_a_provider(tmp_path: Path, monkeypatch, enterprise_env):
    p = tmp_path / "admin.json"
    p.write_text(json.dumps({
        "profile": "enterprise",
        "providers": {"anthropic": True},
        "features": {"in_app_update": True},
    }), encoding="utf-8")
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(p))
    admin_policy.reset_cache()
    assert admin_policy.provider_allowed("anthropic")
    assert admin_policy.provider_allowed("github_copilot")
    assert not admin_policy.provider_allowed("openai")
    assert admin_policy.feature_enabled("in_app_update")
    assert not admin_policy.feature_enabled("ce_auto_setup")


def test_list_providers_hides_disabled(monkeypatch, enterprise_env):
    ids = {p["id"] for p in llmgateway.list_providers()}
    assert "github_copilot" in ids
    assert "llamacpp" in ids
    assert "anthropic" not in ids
    assert "claude-code" not in ids


def test_default_provider_id_is_copilot_on_enterprise(enterprise_env):
    assert llmgateway.default_provider_id() == "github_copilot"


@pytest.mark.asyncio
async def test_update_endpoint_403_when_locked(enterprise_env):
    req = make_mocked_request("POST", "/api/update", app={})
    resp = await daemon.handle_update(req)
    assert resp.status == 403
    import json as _json
    body = _json.loads(resp.body)
    assert "in_app_update" in body["error"]


def test_update_repo_and_include_skills(tmp_path: Path, monkeypatch, enterprise_env):
    assert admin_policy.update_repo() == "benjsmith/switchbay"
    assert admin_policy.update_include_skills() is False
    p = tmp_path / "admin.json"
    p.write_text(json.dumps({
        "profile": "enterprise",
        "updates": {"repo": "acme/switchbay", "include_skills": True},
    }), encoding="utf-8")
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(p))
    admin_policy.reset_cache()
    assert admin_policy.update_repo() == "acme/switchbay"
    assert admin_policy.update_include_skills() is True
    p.write_text(json.dumps({
        "profile": "enterprise",
        "updates": {"repo": "not a repo", "include_skills": False},
    }), encoding="utf-8")
    admin_policy.reset_cache()
    assert admin_policy.update_repo() == "benjsmith/switchbay"


def test_stamp_enterprise_user_policy(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("SWITCHBAY_ADMIN_POLICY", raising=False)
    monkeypatch.delenv("SWITCHBAY_PROFILE", raising=False)
    dest = admin_policy.stamp_enterprise_user_policy(tmp_path)
    assert dest == tmp_path / "admin.json"
    data = json.loads(dest.read_text(encoding="utf-8"))
    assert data["profile"] == "enterprise"
    assert data["allow_profile_override"] is True
    assert data["features"]["in_app_update"] is False
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(dest))
    admin_policy.reset_cache()
    assert admin_policy.profile() == "enterprise"
    assert not admin_policy.feature_enabled("in_app_update")
    admin_policy.reset_cache()


def test_egress_allows_github_when_in_app_update(tmp_path: Path, monkeypatch, enterprise_env):
    p = tmp_path / "admin.json"
    p.write_text(json.dumps({
        "profile": "enterprise",
        "features": {"in_app_update": True},
    }), encoding="utf-8")
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(p))
    admin_policy.reset_cache()
    assert admin_policy.egress_allowed("https://api.github.com/repos/acme/sb/releases/latest")
    assert admin_policy.egress_allowed("https://github.com/acme/sb")
    assert admin_policy.egress_allowed("https://codeload.github.com/acme/sb/tar.gz/v1")
    assert not admin_policy.egress_allowed("https://evil.example/")


def _write_policy_pair(tmp_path: Path, monkeypatch, *, baked: dict | None, overlay: dict | None):
    inst = tmp_path / "install"
    inst.mkdir(exist_ok=True)
    if baked is not None:
        (inst / "admin.baked.json").write_text(json.dumps(baked), encoding="utf-8")
        monkeypatch.setenv("SWITCHBAY_INSTALL_ROOT", str(inst))
    else:
        monkeypatch.delenv("SWITCHBAY_INSTALL_ROOT", raising=False)
    if overlay is not None:
        p = tmp_path / "admin.json"
        p.write_text(json.dumps(overlay), encoding="utf-8")
        monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(p))
    else:
        monkeypatch.delenv("SWITCHBAY_ADMIN_POLICY", raising=False)
    admin_policy.reset_cache()


def test_max_live_workers_malformed_does_not_crash_load(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    for bad in ("nope", "5.5", "8.0", "", " ", "²", "9" * 5000, True, False, [4], {"n": 4}, 4.9, None):
        _write_policy_pair(
            tmp_path, monkeypatch,
            baked=None,
            overlay={"orchestration": {"max_live_workers": bad, "keep": True}},
        )
        data = admin_policy.load()
        orch = data.get("orchestration") or {}
        assert "max_live_workers" not in orch
        assert admin_policy.max_live_workers_ceiling() is None
        assert orch.get("keep") is True


def test_max_live_workers_zero_negative_ignored(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    for bad in (0, -1, "-3", "+0"):
        _write_policy_pair(
            tmp_path, monkeypatch,
            baked=None,
            overlay={"orchestration": {"max_live_workers": bad}},
        )
        assert admin_policy.max_live_workers_ceiling() is None
        assert "max_live_workers" not in (admin_policy.load().get("orchestration") or {})


def test_max_live_workers_numeric_string_and_tightening(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    _write_policy_pair(
        tmp_path, monkeypatch,
        baked={"profile": "enterprise", "orchestration": {"max_live_workers": 8}},
        overlay={"orchestration": {"max_live_workers": "5"}},
    )
    assert admin_policy.max_live_workers_ceiling() == 5
    _write_policy_pair(
        tmp_path, monkeypatch,
        baked={"profile": "enterprise", "orchestration": {"max_live_workers": 8}},
        overlay={"orchestration": {"max_live_workers": " 6 "}},
    )
    assert admin_policy.max_live_workers_ceiling() == 6
    _write_policy_pair(
        tmp_path, monkeypatch,
        baked={"profile": "enterprise", "orchestration": {"max_live_workers": 4}},
        overlay={"orchestration": {"max_live_workers": 8}},
    )
    assert admin_policy.max_live_workers_ceiling() == 4


def test_max_live_workers_bad_overlay_cannot_weaken_baked(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    baked = {"profile": "enterprise", "orchestration": {"max_live_workers": 4}}
    for bad in (0, -1, True, False, "nope", "8.0", [8], {"n": 8}):
        overlay = {"orchestration": {"max_live_workers": bad}}
        _write_policy_pair(tmp_path, monkeypatch, baked=baked, overlay=overlay)
        assert admin_policy.max_live_workers_ceiling() == 4, bad
        assert admin_policy.load()["orchestration"]["max_live_workers"] == 4


@pytest.mark.asyncio
async def test_update_endpoint_200_when_flag_on(tmp_path: Path, monkeypatch):
    p = tmp_path / "admin.json"
    p.write_text(json.dumps({
        "profile": "enterprise",
        "features": {"in_app_update": True},
    }), encoding="utf-8")
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(p))
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    admin_policy.reset_cache()
    monkeypatch.setattr(daemon.updater, "apply", lambda: {
        "ok": True, "updated": False, "summary": "Already up to date.",
        "components": [], "error": None,
    })
    req = make_mocked_request("POST", "/api/update", app={})
    resp = await daemon.handle_update(req)
    assert resp.status == 200
    admin_policy.reset_cache()


def test_run_command_echo(tmp_path: Path):
    out = tools.execute("run_command", tmp_path, {"argv": [sys.executable, "-c", "print(123)"]})
    assert out.get("ok") is True
    assert "123" in str(out.get("stdout") or "")


def test_watch_folder_must_be_under_home(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = Path(r"C:\Windows") if sys.platform == "win32" else Path("/")
    err = watchfolders.add_folder(ws, str(outside))
    assert isinstance(err, str)
