"""Validate a generated product glyph SVG."""

from __future__ import annotations

import re
from xml.etree import ElementTree

_SVG_RE = re.compile(r"<svg\b[\s\S]*?</svg>", re.I)
_FORBIDDEN = (
    "script", "foreignobject", "image", "iframe", "animate", "set",
    "handler", "listener",
)


class GlyphError(ValueError):
    """The model output is not a usable glyph."""


def extract_svg(text: str) -> str:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:svg)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    match = _SVG_RE.search(raw)
    if not match:
        raise GlyphError("the model did not return an SVG element")
    return match.group(0).strip()


def validate_glyph(text: str) -> str:
    svg = extract_svg(text)
    try:
        root = ElementTree.fromstring(svg)
    except ElementTree.ParseError as exc:
        raise GlyphError(f"SVG did not parse: {exc}") from exc
    tag = _local(root.tag)
    if tag != "svg":
        raise GlyphError("root element must be svg")
    view = (root.attrib.get("viewBox") or root.attrib.get("viewbox") or "").strip()
    if view.replace(",", " ") != "0 0 24 24":
        raise GlyphError("viewBox must be 0 0 24 24")
    _walk(root)
    return svg


def _walk(node: ElementTree.Element) -> None:
    name = _local(node.tag)
    if name in _FORBIDDEN:
        raise GlyphError(f"SVG must not contain {name}")
    for key, value in node.attrib.items():
        attr = _local(key).lower()
        val = str(value)
        if attr.startswith("on"):
            raise GlyphError("SVG must not contain event handlers")
        if "javascript:" in val.lower():
            raise GlyphError("SVG must not contain javascript")
        if attr in {"href", "xlink:href"}:
            raise GlyphError("SVG must not contain links")
        if attr == "fill" and val.lower() not in {"none", "currentcolor"}:
            raise GlyphError("SVG fills must be none or currentColor")
        if attr == "stroke" and val not in {
            "none", "currentColor", "currentcolor",
        }:
            raise GlyphError("SVG strokes must be currentColor")
    for child in list(node):
        _walk(child)


def _local(tag: str) -> str:
    if tag.startswith("{"):
        return tag.rsplit("}", 1)[-1].lower()
    return tag.lower()
