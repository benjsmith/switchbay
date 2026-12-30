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


def test_script_glyph_falls_back_to_shipped_mark(iso):
    folder = iso["config"] / "products"
    folder.mkdir(parents=True)
    (folder / "lab.svg").write_text(
        '<svg viewBox="0 0 24 24"><script>alert(1)</script></svg>',
        encoding="utf-8",
    )
    svg = product_load.glyph_svg("lab")
    assert svg is not None
    assert "<script" not in svg.lower()
    assert "viewBox=\"0 0 24 24\"" in svg


def test_engineering_advertises_rca_desk():
    raw = product_load.shipped_definition("engineering")
    assert raw is not None
    assert (raw.get("desks") or {}).get("emphasize", [])[0] == "rca"
    assert "rca" in product_schema.DESK_IDS
    assert product_filter.DESK_SLASH["rca"] == "rca"
    order = product_filter.desk_order(product_schema.fill_defaults(raw))
    assert order[0] == "rca"


def test_scientist_research_asks_for_papers(iso):
    from switchbay.httpapi.desk_runtime import science_research_prompt

    ws = _ws(iso, "lab")
    product_select.select_for_workspace(ws, "science")
    prompt = science_research_prompt(ws, "review the literature on attention")
    assert "source=papers" in prompt
    product_select.select_for_workspace(ws, "full")
    assert science_research_prompt(ws, "review the literature on attention") == (
        "review the literature on attention"
    )


def test_science_hides_code_and_live_preview():
    raw = product_load.shipped_definition("science")
    assert raw is not None
    filled = product_schema.fill_defaults(raw)
    assert "code" in product_filter.hidden_desk_ids(filled)
    assert "code" in product_filter.hidden_slash_names(filled)
    assert "live-preview" in product_filter.hidden_tab_ids(filled)
    assert "table" in product_filter.hidden_tab_ids(filled)
    assert "research" not in product_filter.hidden_desk_ids(filled)


def test_helper_locks_zen_and_keeps_sharing_available():
    raw = product_load.shipped_definition("helper")
    assert raw is not None
    filled = product_schema.fill_defaults(raw)
    assert filled["defaults"]["ui_mode"] == "zen"
    assert filled["defaults"]["ui_mode_lock"] is True
    assert filled["zen_surfaces"] == ["agents", "chat"]
    hide = set((filled.get("settings") or {}).get("hide") or [])
    assert "sharing" not in hide
    assert {"packs", "mcp", "pi", "wiki-health", "comms"} <= hide
    assert "code" in product_filter.hidden_desk_ids(filled)
    assert "research" in product_filter.hidden_desk_ids(filled)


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


