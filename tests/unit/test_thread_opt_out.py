"""Local-only workspaces leave sharing storage untouched."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from switchbay import admin_policy, app_settings, conversations, thread_modes
from switchbay.httpapi.thread_sync import _pump_tick, _sharing_ready
from switchbay.sync.group import is_group_thread, picker_tree
from switchbay.sync.localstore import LocalStore, db_path
from switchbay.sync.runtime import intercept_chat


def _sync_files(workspace: Path) -> list[Path]:
    return [
        path for path in workspace.rglob("*")
        if path.is_file() and path.name in {"thread_sync.db", "thread_sync.db-wal", "thread_sync.db-shm"}
    ]


def _sync_tables(workspace: Path) -> set[str]:
    path = db_path(workspace)
    if not path.is_file():
        return set()
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if str(row[0]).startswith("sync_")
        }
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_local_only_paths_leave_no_sync_database(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    admin_policy.reset_cache()
    app_settings.set_sync_server_url("")
    workspace = tmp_path / "local-ws"
    workspace.mkdir()

    assert _sharing_ready() is False
    await _pump_tick({"workspace": workspace, "thread_sync_slot": {"client": None}})
    stored = thread_modes.put(
        workspace, "local-thread",
        {"web": True, "browser": False, "computer": False},
        update_last=True,
    )
    assert stored["web"] is True
    handled = await intercept_chat(
        {"workspace": workspace, "thread_id": "local-thread"},
        None, "hello", thread_id="local-thread",
    )
    assert handled is False
    assert is_group_thread(workspace, "local-thread") is False
    assert _sync_files(workspace) == []
    assert not db_path(workspace).is_file()

    thread_id = conversations.new_thread(workspace, title="Local")
    listed = picker_tree(workspace, conversations.list_threads(workspace))
    assert any(row["thread_id"] == thread_id for row in listed)
    assert conversations.archive_thread(workspace, thread_id) is True
    assert _sync_files(workspace) == []
    assert _sync_tables(workspace) == set()


@pytest.mark.asyncio
async def test_policy_disabled_pump_does_not_open_the_store(tmp_path: Path, monkeypatch):
    policy = tmp_path / "admin.json"
    policy.write_text(json.dumps({
        "profile": "enterprise",
        "features": {"thread_sharing": False},
    }), encoding="utf-8")
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(policy))
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    admin_policy.reset_cache()
    app_settings.set_sync_server_url("https://sync.example")
    workspace = tmp_path / "locked-ws"
    workspace.mkdir()

    def boom(*_args, **_kwargs):
        raise AssertionError("pump opened sharing while policy disabled it")

    monkeypatch.setattr("switchbay.httpapi.thread_sync.ThreadSync", boom)
    assert _sharing_ready() is False
    await _pump_tick({"workspace": workspace, "thread_sync_slot": {"client": None}})
    assert _sync_files(workspace) == []
    assert not db_path(workspace).is_file()
    admin_policy.reset_cache()


def test_switch_lock_fails_closed_when_store_exists_and_raises(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    admin_policy.reset_cache()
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
