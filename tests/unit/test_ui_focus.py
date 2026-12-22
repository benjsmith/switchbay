"""ui_focus multi-surface store + combined prompt lines."""

from __future__ import annotations

from pathlib import Path

from switchbay import selection, sheet_focus, statedir, ui_focus


def test_save_load_surfaces(tmp_path: Path):
    saved = ui_focus.save(tmp_path, "table", {"sql": "SELECT 1"})
    assert saved["surface"] == "table"
    assert saved["sql"] == "SELECT 1"
    assert saved["updated_at"]
    loaded = ui_focus.load(tmp_path, "table")
    assert loaded is not None
    assert loaded["sql"] == "SELECT 1"


def test_combined_prompt_includes_fresh_surfaces(tmp_path: Path):
    sheet_focus.save(tmp_path, {"a1": "H18", "used_range": "A1:H17"})
    ui_focus.save(tmp_path, "table", {"sql": "SELECT * FROM pages LIMIT 5"})
    ui_focus.save(tmp_path, "plot", {"id": "sales", "name": "Sales"})
    ui_focus.save(tmp_path, "sketch", {
        "sketch_id": "slide-1", "name": "Title",
    })
    text = ui_focus.combined_prompt_lines(tmp_path)
    assert text is not None
    assert "Sheet cell H18" in text
    assert "Table SQL" in text
    assert "Plot" in text and "sales" in text
    assert "Sketch" in text and "slide-1" in text
    assert "author_sketch" in text


def test_empty_workspace_no_prompt(tmp_path: Path):
    assert ui_focus.combined_prompt_lines(tmp_path) is None


def test_plot_zone_dimensions_reach_the_rail_prompt(tmp_path: Path):
    ui_focus.save(tmp_path, "plot", {"width": 612, "height": 304})
    text = ui_focus.combined_prompt_lines(tmp_path)
    assert text is not None
    assert "612" in text and "304" in text
    assert "Plot zone" in text


def test_plain_workspace_ui_state_lives_outside_the_folder(tmp_path: Path):
    ws = tmp_path / "coding"
    ws.mkdir()
    ui_focus.save(ws, "tabs", {"active_id": "overview", "active_kind": "overview"})
    selection.save(ws, {"kind": "page", "id": "index", "path": "wiki/index.md"})

    assert not (ws / ".workbench").exists()
    state = statedir.workspace_ui_state_dir(ws)
    assert (state / "ui-focus-tabs.json").is_file()
    assert (state / "selection.json").is_file()
    loaded = ui_focus.load(ws, "tabs")
    assert loaded is not None
    assert loaded["active_id"] == "overview"
    sel = selection.load(ws)
    assert sel is not None
    assert sel["path"] == "wiki/index.md"


def test_classic_workbench_keeps_in_repo_ui_state(tmp_path: Path):
    ws = tmp_path / "kb"
    (ws / ".workbench" / "state").mkdir(parents=True)
    ui_focus.save(ws, "tabs", {"active_id": "graph"})
    selection.save(ws, {"kind": "page", "id": "index", "path": "wiki/index.md"})

    assert (ws / ".workbench" / "state" / "ui-focus-tabs.json").is_file()
    assert (ws / ".workbench" / "state" / "selection.json").is_file()
    external = statedir.workspace_state_dir(ws) / "state"
    assert not (external / "ui-focus-tabs.json").exists()
    assert not (external / "selection.json").exists()
