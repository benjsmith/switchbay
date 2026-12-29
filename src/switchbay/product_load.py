"""Load shipped presets, user overlays, and custom definitions."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from . import admin_policy, glyph_svg as glyph_svg_mod, product_files, product_schema

log = logging.getLogger(__name__)


def shipped_definition(ident: str) -> dict[str, Any] | None:
    path = product_files.shipped_dir() / f"{ident}.json"
    raw = product_files.read_json(path)
    if raw is None:
        return None
    try:
        parsed = product_schema.parse_definition(raw, source=str(path))
    except ValueError as exc:
        log.warning("%s", exc)
        return None
    parsed["id"] = ident
    return parsed


def user_definition(ident: str) -> dict[str, Any] | None:
    path = product_files.user_products_dir() / f"{ident}.json"
    raw = product_files.read_json(path)
    if raw is None:
        return None
    try:
        parsed = product_schema.parse_definition(raw, source=str(path))
    except ValueError as exc:
        log.warning("%s", exc)
        return None
    parsed["id"] = ident
    return parsed


def admin_definition(ident: str) -> dict[str, Any] | None:
    folder = _admin_products_dir()
    if folder is None:
        return None
    path = folder / f"{ident}.json"
    raw = product_files.read_json(path)
    if raw is None:
        return None
    try:
        parsed = product_schema.parse_definition(raw, source=str(path))
    except ValueError as exc:
        log.warning("%s", exc)
        return None
    parsed["id"] = ident
    return parsed


def list_custom_ids() -> list[str]:
    ids: list[str] = []
    seen: set[str] = set(product_schema.PRESET_IDS)
    for folder in (_admin_products_dir(), product_files.user_products_dir()):
        if folder is None or not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            ident = product_schema.valid_id(path.stem)
            if ident is None or ident in seen:
                continue
            seen.add(ident)
            ids.append(ident)
    return ids


def list_available_ids() -> list[str]:
    allow = admin_allow()
    ids = list(product_schema.PRESET_IDS) + list_custom_ids()
    if allow is None:
        return ids
    allowed = set(allow)
    return [ident for ident in ids if ident in allowed]


def admin_product_block() -> dict[str, Any]:
    raw = admin_policy.load().get("product")
    return raw if isinstance(raw, dict) else {}


def admin_lock() -> bool:
    return bool(admin_product_block().get("lock"))


def admin_locked_id() -> str | None:
    block = admin_product_block()
    if not block.get("lock"):
        return None
    ident = product_schema.valid_id(block.get("definition"))
    if ident and ident in list_available_ids():
        return ident
    allow = admin_allow()
    if allow:
        return allow[0]
    return product_schema.DEFAULT_ID


def admin_allow() -> list[str] | None:
    raw = admin_product_block().get("allow")
    if raw is None:
        return None
    if not isinstance(raw, list):
        return None
    out: list[str] = []
    for item in raw:
        ident = product_schema.valid_id(item)
        if ident and ident not in out:
            out.append(ident)
    return out


def glyph_svg(ident: str, glyph_name: str | None = None) -> str | None:
    name = (glyph_name or f"{ident}.svg").strip()
    if "/" in name or "\\" in name or name.startswith("."):
        name = f"{ident}.svg"
    candidates = [
        product_files.user_products_dir() / name,
        product_files.user_products_dir() / f"{ident}.svg",
    ]
    admin_dir = _admin_products_dir()
    if admin_dir is not None:
        candidates.extend([admin_dir / name, admin_dir / f"{ident}.svg"])
    shipped = product_files.shipped_dir()
    candidates.extend([shipped / name, shipped / f"{ident}.svg", shipped / "full.svg"])
    seen: set[Path] = set()
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        text = product_files.read_text(path)
        if not text:
            continue
        try:
            return glyph_svg_mod.validate_glyph(text)
        except glyph_svg_mod.GlyphError as exc:
            log.warning("glyph %s rejected: %s", path, exc)
    fallback = product_files.read_text(shipped / "full.svg")
    if fallback:
        try:
            return glyph_svg_mod.validate_glyph(fallback)
        except glyph_svg_mod.GlyphError as exc:
            log.warning("shipped full glyph rejected: %s", exc)
    return None


def _admin_products_dir() -> Path | None:
    source = admin_policy.load().get("source")
    if not source:
        return None
    folder = Path(str(source)).expanduser().resolve().parent / "products"
    return folder if folder.is_dir() else None
