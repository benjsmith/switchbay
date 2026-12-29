"""Resolve the product definition that applies to one workspace.

Later layers win: shipped or extended preset, global overlay,
workspace overrides, then admin feature flags. Admin lock pins the id.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import admin_policy, product_load, product_schema, product_select


def resolve(workspace: Path) -> dict[str, Any]:
    ident = product_select.selected_id(workspace)
    base = _base_definition(ident)
    overlay = product_load.user_definition(ident) or {}
    if overlay:
        overlay = {k: v for k, v in overlay.items() if k != "id"}
        base = product_schema.merge_definition(base, overlay)
    admin_custom = product_load.admin_definition(ident)
    if admin_custom and ident not in product_schema.PRESET_IDS:
        admin_custom = {k: v for k, v in admin_custom.items() if k != "id"}
        base = product_schema.merge_definition(base, admin_custom)
    overrides = product_select.workspace_overrides(workspace)
    if overrides:
        base = product_schema.merge_definition(base, overrides)
    filled = product_schema.fill_defaults(base)
    filled["id"] = ident
    filled["scope"] = product_select.selected_scope(workspace)
    filled["locked"] = product_load.admin_lock()
    filled["allow"] = product_load.admin_allow()
    filled["glyph_svg"] = product_load.glyph_svg(ident, filled.get("glyph"))
    _apply_admin_features(filled)
    return filled


def catalog() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for ident in product_load.list_available_ids():
        defn = _base_definition(ident)
        overlay = product_load.user_definition(ident) or {}
        if overlay:
            defn = product_schema.merge_definition(
                defn, {k: v for k, v in overlay.items() if k != "id"},
            )
        filled = product_schema.fill_defaults(defn)
        rows.append({
            "id": ident,
            "display_name": filled["display_name"],
            "color": filled["color"],
            "glyph_svg": product_load.glyph_svg(ident, filled.get("glyph")),
            "preset": ident in product_schema.PRESET_IDS,
        })
    return rows


def _base_definition(ident: str) -> dict[str, Any]:
    shipped = product_load.shipped_definition(ident)
    if shipped:
        return shipped
    custom = product_load.user_definition(ident) or product_load.admin_definition(ident)
    if custom is None:
        fallback = product_load.shipped_definition(product_schema.DEFAULT_ID)
        return fallback or {"id": product_schema.DEFAULT_ID}
    extends = custom.get("extends") or product_schema.DEFAULT_ID
    parent = product_load.shipped_definition(str(extends))
    if parent is None:
        parent = product_load.shipped_definition(product_schema.DEFAULT_ID) or {
            "id": product_schema.DEFAULT_ID,
        }
    merged = product_schema.merge_definition(parent, custom)
    merged["id"] = ident
    return merged


def _apply_admin_features(defn: dict[str, Any]) -> None:
    defaults = dict(defn.get("defaults") or {})
    if not admin_policy.feature_enabled("thread_sharing"):
        defaults["sharing_emphasis"] = False
    defn["defaults"] = defaults
    defn["features"] = {
        "thread_sharing": admin_policy.feature_enabled("thread_sharing"),
        "browser_use": admin_policy.feature_enabled("browser_use"),
        "web_egress": admin_policy.feature_enabled("web_egress"),
    }