@pytest.mark.asyncio
async def test_add_without_init_takes_last_definition_and_seeds_ontology(iso, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from switchbay import daemon

    start = _ws(iso, "start")
    added = iso["root"] / "fresh"
    added.mkdir()
    (added / "README.md").write_text("code\n", encoding="utf-8")
    product_select.select_for_workspace(start, "coding")
    monkeypatch.setattr(workspaces, "is_within_home", lambda _p: True)

    app = daemon.build_app(start)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.post("/api/workspaces/add", json={"path": str(added)})
            assert resp.status == 200
    assert product_select.selected_id(added) == "coding"
    ont = meta_ontology.config_path(added)
    assert ont.is_file()
    assert not (added / ".curator" / "meta-ontology.yaml").exists()


@pytest.mark.asyncio
async def test_add_without_init_applies_science_wiki_default(iso, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from switchbay import daemon, modestore

    start = _ws(iso, "start")
    added = iso["root"] / "science-fresh"
    added.mkdir()
    (added / "README.md").write_text("notes\n", encoding="utf-8")
    product_select.select_for_workspace(start, "science")
    monkeypatch.setattr(workspaces, "is_within_home", lambda _p: True)

    app = daemon.build_app(start)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.post("/api/workspaces/add", json={"path": str(added)})
            assert resp.status == 200
    assert product_select.selected_id(added) == "science"
    assert modestore.wiki_enabled(added) is True


@pytest.mark.asyncio
async def test_create_rejects_bad_glyph_without_leaving_files(iso, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from switchbay import daemon

    ws = _ws(iso)
    monkeypatch.setattr(workspaces, "is_within_home", lambda _p: True)
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.post("/api/product/create", json={
                "name": "Broken",
                "glyph_svg": '<svg viewBox="0 0 24 24"><script>alert(1)</script></svg>',
            })
            assert resp.status == 400
    folder = iso["config"] / "products"
    leftovers = list(folder.glob("broken*")) if folder.exists() else []
    assert leftovers == []


@pytest.mark.asyncio
async def test_create_rolls_back_when_allow_list_rejects(iso, tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from switchbay import daemon

    ws = _ws(iso)
    admin = tmp_path / "admin.json"
    admin.write_text(json.dumps({"product": {"allow": ["full", "coding"]}}))
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(admin))
    admin_policy.reset_cache()
    monkeypatch.setattr(workspaces, "is_within_home", lambda _p: True)
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.post("/api/product/create", json={"name": "Lab"})
            assert resp.status == 403
    folder = iso["config"] / "products"
    leftovers = list(folder.glob("lab*")) if folder.exists() else []
    assert leftovers == []


@pytest.mark.asyncio
async def test_admin_lock_select_returns_403(iso, tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from switchbay import daemon

    ws = _ws(iso)
    admin = tmp_path / "admin.json"
    admin.write_text(json.dumps({
        "product": {"lock": True, "definition": "coding", "allow": ["coding"]},
    }))
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(admin))
    admin_policy.reset_cache()
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.post("/api/product/select", json={"id": "full"})
            assert resp.status == 403


@pytest.mark.asyncio
async def test_corrupt_definition_file_does_not_break_product_get(iso):
    from aiohttp.test_utils import TestClient, TestServer
    from switchbay import daemon

    ws = _ws(iso)
    folder = iso["config"] / "products"
    folder.mkdir(parents=True)
    (folder / "coding.json").write_text("{not json", encoding="utf-8")
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            resp = await client.get("/api/product")
            assert resp.status == 200
            body = await resp.json()
            assert body["id"] == "full"


@pytest.mark.asyncio
async def test_create_stores_baseline_and_restore_returns_to_it(iso, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from switchbay import daemon

    ws = _ws(iso)
    monkeypatch.setattr(workspaces, "is_within_home", lambda _p: True)
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            created = await client.post("/api/product/create", json={"name": "Lab"})
            assert created.status == 200
            body = await created.json()
            assert body["id"] == "lab"
            assert body["at_defaults"] is True
            saved = await client.post("/api/product/save", json={
                "scope": "workspace",
                "definition": {
                    "display_name": "Lab edited",
                    "defaults": {"graph": False},
                    "tabs": {"hide": ["graph"]},
                },
            })
            assert saved.status == 200
            edited = await saved.json()
            assert edited["display_name"] == "Lab edited"
            assert edited["at_defaults"] is False
            restored = await client.post("/api/product/restore", json={"scope": "workspace"})
            assert restored.status == 200
            back = await restored.json()
            assert back["display_name"] == "Lab"
            assert back["at_defaults"] is True
            folder = iso["config"] / "products"
            assert (folder / "lab.created.json").is_file()


@pytest.mark.asyncio
async def test_preset_restore_clears_global_overlay(iso, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from switchbay import daemon

    ws = _ws(iso)
    product_select.select_for_workspace(ws, "coding")
    monkeypatch.setattr(workspaces, "is_within_home", lambda _p: True)
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            saved = await client.post("/api/product/save", json={
                "scope": "global",
                "definition": {
                    "display_name": "Coder edited",
                    "defaults": {"graph": True, "landing_tab": "agents"},
                    "tabs": {"hide": []},
                },
            })
            assert saved.status == 200
            edited = await saved.json()
            assert edited["display_name"] == "Coder edited"
            restored = await client.post("/api/product/restore", json={"scope": "global"})
            assert restored.status == 200
            back = await restored.json()
            assert back["display_name"] == "Coder"
            assert back["defaults"]["graph"] is False
            assert back["at_defaults"] is True


@pytest.mark.asyncio
async def test_delete_custom_profile_returns_to_workbench(iso, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from switchbay import daemon

    ws = _ws(iso)
    monkeypatch.setattr(workspaces, "is_within_home", lambda _p: True)
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            created = await client.post("/api/product/create", json={"name": "Scratch"})
            assert created.status == 200
            gone = await client.post("/api/product/delete", json={"id": "scratch"})
            assert gone.status == 200
            body = await gone.json()
            assert body["id"] == "full"
            preset = await client.post("/api/product/delete", json={"id": "coding"})
            assert preset.status == 400


@pytest.mark.asyncio
async def test_admin_lock_blocks_restore_and_delete(iso, tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from switchbay import daemon

    ws = _ws(iso)
    admin = tmp_path / "admin.json"
    admin.write_text(json.dumps({
        "product": {"lock": True, "definition": "coding", "allow": ["coding"]},
    }))
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(admin))
    admin_policy.reset_cache()
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            restore = await client.post("/api/product/restore", json={"scope": "workspace"})
            assert restore.status == 403
            delete = await client.post("/api/product/delete", json={"id": "lab"})
            assert delete.status == 403
