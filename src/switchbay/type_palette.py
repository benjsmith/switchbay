"""Stable light and dark colours for extra meta-ontology node types."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import meta_ontology, product_files, statedir

RESERVED_TYPES = frozenset({
    "project", "projects", "analysis", "analyses", "concept", "concepts",
    "entity", "entities", "evidence", "fact", "facts", "figure", "figures",
    "table", "tables", "source", "sources", "note", "notes", "todo",
    "todo-list", "procedure", "procedures", "execution", "executions",
    "hypothesis", "hypotheses", "unclassified", "assumption", "assumptions",
})

LIGHT_LIGHTNESS = 0.38
DARK_LIGHTNESS = 0.62
SATURATION = 0.58
HUE_STEP = 29


def palette_path(workspace: Path) -> Path:
    return statedir.workspace_state_dir(workspace) / "config" / "type-palette.json"


def theme_pair(hue: int) -> dict[str, str]:
    return {
        "light": meta_ontology._hsl_hex(hue, SATURATION, LIGHT_LIGHTNESS),
        "dark": meta_ontology._hsl_hex(hue, SATURATION, DARK_LIGHTNESS),
    }


def assign_palette(
    ontology: meta_ontology.MetaOntology,
    workspace: Path | None = None,
) -> dict[str, dict[str, str]]:
    """Type name → {light, dark}. Reserved types keep their declared colour."""
    stored = _load_stored(workspace) if workspace is not None else {}
    reserved_hex = set(meta_ontology._RESERVED_COLORS)
    assigned: dict[str, dict[str, str]] = {}
    used_hues: set[int] = set()

    extras: list[meta_ontology.NodeTerm] = []
    for node in ontology.nodes:
        if node.color:
            pair = {"light": node.color, "dark": node.color}
            assigned[node.type] = pair
            if node.folder:
                assigned[node.folder] = pair
            reserved_hex.add(node.color.lower())
            continue
        if node.type in RESERVED_TYPES:
            continue
        extras.append(node)

    extras.sort(key=lambda n: n.type)
    for node in extras:
        kept = stored.get(node.type)
        if _valid_pair(kept):
            assigned[node.type] = kept
            if node.folder:
                assigned[node.folder] = kept
            used_hues.add(_hue_of(kept["light"]))
            reserved_hex.add(kept["light"].lower())
            reserved_hex.add(kept["dark"].lower())

    for node in extras:
        if node.type in assigned:
            continue
        hue = meta_ontology._fnv1a(node.type) % 360
        pair = theme_pair(hue)
        for _ in range(24):
            if (
                pair["light"] not in reserved_hex
                and pair["dark"] not in reserved_hex
                and hue not in used_hues
            ):
                break
            hue = (hue + HUE_STEP) % 360
            pair = theme_pair(hue)
        assigned[node.type] = pair
        if node.folder:
            assigned[node.folder] = pair
        used_hues.add(hue)
        reserved_hex.add(pair["light"])
        reserved_hex.add(pair["dark"])

    if workspace is not None:
        _store(workspace, {
            key: value for key, value in assigned.items()
            if key not in RESERVED_TYPES
        })
    return assigned


def apply_theme_palette(
    data: dict[str, Any],
    ontology: meta_ontology.MetaOntology,
    workspace: Path | None = None,
) -> None:
    palette = data.get("palette")
    if not isinstance(palette, dict):
        palette = {}
        data["palette"] = palette
    assigned = assign_palette(ontology, workspace)
    light: dict[str, str] = {}
    dark: dict[str, str] = {}
    for node in ontology.nodes:
        if node.color:
            light[node.type] = node.color
            dark[node.type] = node.color
            if node.folder:
                light[node.folder] = node.color
                dark[node.folder] = node.color
            palette[node.type] = node.color
            if node.folder:
                palette[node.folder] = node.color
            continue
        pair = assigned.get(node.type)
        if pair:
            light[node.type] = pair["light"]
            dark[node.type] = pair["dark"]
            fallback = meta_ontology.deterministic_color(node.type)
            palette.setdefault(node.type, fallback)
            if node.folder:
                light[node.folder] = pair["light"]
                dark[node.folder] = pair["dark"]
                palette.setdefault(node.folder, fallback)
            continue
        existing = palette.get(node.type)
        if isinstance(existing, str) and existing:
            light[node.type] = existing
            dark[node.type] = existing
        else:
            fallback = meta_ontology.deterministic_color(node.type)
            palette[node.type] = fallback
            light[node.type] = fallback
            dark[node.type] = fallback
    data["paletteLight"] = light
    data["paletteDark"] = dark


def _load_stored(workspace: Path | None) -> dict[str, dict[str, str]]:
    if workspace is None:
        return {}
    raw = product_files.read_json(palette_path(workspace))
    if not raw:
        return {}
    out: dict[str, dict[str, str]] = {}
    for key, value in raw.items():
        if _valid_pair(value):
            out[str(key)] = {"light": value["light"], "dark": value["dark"]}
    return out


def _store(workspace: Path, assigned: dict[str, dict[str, str]]) -> None:
    extras = {
        key: value for key, value in assigned.items()
        if _valid_pair(value)
    }
    path = palette_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    product_files.write_json(path, extras)


def _valid_pair(raw: Any) -> bool:
    return (
        isinstance(raw, dict)
        and isinstance(raw.get("light"), str)
        and isinstance(raw.get("dark"), str)
        and raw["light"].startswith("#")
        and raw["dark"].startswith("#")
    )


def _hue_of(hex_color: str) -> int:
    text = hex_color.lstrip("#")
    if len(text) != 6:
        return 0
    r = int(text[0:2], 16) / 255
    g = int(text[2:4], 16) / 255
    b = int(text[4:6], 16) / 255
    mx, mn = max(r, g, b), min(r, g, b)
    delta = mx - mn
    if delta == 0:
        return 0
    if mx == r:
        hue = ((g - b) / delta) % 6
    elif mx == g:
        hue = (b - r) / delta + 2
    else:
        hue = (r - g) / delta + 4
    return int(round(hue * 60)) % 360
