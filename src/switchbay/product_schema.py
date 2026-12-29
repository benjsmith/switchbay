"""Parse and merge product definition documents.

A definition names which tabs, desks, Settings groups and defaults a
workspace sees. Unknown keys are ignored. Chat, the rail, Settings and
the model picker cannot be hidden.
"""

from __future__ import annotations

import logging
import re
from typing import Any

log = logging.getLogger(__name__)

PRESET_IDS = ("full", "science", "coding", "engineering", "helper")
DEFAULT_ID = "full"
SCOPES = frozenset({"workspace", "global"})

CORE_TAB_IDS = (
    "graph", "editor", "table", "spreadsheet", "plot", "sketch",
    "library", "overview", "live-preview", "projects", "agents",
)
DESK_IDS = ("auto", "curate", "projects", "code", "deck", "research", "rca")
SETTINGS_GROUPS = ("models", "voice", "agents", "workspace", "sharing")
NEVER_HIDE = frozenset({"chat", "rail", "settings", "model-picker", "models"})

_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,47}$")
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_KNOWN_TOP = frozenset({
    "id", "display_name", "extends", "color", "glyph", "tabs", "desks",
    "settings", "defaults", "zen_surfaces", "curator_guidance", "ontology",
    "scope", "overrides", "definition",
})
_TAB_KEYS = frozenset({"show", "hide"})
_DESK_KEYS = frozenset({"emphasize", "hide"})
_SETTINGS_KEYS = frozenset({"hide"})
_DEFAULT_KEYS = frozenset({
    "ui_mode", "ui_mode_lock", "wiki", "graph", "landing_tab",
    "sharing_emphasis",
})
_COLOR_KEYS = frozenset({"light", "dark"})


def valid_id(raw: Any) -> str | None:
    text = str(raw or "").strip().lower()
    if _ID_RE.match(text):
        return text
    return None


