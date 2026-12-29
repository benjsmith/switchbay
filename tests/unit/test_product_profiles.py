"""Product profile loading, resolution, scopes, and admin pin."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from switchbay import (
    admin_policy,
    meta_ontology,
    meta_ontology_seed,
    product_filter,
    product_load,
    product_resolve,
    product_schema,
    product_select,
    statedir,
    type_palette,
    workspaces,
)
from switchbay.httpapi.workspace_files import _compose_mode


@pytest.fixture
def iso(tmp_path, monkeypatch):
    monkeypatch.delenv("SWITCHBAY_ADMIN_POLICY", raising=False)
    admin_policy.reset_cache()
    yield {
        "config": workspaces.config_dir(),
        "state": statedir.state_root(),
        "root": tmp_path,
    }
    admin_policy.reset_cache()


def _ws(iso, name="alpha") -> Path:
    path = iso["root"] / name
    path.mkdir()
    return path


def test_missing_last_definition_is_full(iso):
    assert product_select.last_definition() == "full"


def test_existing_workspace_without_selection_stays_full(iso):
    ws = _ws(iso)
    assert product_select.selected_id(ws) == "full"
    resolved = product_resolve.resolve(ws)
    assert resolved["id"] == "full"
    assert resolved["display_name"] == "Workbench"


def test_select_writes_workspace_and_last_definition(iso):
    ws = _ws(iso)
    product_select.select_for_workspace(ws, "coding")
    rec = product_select.workspace_record(ws)
    assert rec["definition"] == "coding"
    assert rec["scope"] == "global"
    last = json.loads((iso["config"] / "product.json").read_text())
    assert last["last_definition"] == "coding"
    assert product_select.selected_id(ws) == "coding"


def test_new_workspace_takes_last_definition(iso):
    first = _ws(iso, "one")
    product_select.select_for_workspace(first, "coding")
    second = _ws(iso, "two")
    product_select.apply_new_workspace(second)
    assert product_select.selected_id(second) == "coding"


def test_opening_existing_does_not_rewrite_from_last(iso):
    existing = _ws(iso, "old")
    product_select.write_last_definition("coding")
    assert product_select.workspace_record(existing) is None
    assert product_select.selected_id(existing) == "full"


def test_global_overlay_then_workspace_override(iso):
    ws = _ws(iso)
    product_select.select_for_workspace(ws, "coding")
    overlay = iso["config"] / "products" / "coding.json"
    overlay.parent.mkdir()
    overlay.write_text(json.dumps({
        "id": "coding",
        "defaults": {"graph": True},
        "tabs": {"hide": ["table"]},
    }))
    resolved = product_resolve.resolve(ws)
    assert resolved["defaults"]["graph"] is True
    product_select.write_workspace_selection(
        ws, "coding", scope="workspace",
        overrides={"defaults": {"graph": False}, "id": "coding"},
    )
    resolved = product_resolve.resolve(ws)
    assert resolved["defaults"]["graph"] is False
    assert resolved["scope"] == "workspace"


def test_admin_lock_wins(iso, tmp_path, monkeypatch):
    ws = _ws(iso)
    product_select.select_for_workspace(ws, "science")
    admin = tmp_path / "admin.json"
    admin.write_text(json.dumps({
        "product": {"lock": True, "definition": "coding", "allow": ["coding"]},
    }))
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(admin))
    admin_policy.reset_cache()
    assert product_select.selected_id(ws) == "coding"
    with pytest.raises(PermissionError):
        product_select.select_for_workspace(ws, "full")


def test_admin_feature_flags_win_over_sharing_emphasis(iso, monkeypatch):
    ws = _ws(iso)
    product_select.select_for_workspace(ws, "coding")
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    admin_policy.reset_cache()
    resolved = product_resolve.resolve(ws)
    assert resolved["defaults"]["sharing_emphasis"] is False
    assert resolved["features"]["thread_sharing"] is False


def test_coding_hides_graph_and_compose_filters_tabs(iso):
    ws = _ws(iso)
    product_select.select_for_workspace(ws, "coding")
    mode = _compose_mode(ws)
    ids = [t["id"] for t in mode["tabs"]]
    assert "graph" not in ids
    assert "overview" in ids
    assert mode["product"]["graph"] is False
    resolved = product_resolve.resolve(ws)
    assert product_filter.graph_visible(resolved) is False


def test_coding_graph_can_be_turned_back_on(iso):
    ws = _ws(iso)
    product_select.select_for_workspace(ws, "coding")
    product_select.write_workspace_selection(
        ws, "coding", scope="workspace",
        overrides={"defaults": {"graph": True}, "tabs": {"hide": []}},
    )
    resolved = product_resolve.resolve(ws)
    assert product_filter.graph_visible(resolved) is True


def test_helper_locks_zen(iso):
    ws = _ws(iso)
    product_select.select_for_workspace(ws, "helper")
    resolved = product_resolve.resolve(ws)
    assert resolved["defaults"]["ui_mode"] == "zen"
    assert resolved["defaults"]["ui_mode_lock"] is True


def test_never_hide_chat_rail_settings(iso):
    parsed = product_schema.parse_definition({
        "id": "custom",
        "tabs": {"hide": ["chat", "rail", "settings", "table"]},
        "settings": {"hide": ["models", "sharing"]},
    }, source="test")
    assert "chat" not in parsed["tabs"]["hide"]
    assert "table" in parsed["tabs"]["hide"]
    assert "models" not in parsed["settings"]["hide"]


def test_custom_extends_full(iso):
    folder = iso["config"] / "products"
    folder.mkdir(parents=True)
    (folder / "lab.json").write_text(json.dumps({
        "id": "lab",
        "display_name": "Lab",
        "extends": "science",
        "tabs": {"hide": ["plot"]},
    }))
    ws = _ws(iso)
    product_select.select_for_workspace(ws, "lab")
    resolved = product_resolve.resolve(ws)
    assert resolved["display_name"] == "Lab"
    assert "plot" in resolved["tabs"]["hide"]
    assert resolved["defaults"]["wiki"] is True


def test_meta_ontology_write_and_no_overwrite(iso):
    ws = _ws(iso)
    path = meta_ontology.config_path(ws)
    assert meta_ontology_seed.write_if_absent(ws) is True
    assert path.is_file()
    original = path.read_text()
    path.write_text(original + "\n# keep\n")
    assert meta_ontology_seed.write_if_absent(ws) is False
    assert path.read_text().endswith("# keep\n")


def test_existing_workspace_upgrade_does_not_seed(iso):
    ws = _ws(iso)
    assert not meta_ontology.config_path(ws).exists()
    product_resolve.resolve(ws)
    assert not meta_ontology.config_path(ws).exists()


def test_palette_stable_and_theme_pair(iso):
    ws = _ws(iso)
    ont = meta_ontology.MetaOntology(
        nodes=(
            meta_ontology.NodeTerm("instrument", "Instrument", "A tool."),
            meta_ontology.NodeTerm("sample", "Sample", "A specimen."),
        ),
        edges=(),
        schema_keys=(),
    )
    first = type_palette.assign_palette(ont, ws)
    second = type_palette.assign_palette(ont, ws)
    assert first["instrument"] == second["instrument"]
    assert first["instrument"]["light"] != first["instrument"]["dark"]
    reduced = meta_ontology.MetaOntology(
        nodes=(meta_ontology.NodeTerm("sample", "Sample", "A specimen."),),
        edges=(),
        schema_keys=(),
    )
    after = type_palette.assign_palette(reduced, ws)
    assert after["sample"] == first["sample"]


def test_hide_list_cannot_drop_core_never_hide_from_filter():
    tabs = [
        {"id": "overview", "kind": "overview", "source": "core"},
        {"id": "graph", "kind": "graph", "source": "core"},
    ]
    defn = product_schema.fill_defaults({
        "id": "coding",
        "tabs": {"show": ["overview"], "hide": ["graph"]},
        "defaults": {"graph": False},
    })
    kept = product_filter.filter_tabs(tabs, defn)
    assert [t["id"] for t in kept] == ["overview"]
