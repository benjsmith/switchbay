"""Workspace browser use and computer use.

Both default off. While they are off, the rail prompt object and the
compiled tool list match the build with no policy file. Guidance is
appended only for an interactive turn with a mode on. The default
compiler does not grow when a mode is on; the turn adds the browser
driver's tools only then.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from switchbay import act_browser, act_policy, admin_policy, daemon, routing_status, workspaces
from switchbay.agents import rail_default


def test_default_off_creates_nothing(tmp_path: Path):
    assert act_policy.effective_flags(tmp_path) == (False, False)
    assert act_policy.load(tmp_path) == {"browser": False, "computer": False}
    assert not (tmp_path / ".orchestrator").exists()


def test_switches_are_independent_and_per_workspace(tmp_path: Path):
    act_policy.save(tmp_path, browser=True)
    assert act_policy.load(tmp_path) == {"browser": True, "computer": False}
    act_policy.save(tmp_path, computer=True)
    assert act_policy.load(tmp_path) == {"browser": True, "computer": True}
    other = tmp_path / "other"
    other.mkdir()
    assert act_policy.load(other) == {"browser": False, "computer": False}


def test_off_prompt_and_tools_match_main(tmp_path: Path):
    """Interactive turn, both modes off: prompt object and tool names unchanged."""
    base = rail_default.SYSTEM_PROMPT
    local = rail_default.LOCAL_SYSTEM_PROMPT
    tools = [t["name"] for t in rail_default.tools_for_provider(local=False)]
    local_tools = [t["name"] for t in rail_default.tools_for_provider(local=True)]
    prompt, warn, names = act_policy.prepare_turn(
        base, tmp_path, "grok-build", "grok-4.7", interactive=True,
    )
    local_prompt, local_warn, local_names = act_policy.prepare_turn(
        local, tmp_path, "ollama", "llama3.2", interactive=True,
    )
    assert prompt is base
    assert local_prompt is local
    assert warn is None and local_warn is None
    assert names == () and local_names == ()
    assert "Browser use is on" not in base
    assert "Computer use is on" not in base
    assert "pixels last" not in base
    assert "pixels last" not in local
    assert not any(name.startswith("act_") for name in tools)
    assert [t["name"] for t in rail_default.tools_for_provider(local=False)] == tools
    assert [t["name"] for t in rail_default.tools_for_provider(local=True)] == local_tools
    # The default compiler stays put. A turn with Browser use on receives
    # the driver tools; Computer use alone does not.
    act_policy.save(tmp_path, browser=True, computer=True)
    assert [t["name"] for t in rail_default.tools_for_provider(local=False)] == tools
    assert [t["name"] for t in rail_default.tools_for_provider(local=True)] == local_tools
    assert act_policy.tool_names_for(True, True) == act_browser.TOOL_NAMES
    assert act_policy.tool_names_for(False, True) == ()


def test_background_turn_does_not_read_policy(tmp_path: Path, monkeypatch):
    def boom(_workspace: Path):
        raise AssertionError("background turn read the policy file")

    monkeypatch.setattr(act_policy, "load", boom)
    base = rail_default.SYSTEM_PROMPT
    prompt, warn, names = act_policy.prepare_turn(
        base, tmp_path, "grok-build", "grok-4.7", interactive=False,
    )
    assert prompt is base
    assert warn is None
    assert names == ()


def test_guidance_only_for_the_mode_that_is_on(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    admin_policy.reset_cache()
    base = "BASE"
    act_policy.save(tmp_path, browser=True, computer=False)
    prompt, warn, names = act_policy.prepare_turn(
        base, tmp_path, "grok-build", "grok-4.7", interactive=True,
    )
    assert prompt.startswith("BASE\n\n")
    assert "Browser use is on" in prompt
    assert "Computer use is on" not in prompt
    assert "best way to meet the query and the goal" in prompt
    assert "API or a CLI" in prompt
    assert "pixels last" in prompt
    assert warn is None
    assert names == act_browser.TOOL_NAMES

    act_policy.save(tmp_path, browser=False, computer=True)
    prompt, _, _ = act_policy.prepare_turn(
        base, tmp_path, "claude-code", "sonnet", interactive=True,
    )
    assert "Computer use is on" in prompt
    assert "Browser use is on" not in prompt

    act_policy.save(tmp_path, browser=True, computer=True)
    prompt, _, _ = act_policy.prepare_turn(
        base, tmp_path, "openai-codex", "gpt-6.2-sol", interactive=True,
    )
    assert "Browser use and computer use are on" in prompt
    assert "Use them only when" in prompt


def test_registered_tools_follow_the_toggle(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(act_policy, "_BROWSER_TOOLS", ("act_observe",))
    monkeypatch.setattr(act_policy, "_COMPUTER_TOOLS", ("act_desktop",))
    assert act_policy.tool_names_for(False, False) == ()
    _, _, names = act_policy.prepare_turn(
        "BASE", tmp_path, "grok-build", "grok-4.7", interactive=True,
    )
    assert names == ()
    act_policy.save(tmp_path, browser=True, computer=False)
    _, _, names = act_policy.prepare_turn(
        "BASE", tmp_path, "grok-build", "grok-4.7", interactive=True,
    )
    assert names == ("act_observe",)
    act_policy.save(tmp_path, computer=True)
    _, _, names = act_policy.prepare_turn(
        "BASE", tmp_path, "grok-build", "grok-4.7", interactive=True,
    )
    assert names == ("act_observe", "act_desktop")


def test_grok_4_7_is_not_warned():
    assert act_policy.unfit("grok-build", "grok-4.7") is None
    assert act_policy.unfit("grok-build", "grok-4.7-build-fast") is None
    assert act_policy.unfit("xai", "xai/grok-4.7") is None
    # Approved id wins even if the provider is local.
    assert act_policy.unfit("ollama", "grok-4.7") is None
    assert act_policy.warning_text(
        "grok-build", "grok-4.7", browser=True, computer=True,
    ) is None


def test_unfit_is_local_or_no_tool_channel():
    local = act_policy.unfit("ollama", "llama3.2")
    assert local is not None and local.code == "local-observe-move"
    # mlx advertises in-process tools and is still local.
    mlx = act_policy.unfit("mlx", "local")
    assert mlx is not None and mlx.code == "local-observe-move"
    llamacpp = act_policy.unfit("llamacpp", "local")
    assert llamacpp is not None and llamacpp.code == "local-observe-move"
    # Claude's API sends the tool list and reads tool_use back. The
    # capabilities.tools flag on that provider is stale and is not the rule.
    assert act_policy.unfit("anthropic", "claude-sonnet-4-6") is None
    gemini = act_policy.unfit("gemini", "gemini-2.5-pro")
    assert gemini is not None and gemini.code == "no-tool-calling"
    # CLI seats call tools through MCP even when capabilities.tools is false.
    assert act_policy.unfit("claude-code", "sonnet") is None
    assert act_policy.unfit("openai-codex", "gpt-6.2-sol") is None
    assert act_policy.unfit("grok-build", "grok-4.6") is None
    assert act_policy.unfit("grok-build", "grok-composer-2.5-fast") is None
    assert act_policy.unfit("openai", "gpt-4.1") is None
    unknown = act_policy.unfit("not-a-provider", "some-model")
    assert unknown is not None and unknown.code == "no-tool-calling"


def test_warning_names_the_selected_modes():
    text = act_policy.warning_text(
        "ollama", "llama3.2", browser=True, computer=False,
    )
    assert text is not None
    assert "unlikely to handle the selected modes" in text
    assert "browser use" in text
    assert "computer use" not in text
    both = act_policy.warning_text(
        "gemini", "gemini-2.5-pro", browser=True, computer=True,
    )
    assert both is not None
    assert "browser use and computer use" in both
    assert "cannot call tools" in both
    assert act_policy.warning_text(
        "ollama", "llama3.2", browser=False, computer=False,
    ) is None


def test_routing_warning_only_when_a_mode_is_on(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    admin_policy.reset_cache()
    assert act_policy.routing_warning(tmp_path, "ollama", "llama3.2") is None
    summary = routing_status.compute(tmp_path, "ollama", "llama3.2")
    assert summary["warnings"] == []
    act_policy.save(tmp_path, browser=True, computer=True)
    warn = act_policy.routing_warning(tmp_path, "ollama", "llama3.2")
    assert warn is not None
    assert warn["kind"] == "act-model"
    assert "unlikely to handle the selected modes" in warn["message"]
    summary = routing_status.compute(tmp_path, "ollama", "llama3.2")
    assert any(w["kind"] == "act-model" for w in summary["warnings"])
    assert act_policy.routing_warning(tmp_path, "grok-build", "grok-4.7") is None


def test_enterprise_flag_denies_both(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    admin_policy.reset_cache()
    act_policy.save(tmp_path, browser=True, computer=True)
    assert act_policy.effective_flags(tmp_path) == (False, False)
    view = act_policy.public_view(tmp_path, provider_id="ollama", model="llama3.2")
    assert view["admin_allows"] is False
    assert view["browser"] is False and view["computer"] is False
    assert view["requested_browser"] is True and view["requested_computer"] is True
    assert view["model_warning"] is None
    base = "BASE"
    prompt, warn, names = act_policy.prepare_turn(
        base, tmp_path, "ollama", "llama3.2", interactive=True,
    )
    assert prompt is base and warn is None and names == ()
    admin_policy.reset_cache()


def test_ui_view_skips_provider_resolution_while_off(tmp_path: Path, monkeypatch):
    def boom() -> str:
        raise AssertionError("resolved a provider while both modes were off")

    monkeypatch.setattr(
        "switchbay.httpapi.llm_http._resolve_default_provider", boom,
    )
    view = act_policy.view_for_ui(tmp_path)
    assert view["model_warning"] is None
    assert view["browser"] is False and view["computer"] is False


def test_ui_view_warns_for_the_headline_model(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    admin_policy.reset_cache()
    monkeypatch.setattr(
        "switchbay.httpapi.llm_http._resolve_default_provider",
        lambda: "ollama",
    )
    monkeypatch.setattr(
        "switchbay.httpapi.llm_http._effective_model",
        lambda _pid: "llama3.2",
    )
    act_policy.save(tmp_path, computer=True)
    view = act_policy.view_for_ui(tmp_path)
    assert view["computer"] is True and view["browser"] is False
    assert view["model_warning"]
    assert "unlikely to handle the selected modes" in view["model_warning"]
    assert "computer use" in view["model_warning"]


def _allow_workspace(monkeypatch):
    monkeypatch.setattr(workspaces, "is_within_home", lambda _p: True)
    monkeypatch.setattr(
        workspaces, "resolve_path",
        lambda s, **_k: Path(s).expanduser().resolve(),
    )


@pytest.mark.asyncio
async def test_post_updates_one_switch_in_the_originating_workspace(tmp_path, monkeypatch):
    _allow_workspace(monkeypatch)
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    admin_policy.reset_cache()
    a = tmp_path / "alpha"
    b = tmp_path / "beta"
    a.mkdir()
    b.mkdir()
    act_policy.save(b, computer=True)
    broadcasts: list[dict] = []

    async def fake_broadcast(_app, msg):
        broadcasts.append(msg)

    monkeypatch.setattr(daemon, "_broadcast", fake_broadcast)

    class Req:
        app = {"workspace": b, "ws_clients": set()}
        rel_url = SimpleNamespace(query={})
        headers: dict[str, str] = {}

        async def json(self):
            return {"browser": True, "workspace": str(a)}

    resp = await daemon.handle_act_policy_post(Req())  # type: ignore[arg-type]
    data = json.loads(resp.body)
    assert data["ok"] is True
    assert data["browser"] is True
    assert data["computer"] is False
    assert Path(data["workspace"]).resolve() == a.resolve()
    assert act_policy.load(a) == {"browser": True, "computer": False}
    assert act_policy.load(b) == {"browser": False, "computer": True}
    inner = broadcasts[0].get("value") if broadcasts[0].get("type") == "CUSTOM" else broadcasts[0]
    assert (inner or {}).get("type") == "act_policy"


@pytest.mark.asyncio
async def test_post_rejected_when_admin_denies(tmp_path, monkeypatch):
    _allow_workspace(monkeypatch)
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    admin_policy.reset_cache()
    a = tmp_path / "alpha"
    a.mkdir()

    class Req:
        app = {"workspace": a, "ws_clients": set()}
        rel_url = SimpleNamespace(query={})
        headers: dict[str, str] = {}

        async def json(self):
            return {"browser": True, "computer": True}

    resp = await daemon.handle_act_policy_post(Req())  # type: ignore[arg-type]
    assert resp.status == 403
    data = json.loads(resp.body)
    assert data["admin_allows"] is False
    assert data["browser"] is False
    assert act_policy.load(a) == {"browser": False, "computer": False}
    admin_policy.reset_cache()
