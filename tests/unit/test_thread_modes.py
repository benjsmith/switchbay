"""Web, Browser use, and Computer use follow the thread, not the workspace."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from switchbay import act_policy, admin_policy, conversations, daemon, permissions, thread_modes, web_policy


@pytest.fixture
def open_profile(monkeypatch):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    admin_policy.reset_cache()
    yield
    admin_policy.reset_cache()


def test_shared_thread_switch_lock_fails_closed(tmp_path: Path, open_profile, monkeypatch):
    from switchbay.sync.localstore import LocalStore, db_path

    path = db_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")

    def boom(self, thread_id):
        raise RuntimeError("store unavailable")

    monkeypatch.setattr(LocalStore, "thread_by_local", boom)
    stored = thread_modes.put(
        tmp_path, "shared",
        {"web": True, "browser": True, "computer": True},
        update_last=True,
    )
    assert stored == {"web": False, "browser": False, "computer": False}


def test_new_thread_copies_the_last_set_thread(tmp_path: Path, open_profile):
    first = conversations.new_thread(tmp_path, "first")
    assert thread_modes.get(tmp_path, first) == {
        "web": False, "browser": False, "computer": False,
    }
    thread_modes.put(tmp_path, first, {
        "web": True, "browser": True, "computer": False,
    }, update_last=True)
    second = conversations.new_thread(tmp_path, "second")
    assert thread_modes.get(tmp_path, second) == {
        "web": True, "browser": True, "computer": False,
    }
    assert thread_modes.get(tmp_path, first)["computer"] is False
    # Setting the second thread does not change the first.
    thread_modes.put(tmp_path, second, {
        "web": False, "browser": False, "computer": True,
    }, update_last=True)
    assert thread_modes.get(tmp_path, first) == {
        "web": True, "browser": True, "computer": False,
    }
    third = conversations.new_thread(tmp_path, "third")
    assert thread_modes.get(tmp_path, third) == {
        "web": False, "browser": False, "computer": True,
    }


def test_new_threads_can_start_off(tmp_path: Path, open_profile):
    first = conversations.new_thread(tmp_path, "first")
    thread_modes.put(tmp_path, first, {
        "web": True, "browser": True, "computer": True,
    }, update_last=True)
    thread_modes.set_start_off(tmp_path, True)
    second = conversations.new_thread(tmp_path, "second")
    assert thread_modes.get(tmp_path, second) == {
        "web": False, "browser": False, "computer": False,
    }
    assert thread_modes.get(tmp_path, first)["web"] is True


def test_unstamped_thread_keeps_the_workspace_file(tmp_path: Path, open_profile):
    web_policy.save(tmp_path, enabled=True)
    act_policy.save(tmp_path, browser=True, computer=False)
    assert web_policy.enabled_for(tmp_path, "old-thread") is True
    assert act_policy.flags_for(tmp_path, "old-thread") == (True, False)
    prompt, _, _ = act_policy.prepare_turn(
        "BASE", tmp_path, "grok-build", "grok-4.7",
        interactive=True, thread_id="old-thread",
    )
    assert "Browser use is on for this thread." in prompt
    assert "Computer use is on" not in prompt


def test_a_thread_turn_does_not_use_another_threads_switches(tmp_path: Path, open_profile):
    thread_modes.put(tmp_path, "alpha", {
        "web": True, "browser": True, "computer": False,
    }, update_last=False)
    thread_modes.put(tmp_path, "beta", {
        "web": False, "browser": False, "computer": True,
    }, update_last=False)
    alpha, _, _ = act_policy.prepare_turn(
        "BASE", tmp_path, "grok-build", "grok-4.7",
        interactive=True, thread_id="alpha",
    )
    beta, _, _ = act_policy.prepare_turn(
        "BASE", tmp_path, "grok-build", "grok-4.7",
        interactive=True, thread_id="beta",
    )
    assert "Browser use is on for this thread." in alpha
    assert "Computer use is on for this thread." in beta
    assert "Browser use is on" not in beta
    assert web_policy.enabled_for(tmp_path, "alpha") is True
    assert web_policy.enabled_for(tmp_path, "beta") is False
    assert permissions.web_egress_block_reason(
        tmp_path, "WebSearch", {"query": "x"}, thread_id="beta",
    ) == "web egress is off for this thread"
    assert permissions.web_egress_block_reason(
        tmp_path, "WebSearch", {"query": "x"}, thread_id="alpha",
    ) is None


@pytest.mark.asyncio
async def test_saving_one_thread_leaves_the_workspace_file(tmp_path: Path, open_profile, monkeypatch):
    from switchbay import workspaces
    monkeypatch.setattr(workspaces, "is_within_home", lambda _p: True)
    monkeypatch.setattr(
        workspaces, "resolve_path",
        lambda s, **_k: Path(s).expanduser().resolve(),
    )
    act_policy.save(tmp_path, browser=False, computer=False)

    class Req:
        app = {"workspace": tmp_path, "thread_id": "thread-a", "ws_clients": set()}
        rel_url = SimpleNamespace(query={})
        headers: dict[str, str] = {}

        async def json(self):
            return {"browser": True, "thread_id": "thread-a", "workspace": str(tmp_path)}

    async def _noop(_app, _msg):
        return None

    monkeypatch.setattr(daemon, "_broadcast", _noop)
    resp = await daemon.handle_act_policy_post(Req())  # type: ignore[arg-type]
    data = json.loads(resp.body)
    assert data["browser"] is True
    assert data["thread_id"] == "thread-a"
    assert act_policy.load(tmp_path) == {"browser": False, "computer": False}
    assert thread_modes.get(tmp_path, "thread-a")["browser"] is True


@pytest.mark.asyncio
async def test_start_off_setting_round_trip(tmp_path: Path, open_profile, monkeypatch):
    from switchbay import workspaces
    monkeypatch.setattr(workspaces, "is_within_home", lambda _p: True)
    monkeypatch.setattr(
        workspaces, "resolve_path",
        lambda s, **_k: Path(s).expanduser().resolve(),
    )

    class Req:
        app = {"workspace": tmp_path, "ws_clients": set()}
        rel_url = SimpleNamespace(query={})
        headers: dict[str, str] = {}

        async def json(self):
            return {"new_threads_start_off": True, "workspace": str(tmp_path)}

    async def _noop(_app, _msg):
        return None

    monkeypatch.setattr(daemon, "_broadcast", _noop)
    resp = await daemon.handle_act_policy_post(Req())  # type: ignore[arg-type]
    data = json.loads(resp.body)
    assert data["ok"] is True
    assert data["new_threads_start_off"] is True
    assert thread_modes.start_off(tmp_path) is True
    assert act_policy.load(tmp_path) == {"browser": False, "computer": False}