def slug_from_name(name: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    if not text:
        text = "profile"
    if text[0].isdigit():
        text = "p-" + text
    return text[:48]


def parse_definition(raw: Any, *, source: str) -> dict[str, Any]:
    """Return a cleaned definition dict. Unusable input raises ValueError."""
    if not isinstance(raw, dict):
        raise ValueError(f"{source}: definition must be an object")
    unknown = sorted(set(raw) - _KNOWN_TOP)
    if unknown:
        log.info("product definition %s: ignored keys %s", source, unknown)
    ident = valid_id(raw.get("id"))
    if ident is None:
        raise ValueError(f"{source}: id is required")
    out: dict[str, Any] = {"id": ident}
    name = raw.get("display_name")
    if isinstance(name, str) and name.strip():
        out["display_name"] = name.strip()
    extends = valid_id(raw.get("extends")) if raw.get("extends") else None
    if raw.get("extends") and extends is None:
        log.info("product definition %s: ignored extends", source)
    elif extends:
        out["extends"] = extends
    color = _parse_color(raw.get("color"), source)
    if color:
        out["color"] = color
    glyph = raw.get("glyph")
    if isinstance(glyph, str) and glyph.strip():
        out["glyph"] = glyph.strip()
    tabs = _parse_named_lists(raw.get("tabs"), _TAB_KEYS, source, "tabs")
    if tabs:
        out["tabs"] = _drop_never_hide_tabs(tabs)
    desks = _parse_named_lists(raw.get("desks"), _DESK_KEYS, source, "desks")
    if desks:
        out["desks"] = desks
    settings = _parse_named_lists(
        raw.get("settings"), _SETTINGS_KEYS, source, "settings",
    )
    if settings:
        out["settings"] = _drop_never_hide_settings(settings)
    defaults = _parse_defaults(raw.get("defaults"), source)
    if defaults:
        out["defaults"] = defaults
    if "zen_surfaces" in raw:
        out["zen_surfaces"] = _parse_zen_surfaces(raw.get("zen_surfaces"), source)
    guidance = raw.get("curator_guidance")
    if isinstance(guidance, str):
        out["curator_guidance"] = guidance
    ontology = raw.get("ontology")
    if ontology in ("default", "rich"):
        out["ontology"] = ontology
    return out


def merge_definition(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Later overlay wins. Nested maps merge; lists replace."""
    out = dict(base)
    for key, value in overlay.items():
        if key in {"tabs", "desks", "settings", "defaults", "color"}:
            current = out.get(key)
            if isinstance(current, dict) and isinstance(value, dict):
                merged = dict(current)
                merged.update(value)
                out[key] = merged
                continue
        if key == "id":
            continue
        out[key] = value
    if "tabs" in out and isinstance(out["tabs"], dict):
        out["tabs"] = _drop_never_hide_tabs(out["tabs"])
    if "settings" in out and isinstance(out["settings"], dict):
        out["settings"] = _drop_never_hide_settings(out["settings"])
    return out


def fill_defaults(defn: dict[str, Any]) -> dict[str, Any]:
    """Ensure every resolved definition has the keys the UI reads."""
    out = dict(defn)
    out.setdefault("display_name", out.get("id") or DEFAULT_ID)
    out.setdefault("color", {"light": "#2f9874", "dark": "#6be8b3"})
    out.setdefault("glyph", f"{out.get('id') or DEFAULT_ID}.svg")
    tabs = dict(out.get("tabs") or {})
    tabs.setdefault("show", list(CORE_TAB_IDS))
    tabs.setdefault("hide", [])
    out["tabs"] = _drop_never_hide_tabs(tabs)
    desks = dict(out.get("desks") or {})
    desks.setdefault("emphasize", [])
    desks.setdefault("hide", [])
    out["desks"] = desks
    settings = dict(out.get("settings") or {})
    settings.setdefault("hide", [])
    out["settings"] = _drop_never_hide_settings(settings)
    defaults = dict(out.get("defaults") or {})
    defaults.setdefault("ui_mode", "power")
    defaults.setdefault("ui_mode_lock", False)
    defaults.setdefault("wiki", None)
    defaults.setdefault("graph", True)
    defaults.setdefault("landing_tab", None)
    defaults.setdefault("sharing_emphasis", False)
    out["defaults"] = defaults
    out.setdefault("zen_surfaces", None)
    out.setdefault("curator_guidance", "")
    out.setdefault("ontology", "default")
    return out


def _parse_color(raw: Any, source: str) -> dict[str, str] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        log.info("product definition %s: ignored color", source)
        return None
    unknown = sorted(set(raw) - _COLOR_KEYS)
    if unknown:
        log.info("product definition %s: ignored color keys %s", source, unknown)
    out: dict[str, str] = {}
    for key in ("light", "dark"):
        val = raw.get(key)
        if val is None:
            continue
        text = str(val).strip()
        if _COLOR_RE.match(text):
            out[key] = text.lower()
        else:
            log.info("product definition %s: ignored color.%s", source, key)
    return out or None


def _parse_named_lists(
    raw: Any, allowed: frozenset[str], source: str, label: str,
) -> dict[str, list[str]] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        log.info("product definition %s: ignored %s", source, label)
        return None
    unknown = sorted(set(raw) - allowed)
    if unknown:
        log.info("product definition %s: ignored %s keys %s", source, label, unknown)
    out: dict[str, list[str]] = {}
    for key in allowed:
        if key not in raw:
            continue
        out[key] = _string_list(raw.get(key), source, f"{label}.{key}")
    return out or None


def _parse_defaults(raw: Any, source: str) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        log.info("product definition %s: ignored defaults", source)
        return None
    unknown = sorted(set(raw) - _DEFAULT_KEYS)
    if unknown:
        log.info("product definition %s: ignored defaults keys %s", source, unknown)
    out: dict[str, Any] = {}
    mode = raw.get("ui_mode")
    if mode in ("power", "zen"):
        out["ui_mode"] = mode
    elif mode is not None:
        log.info("product definition %s: ignored defaults.ui_mode", source)
    if "ui_mode_lock" in raw:
        out["ui_mode_lock"] = bool(raw.get("ui_mode_lock"))
    if "wiki" in raw:
        wiki = raw.get("wiki")
        out["wiki"] = None if wiki is None else bool(wiki)
    if "graph" in raw:
        out["graph"] = bool(raw.get("graph"))
    if "landing_tab" in raw:
        landing = raw.get("landing_tab")
        out["landing_tab"] = None if landing in (None, "") else str(landing).strip()
    if "sharing_emphasis" in raw:
        out["sharing_emphasis"] = bool(raw.get("sharing_emphasis"))
    return out or None


def _parse_zen_surfaces(raw: Any, source: str) -> list[str] | None:
    if raw is None:
        return None
    return _string_list(raw, source, "zen_surfaces")


def _string_list(raw: Any, source: str, label: str) -> list[str]:
    if not isinstance(raw, list):
        log.info("product definition %s: ignored %s", source, label)
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        text = str(item or "").strip().lower()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def _drop_never_hide_tabs(tabs: dict[str, Any]) -> dict[str, Any]:
    hide = [t for t in tabs.get("hide") or [] if t not in NEVER_HIDE]
    show = [t for t in tabs.get("show") or [] if t not in NEVER_HIDE]
    return {**tabs, "hide": hide, "show": show}


def _drop_never_hide_settings(settings: dict[str, Any]) -> dict[str, Any]:
    hide = [
        g for g in settings.get("hide") or []
        if g not in NEVER_HIDE and g != "models"
    ]
    return {**settings, "hide": hide}
