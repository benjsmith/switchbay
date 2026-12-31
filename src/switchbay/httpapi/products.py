"""HTTP handlers for product profile selection and customization.

Split out of switchbay.daemon so this concept has its own module.
The daemon re-exports every name; tests that monkeypatch
switchbay.daemon still apply, because patched helpers are read
back through _daemon_ns at call time.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from aiohttp import web

from switchbay import (
    glyph_generate,
    glyph_svg,
    meta_ontology_seed,
    modestore,
    product_files,
    workspaces,
    product_load,
    product_resolve,
    product_schema,
    product_select,
)
from switchbay.httpapi._ns import _daemon_ns

log = logging.getLogger("switchbay.daemon")


def public_product(workspace: Path) -> dict[str, Any]:
    resolved = product_resolve.resolve(workspace)
    ident = str(resolved.get("id") or product_schema.DEFAULT_ID)
    return {
        "id": ident,
        "display_name": resolved.get("display_name"),
        "color": resolved.get("color"),
        "glyph_svg": resolved.get("glyph_svg"),
        "scope": resolved.get("scope"),
        "locked": bool(resolved.get("locked")),
        "allow": resolved.get("allow"),
        "tabs": resolved.get("tabs"),
        "desks": resolved.get("desks"),
        "settings": resolved.get("settings"),
        "defaults": resolved.get("defaults"),
        "zen_surfaces": resolved.get("zen_surfaces"),
        "curator_guidance": resolved.get("curator_guidance") or "",
        "sharing_emphasis": bool(
            (resolved.get("defaults") or {}).get("sharing_emphasis")
        ),
        "features": resolved.get("features") or {},
        "catalog": product_resolve.catalog(),
        "workspace_scoped": product_select.workspace_scoped_peers(ident),
        "last_definition": product_select.last_definition(),
        "definition": _editable_definition(resolved),
        "settings_hide": list((resolved.get("settings") or {}).get("hide") or []),
        "graph": bool((resolved.get("defaults") or {}).get("graph", True))
        and "graph" not in ((resolved.get("tabs") or {}).get("hide") or []),
        "landing_tab": (resolved.get("defaults") or {}).get("landing_tab"),
        "ui_mode_lock": bool((resolved.get("defaults") or {}).get("ui_mode_lock")),
        "preset": ident in product_schema.PRESET_IDS,
        "restore_defaults": _editable_definition(product_schema.fill_defaults(_defaults_definition(ident))),
        "at_defaults": _matches_defaults(resolved, ident),
    }


async def handle_product_get(request: web.Request) -> web.Response:
    workspace: Path = request.app["workspace"]
    return web.json_response(public_product(workspace))


async def handle_product_select(request: web.Request) -> web.Response:
    workspace: Path = request.app["workspace"]
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid json"}, status=400)
    ident = product_schema.valid_id((body or {}).get("id"))
    if ident is None:
        return web.json_response({"error": "id required"}, status=400)
    try:
        product_select.select_for_workspace(workspace, ident)
    except PermissionError as exc:
        return web.json_response({"error": str(exc)}, status=403)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    meta_ontology_seed.offer_after_explicit_action(workspace)
    _apply_profile_wiki_default(workspace)
    await _daemon_ns._broadcast(request.app, _daemon_ns._hello_payload(request.app))
    return web.json_response(public_product(workspace))


async def handle_product_save(request: web.Request) -> web.Response:
    workspace: Path = request.app["workspace"]
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "object required"}, status=400)
    if product_load.admin_lock():
        return web.json_response(
            {"error": "the organisation set the product profile"}, status=403,
        )
    ident = product_select.selected_id(workspace)
    scope = str(body.get("scope") or "workspace").strip().lower()
    if scope not in product_schema.SCOPES:
        return web.json_response({"error": "scope must be workspace or global"}, status=400)
    overlay = body.get("definition")
    if not isinstance(overlay, dict):
        return web.json_response({"error": "definition required"}, status=400)
    try:
        parsed = product_schema.parse_definition(
            {**overlay, "id": ident}, source="save",
        )
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    parsed.pop("id", None)
    warning = _apply_definition(workspace, ident, scope, parsed, body.get("move_workspace_scoped"))
    if warning is not None:
        return web.json_response(warning)
    if (parsed.get("defaults") or {}).get("wiki") is True:
        meta_ontology_seed.offer_after_explicit_action(workspace)
    await _daemon_ns._broadcast(request.app, _daemon_ns._hello_payload(request.app))
    return web.json_response(public_product(workspace))


async def handle_product_create(request: web.Request) -> web.Response:
    workspace: Path = request.app["workspace"]
    if product_load.admin_lock():
        return web.json_response(
            {"error": "the organisation set the product profile"}, status=403,
        )
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid json"}, status=400)
    name = str((body or {}).get("name") or "").strip()
    if not name:
        return web.json_response({"error": "name required"}, status=400)
    ident = product_schema.slug_from_name(name)
    taken = set(product_load.list_available_ids()) | set(product_schema.PRESET_IDS)
    base = ident
    n = 2
    while ident in taken:
        ident = f"{base}-{n}"
        n += 1
    allow = product_load.admin_allow()
    if allow is not None and ident not in allow:
        return web.json_response(
            {"error": "the organisation does not allow this profile"},
            status=403,
        )
    glyph = (body or {}).get("glyph_svg")
    svg: str | None = None
    if isinstance(glyph, str) and glyph.strip():
        try:
            svg = glyph_svg.validate_glyph(glyph)
        except glyph_svg.GlyphError as exc:
            return web.json_response({"error": str(exc)}, status=400)
    else:
        svg = product_load.glyph_svg("full")
    full = product_load.shipped_definition(product_schema.DEFAULT_ID) or {}
    payload = {
        "id": ident,
        "display_name": name,
        "extends": "full",
        "color": full.get("color") or {"light": "#2f9874", "dark": "#6be8b3"},
        "glyph": f"{ident}.svg",
        "tabs": full.get("tabs"),
        "desks": full.get("desks"),
        "settings": full.get("settings"),
        "defaults": full.get("defaults"),
        "curator_guidance": "",
        "ontology": "default",
    }
    json_path = product_files.user_products_dir() / f"{ident}.json"
    svg_path = product_files.user_products_dir() / f"{ident}.svg"
    written: list[Path] = []
    try:
        product_files.write_json(json_path, payload)
        written.append(json_path)
        created_path = _created_baseline_path(ident)
        product_files.write_json(created_path, payload)
        written.append(created_path)
        if svg:
            product_files.write_text(svg_path, svg)
            written.append(svg_path)
        product_select.select_for_workspace(workspace, ident)
    except PermissionError as exc:
        _rollback_created(written)
        return web.json_response({"error": str(exc)}, status=403)
    except Exception:
        _rollback_created(written)
        raise
    meta_ontology_seed.offer_after_explicit_action(workspace)
    await _daemon_ns._broadcast(request.app, _daemon_ns._hello_payload(request.app))
    return web.json_response(public_product(workspace))


async def handle_product_restore(request: web.Request) -> web.Response:
    workspace: Path = request.app["workspace"]
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "object required"}, status=400)
    if product_load.admin_lock():
        return web.json_response(
            {"error": "the organisation set the product profile"}, status=403,
        )
    ident = product_select.selected_id(workspace)
    scope = str(body.get("scope") or product_select.selected_scope(workspace)).strip().lower()
    if scope not in product_schema.SCOPES:
        return web.json_response({"error": "scope must be workspace or global"}, status=400)
    baseline = _defaults_definition(ident)
    parsed = product_schema.parse_definition({**baseline, "id": ident}, source="restore")
    parsed.pop("id", None)
    warning = _apply_definition(workspace, ident, scope, parsed, body.get("move_workspace_scoped"))
    if warning is not None:
        return web.json_response(warning)
    if scope == "global" and ident in product_schema.PRESET_IDS:
        overlay = product_files.user_products_dir() / f"{ident}.json"
        if overlay.is_file():
            overlay.unlink()
    await _daemon_ns._broadcast(request.app, _daemon_ns._hello_payload(request.app))
    return web.json_response(public_product(workspace))


async def handle_product_delete(request: web.Request) -> web.Response:
    workspace: Path = request.app["workspace"]
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid json"}, status=400)
    if product_load.admin_lock():
        return web.json_response(
            {"error": "the organisation set the product profile"}, status=403,
        )
    ident = product_schema.valid_id((body or {}).get("id"))
    if ident is None:
        return web.json_response({"error": "id required"}, status=400)
    if ident in product_schema.PRESET_IDS:
        return web.json_response({"error": "preset profiles cannot be deleted"}, status=400)
    if ident not in product_load.list_available_ids():
        return web.json_response({"error": f"unknown product profile: {ident}"}, status=400)
    allow = product_load.admin_allow()
    if allow is not None and ident not in allow:
        return web.json_response(
            {"error": "the organisation does not allow this profile"},
            status=403,
        )
    folder = product_files.user_products_dir()
    for path in (
        folder / f"{ident}.json",
        folder / f"{ident}.svg",
        _created_baseline_path(ident),
    ):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
    fallback = product_schema.DEFAULT_ID
    if product_select.last_definition() == ident:
        product_select.write_last_definition(fallback)
    data = workspaces.load()
    for raw in data.get("paths") or []:
        path = Path(str(raw))
        record = product_select.workspace_record(path)
        if record and product_schema.valid_id(record.get("definition")) == ident:
            product_select.write_workspace_selection(path, fallback, scope="global")
    if product_select.selected_id(workspace) == ident:
        product_select.write_workspace_selection(workspace, fallback, scope="global")
    await _daemon_ns._broadcast(request.app, _daemon_ns._hello_payload(request.app))
    return web.json_response(public_product(workspace))


def _rollback_created(paths: list[Path]) -> None:
    for path in paths:
        try:
            path.unlink()
        except OSError:
            log.warning("could not remove %s after a failed profile create", path)


async def handle_product_glyph(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid json"}, status=400)
    prompt = str((body or {}).get("prompt") or "").strip()
    try:
        svg = await glyph_generate.generate_glyph(prompt)
    except glyph_svg.GlyphError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    except TimeoutError:
        return web.json_response({"error": "glyph generation timed out"}, status=504)
    except Exception as exc:  # noqa: BLE001
        log.warning("glyph generation failed: %s", exc)
        return web.json_response({"error": "glyph generation failed"}, status=502)
    return web.json_response({"svg": svg, "rail": glyph_generate.rail_choice()})


def _created_baseline_path(ident: str) -> Path:
    return product_files.user_products_dir() / f"{ident}.created.json"


def _defaults_definition(ident: str) -> dict[str, Any]:
    if ident in product_schema.PRESET_IDS:
        shipped = product_load.shipped_definition(ident)
        return dict(shipped or {"id": ident})
    stored = product_files.read_json(_created_baseline_path(ident))
    if stored:
        stored = dict(stored)
        stored["id"] = ident
        return stored
    current = product_load.user_definition(ident) or {}
    full = product_load.shipped_definition(product_schema.DEFAULT_ID) or {}
    return {
        "id": ident,
        "display_name": current.get("display_name") or ident,
        "extends": "full",
        "color": full.get("color") or {"light": "#2f9874", "dark": "#6be8b3"},
        "glyph": current.get("glyph") or f"{ident}.svg",
        "tabs": full.get("tabs"),
        "desks": full.get("desks"),
        "settings": full.get("settings"),
        "defaults": full.get("defaults"),
        "curator_guidance": "",
        "ontology": "default",
    }


def _snapshot(defn: dict[str, Any]) -> dict[str, Any]:
    filled = product_schema.fill_defaults(defn)
    defaults = dict(filled.get("defaults") or {})
    return {
        "display_name": filled.get("display_name"),
        "color": filled.get("color"),
        "tabs_hide": sorted((filled.get("tabs") or {}).get("hide") or []),
        "desks_hide": sorted((filled.get("desks") or {}).get("hide") or []),
        "settings_hide": sorted((filled.get("settings") or {}).get("hide") or []),
        "ui_mode": defaults.get("ui_mode"),
        "ui_mode_lock": bool(defaults.get("ui_mode_lock")),
        "wiki": defaults.get("wiki"),
        "graph": defaults.get("graph") is not False,
        "landing_tab": defaults.get("landing_tab") or None,
        "sharing_emphasis": bool(defaults.get("sharing_emphasis")),
        "curator_guidance": filled.get("curator_guidance") or "",
    }


def _matches_defaults(resolved: dict[str, Any], ident: str) -> bool:
    return _snapshot(resolved) == _snapshot(_defaults_definition(ident))


def _apply_definition(
    workspace: Path,
    ident: str,
    scope: str,
    parsed: dict[str, Any],
    confirm: Any,
) -> dict[str, Any] | None:
    if scope == "workspace":
        product_select.write_workspace_selection(
            workspace, ident, scope="workspace", overrides=parsed,
        )
        return None
    peers = product_select.workspace_scoped_peers(ident)
    if peers and confirm is None:
        return {
            "warning": "workspace_scoped",
            "workspaces": peers,
            "product": public_product(workspace),
        }
    _write_global_overlay(ident, parsed)
    if peers and confirm is True:
        product_select.move_peers_to_global(ident)
    product_select.write_workspace_selection(workspace, ident, scope="global")
    return None


def _editable_definition(resolved: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": resolved.get("id"),
        "display_name": resolved.get("display_name"),
        "color": resolved.get("color"),
        "glyph": resolved.get("glyph"),
        "tabs": resolved.get("tabs"),
        "desks": resolved.get("desks"),
        "settings": resolved.get("settings"),
        "defaults": resolved.get("defaults"),
        "zen_surfaces": resolved.get("zen_surfaces"),
        "curator_guidance": resolved.get("curator_guidance") or "",
    }


def _write_global_overlay(ident: str, overlay: dict[str, Any]) -> None:
    path = product_files.user_products_dir() / f"{ident}.json"
    current = product_files.read_json(path) or {"id": ident}
    merged = {**current, **overlay, "id": ident}
    if ident in product_schema.PRESET_IDS:
        merged.pop("extends", None)
    product_files.write_json(path, merged)


def _apply_profile_wiki_default(workspace: Path) -> None:
    resolved = product_resolve.resolve(workspace)
    wiki = (resolved.get("defaults") or {}).get("wiki")
    if wiki is None:
        return
    raw = modestore._read_raw(workspace)
    if modestore._explicit_wiki_enabled(raw) is not None:
        return
    if modestore.is_legacy_wiki_workspace(workspace):
        return
    try:
        modestore.set_wiki_enabled(workspace, bool(wiki))
    except modestore.ModeFileUnreadable:
        log.warning("could not apply wiki default for %s", workspace)
