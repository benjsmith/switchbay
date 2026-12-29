"""Apply a resolved product definition to tabs, desks, verbs and graph."""

from __future__ import annotations

from typing import Any

from . import product_schema

DESK_SLASH = {
    "curate": "curate",
    "projects": "work",
    "code": "code",
    "research": "research",
    "rca": "rca",
}


def hidden_tab_ids(defn: dict[str, Any]) -> set[str]:
    tabs = defn.get("tabs") if isinstance(defn.get("tabs"), dict) else {}
    hide = {str(t) for t in (tabs.get("hide") or [])}
    defaults = defn.get("defaults") if isinstance(defn.get("defaults"), dict) else {}
    if defaults.get("graph") is False:
        hide.add("graph")
    hide -= product_schema.NEVER_HIDE
    return hide


def shown_tab_ids(defn: dict[str, Any]) -> set[str] | None:
    tabs = defn.get("tabs") if isinstance(defn.get("tabs"), dict) else {}
    show = [str(t) for t in (tabs.get("show") or [])]
    if not show:
        return None
    hidden = hidden_tab_ids(defn)
    return {t for t in show if t not in hidden}


def filter_tabs(tabs: list[Any], defn: dict[str, Any]) -> list[Any]:
    hidden = hidden_tab_ids(defn)
    shown = shown_tab_ids(defn)
    out: list[Any] = []
    for tab in tabs:
        if not isinstance(tab, dict):
            continue
        tid = str(tab.get("id") or "")
        kind = str(tab.get("kind") or "")
        if tid in hidden or kind in hidden:
            continue
        source = str(tab.get("source") or "core")
        if shown is not None and source == "core" and tid not in shown and kind not in shown:
            if tid in product_schema.CORE_TAB_IDS or kind in {
                "graph", "markdown", "duckdb", "univer", "vega", "sketch",
                "library", "overview", "live-preview", "projects", "agents",
            }:
                continue
        out.append(tab)
    return out


def graph_visible(defn: dict[str, Any]) -> bool:
    defaults = defn.get("defaults") if isinstance(defn.get("defaults"), dict) else {}
    if defaults.get("graph") is False:
        return False
    return "graph" not in hidden_tab_ids(defn)


def hidden_desk_ids(defn: dict[str, Any]) -> set[str]:
    desks = defn.get("desks") if isinstance(defn.get("desks"), dict) else {}
    return {str(d) for d in (desks.get("hide") or [])}


def desk_order(defn: dict[str, Any]) -> list[str]:
    desks = defn.get("desks") if isinstance(defn.get("desks"), dict) else {}
    emphasize = [str(d) for d in (desks.get("emphasize") or [])]
    hidden = hidden_desk_ids(defn)
    ordered = [d for d in emphasize if d not in hidden]
    for desk_id in product_schema.DESK_IDS:
        if desk_id not in ordered and desk_id not in hidden:
            ordered.append(desk_id)
    return ordered


def hidden_slash_names(defn: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for desk_id in hidden_desk_ids(defn):
        slash = DESK_SLASH.get(desk_id)
        if slash:
            names.add(slash)
        names.add(desk_id)
    hidden_tabs = hidden_tab_ids(defn)
    if "live-preview" in hidden_tabs:
        names.update({"preview", "live-preview"})
    return names


def hidden_settings_groups(defn: dict[str, Any]) -> list[str]:
    settings = defn.get("settings") if isinstance(defn.get("settings"), dict) else {}
    hide = [str(g) for g in (settings.get("hide") or [])]
    return [g for g in hide if g not in product_schema.NEVER_HIDE and g != "models"]


def landing_tab_id(defn: dict[str, Any], tab_ids: list[str]) -> str | None:
    defaults = defn.get("defaults") if isinstance(defn.get("defaults"), dict) else {}
    want = defaults.get("landing_tab")
    if want and want in tab_ids:
        return str(want)
    if want == "live-preview" and "overview" in tab_ids:
        return "overview"
    return tab_ids[0] if tab_ids else None
