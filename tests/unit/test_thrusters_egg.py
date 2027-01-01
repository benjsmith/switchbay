"""Mars Hopper easter egg: thrusters tab lifecycle."""

from __future__ import annotations

import json
from pathlib import Path

from switchbay import modestore, tabstore, tools, ui_focus


def _kinds(ws: Path) -> list[str]:
    path = modestore.existing_mode_path(ws)
    assert path is not None
    data = json.loads(path.read_text())
    return [t.get("kind") for t in data["tabs"]]


def test_add_thrusters_appends_idempotent(tmp_path: Path) -> None:
    tab = tabstore.add_thrusters_tab(tmp_path)
    assert tab is not None
    assert tab["kind"] == tabstore.THRUSTERS_TAB_KIND
    assert tab["title"] == "Hopper"
    assert _kinds(tmp_path).count("thrusters") == 1
    assert _kinds(tmp_path)[-1] == "thrusters"
    tabstore.add_thrusters_tab(tmp_path)
    assert _kinds(tmp_path).count("thrusters") == 1
    assert tabstore.thrusters_tab_present(tmp_path) is True


def test_remove_thrusters(tmp_path: Path) -> None:
    tabstore.add_thrusters_tab(tmp_path)
    assert tabstore.remove_thrusters_tab(tmp_path) is True
    assert tabstore.thrusters_tab_present(tmp_path) is False
    assert "thrusters" not in _kinds(tmp_path)
    assert tabstore.remove_thrusters_tab(tmp_path) is False


def test_hidden_from_user_tabs_list(tmp_path: Path) -> None:
    tabstore.add_thrusters_tab(tmp_path)
    listed = tabstore.list_user_tabs(tmp_path)
    assert all(t.get("kind") != "thrusters" for t in listed)


def test_hidden_from_agent_ui_state(tmp_path: Path) -> None:
    (tmp_path / "wiki").mkdir()
    tabstore.add_thrusters_tab(tmp_path)
    ui_focus.save(tmp_path, "tabs", {
        "active_id": "thrusters",
        "active_kind": "thrusters",
        "active_title": "Hopper",
    })
    out = tools.execute("ui_state", tmp_path, {})
    assert isinstance(out, dict)
    assert all(t.get("kind") != "thrusters" for t in out["tabs"])
    assert all(t.get("title") != "Hopper" for t in out["tabs"])
    assert out["active"] is None
    opened = tools.execute("open_tab", tmp_path, {"tab": "Hopper"})
    assert isinstance(opened, dict) and opened.get("ok") is False
