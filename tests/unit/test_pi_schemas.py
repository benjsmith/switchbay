"""Pi pack tool schemas come from the registry, and what Pi sends is accepted.

These tests replay, offline, the calls a Pi plot, deck or listing node makes:
arguments written to the schema the pack publishes, run through the same
tool server Pi uses.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from switchbay import pi_schemas, pi_tool_server, tools

SCHEMAS = json.loads(pi_schemas.SCHEMA_FILE.read_text(encoding="utf-8"))
TYPES: dict[str, type | tuple[type, ...]] = {
    "string": str, "integer": int, "number": (int, float), "boolean": bool,
    "array": list, "object": dict,
}


def violations(schema: dict[str, Any], value: Any, path: str = "$") -> list[str]:
    """The parts of JSON Schema the shared tools use: type, required,
    properties, additionalProperties, items, enum. Enough to check a call
    against the schema Pi is shown, with no extra dependency."""
    kind = schema.get("type")
    if kind and (not isinstance(value, TYPES[kind]) or (kind == "integer" and isinstance(value, bool))):
        return [f"{path}: expected {kind}"]
    found: list[str] = []
    if "enum" in schema and value not in schema["enum"]:
        found.append(f"{path}: {value!r} not in enum")
    if isinstance(value, dict):
        found += [f"{path}.{k}: required" for k in schema.get("required", []) if k not in value]
        known = schema.get("properties", {})
        for key, sub in known.items():
            if key in value:
                found += violations(sub, value[key], f"{path}.{key}")
        extra = schema.get("additionalProperties")
        if isinstance(extra, dict):
            for key in value.keys() - known.keys():
                found += violations(extra, value[key], f"{path}.{key}")
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            found += violations(schema["items"], item, f"{path}[{i}]")
    return found


def run_calls(ws: Path, calls: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    lines = "".join(
        json.dumps({"id": str(i), "tool": name, "input": args}) + "\n"
        for i, (name, args) in enumerate(calls, 1)
    )
    out = io.StringIO()
    pi_tool_server.serve(io.StringIO(lines), out, ws, None)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def make_wiki(root: Path) -> Path:
    pages = {
        "entities/mixtral.md": "entity",
        "entities/mistral-7b.md": "entity",
        "concepts/mixture-of-experts.md": "concept",
        "concepts/attention.md": "concept",
        "analyses/open-models.md": "analysis",
    }
    for rel, kind in pages.items():
        page = root / "wiki" / rel
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(
            f"---\ntitle: {page.stem}\ntype: {kind}\n---\n\n# {page.stem}\n\nText about {page.stem}.\n",
            encoding="utf-8",
        )
    return root


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(tools, "_daemon_json", lambda *a, **k: {"ok": False, "error": "no daemon"})
    monkeypatch.setenv("SWITCHBAY_STATE_DIR", str(tmp_path / "state"))
    return make_wiki(tmp_path / "ws")


def test_schema_file_matches_the_tool_registry():
    assert pi_schemas.render() == pi_schemas.SCHEMA_FILE.read_text(encoding="utf-8"), (
        "run: python -m switchbay.pi_schemas --write"
    )


def test_property_search_is_one_of_the_shared_tools():
    assert "find_wiki_pages" in pi_schemas.SHARED_TOOLS
    assert "find_wiki_pages" in SCHEMAS


def test_every_shared_tool_is_a_registered_tool():
    assert set(SCHEMAS) == set(pi_schemas.SHARED_TOOLS)
    assert set(SCHEMAS) <= set(tools.REGISTRY)


def test_the_slide_schema_can_express_what_a_slideshow_requires():
    slide = SCHEMAS["create_slideshow"]["parameters"]["properties"]["slides"]["items"]["properties"]
    for field in ("quote", "stats", "chart", "cards", "table", "wiki_table", "steps", "left", "right"):
        assert field in slide


PLOT_SPEC = {
    "title": "Pages by type",
    "description": "Wiki pages per page type.",
    "data": {"values": [{"type": "entity", "pages": 2}, {"type": "concept", "pages": 2}, {"type": "analysis", "pages": 1}]},
    "mark": "bar",
    "encoding": {"x": {"field": "type", "type": "nominal"}, "y": {"field": "pages", "type": "quantitative"}},
}


def plot_files(ws: Path) -> list[dict[str, Any]]:
    folder = ws / ".workbench" / "plots"  # the layout plots.py documents
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]


def test_a_plot_call_written_to_the_schema_is_saved_with_its_name(ws: Path):
    call = {"name": "Pages by type", "spec": PLOT_SPEC}
    assert violations(SCHEMAS["save_plot"]["parameters"], call) == []
    (reply,) = run_calls(ws, [("save_plot", call)])
    assert reply["outcome"] == "ok" and reply["result"]["ok"] is True
    assert reply["result"]["name"] == "Pages by type"
    (saved,) = plot_files(ws)
    assert saved["name"] == "Pages by type"
    assert saved["spec"]["data"]["values"] == PLOT_SPEC["data"]["values"]


def test_the_plot_schema_refuses_a_spec_given_as_a_string():
    call = {"name": "Pages by type", "spec": json.dumps(PLOT_SPEC)}
    assert violations(SCHEMAS["save_plot"]["parameters"], call) == ["$.spec: expected object"]


def test_a_plot_with_a_json_string_spec_is_still_read(ws: Path):
    (reply,) = run_calls(ws, [("save_plot", {"name": "From text", "spec": json.dumps(PLOT_SPEC)})])
    assert reply["result"]["ok"] is True
    assert plot_files(ws)[0]["name"] == "From text"


def test_a_plot_sent_with_title_instead_of_name_is_not_untitled(ws: Path):
    (reply,) = run_calls(ws, [("save_plot", {"title": "Sent as title", "spec": PLOT_SPEC})])
    assert reply["result"]["name"] == "Sent as title"


def test_a_plot_with_only_a_spec_title_takes_its_name_from_the_spec(ws: Path):
    (reply,) = run_calls(ws, [("save_plot", {"spec": PLOT_SPEC})])
    assert reply["result"]["name"] == "Pages by type"


def test_a_spec_that_is_not_json_is_refused(ws: Path):
    (reply,) = run_calls(ws, [("save_plot", {"name": "x", "spec": "not json"})])
    assert reply["outcome"] == "tool_error"
    assert reply["result"]["error"] == "spec must be a JSON object"
    assert plot_files(ws) == []


def deck_slides() -> list[dict[str, Any]]:
    return [
        {"heading": "Sparse routing", "layout": "title", "lede": "Mixtral sends each token to 2 of 8 experts."},
        {"heading": "One sentence from the paper", "layout": "quote", "quote": "Each token sees two experts.",
         "attr": "Mixtral paper", "cite": "wiki/entities/mixtral.md"},
        {"heading": "Parameters", "layout": "stats", "cite": "wiki/entities/mixtral.md",
         "stats": [{"value": "47B", "label": "total"}, {"value": "13B", "label": "active"}]},
        {"heading": "Compared", "layout": "chart", "cite": "wiki/entities/mistral-7b.md",
         "chart": [{"label": "Mistral 7B", "value": 7, "unit": "B"}, {"label": "Mixtral", "value": 47, "unit": "B"}]},
        {"heading": "Ideas", "layout": "cards", "cite": "wiki/concepts/mixture-of-experts.md",
         "cards": [{"title": "Router", "body": "Picks experts."}, {"title": "Experts", "body": "Feed-forward blocks."}]},
        {"heading": "Takeaway", "layout": "close", "lede": "Sparse models buy capacity without paying for it per token."},
    ]


def test_a_deck_with_every_visual_kind_is_accepted(ws: Path):
    call = {"title": "Sparse routing", "slides": deck_slides()}
    assert violations(SCHEMAS["create_slideshow"]["parameters"], call) == []
    (reply,) = run_calls(ws, [("create_slideshow", call)])
    assert reply["outcome"] == "ok", reply
    assert reply["result"]["ok"] is True and reply["result"]["n_slides"] == 6
    page = ws / reply["result"]["path"] / "index.html"
    assert page.is_file()
    assert "wiki/entities/mixtral.md" in page.read_text(encoding="utf-8")


def test_a_deck_of_bullets_only_is_refused_and_writes_nothing(ws: Path):
    slides = [{"heading": f"Point {i}", "bullets": ["a", "b"]} for i in range(6)]
    (reply,) = run_calls(ws, [("create_slideshow", {"title": "Plain", "slides": slides})])
    assert reply["result"]["ok"] is False
    assert not (ws / "slideshows").exists()


def test_a_slide_with_an_unknown_layout_fails_the_schema_check():
    call = {"title": "x", "slides": [{"heading": "h", "layout": "gallery"}]}
    assert violations(SCHEMAS["create_slideshow"]["parameters"], call) == [
        "$.slides[0].layout: 'gallery' not in enum"
    ]


def test_listing_without_a_type_puts_the_counts_before_the_pages(ws: Path):
    call = {"limit": 2}
    assert violations(SCHEMAS["list_wiki_pages"]["parameters"], call) == []
    (reply,) = run_calls(ws, [("list_wiki_pages", call)])
    result = reply["result"]
    assert list(result)[:2] == ["total", "by_type"]
    assert list(result)[-1] == "pages"
    assert result["by_type"] == {"analysis": 1, "concept": 2, "entity": 2}
    assert result["total"] == 5 and result["count"] == 2 and result["next_offset"] == 2


def test_the_counts_survive_a_result_cut_to_twelve_thousand_characters(tmp_path: Path):
    root = tmp_path / "ws" / "wiki" / "sources"
    root.mkdir(parents=True)
    for i in range(200):
        (root / f"a-long-source-title-number-{i:04d}-{'x' * 60}.md").write_text(
            f"---\ntitle: Source {i}\ntype: source\n---\n\nBody.\n", encoding="utf-8"
        )
    (reply,) = run_calls(tmp_path / "ws", [("list_wiki_pages", {})])
    text = json.dumps(reply["result"])
    assert len(text) > 12000
    assert '"by_type": {"source": 200}' in text[:12000]


def person_wiki(root: Path) -> Path:
    for name, city, label in [
        ("Ada Quill", "Wilmington", "Office"),
        ("Cy Dunn", "Wilmington", "Location"),
        ("Di Frost", "Dover", "Office"),
    ]:
        page = root / "wiki" / "entities" / f"{name.lower().replace(' ', '-')}.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(
            f"---\ntitle: \"[ent] {name}\"\ntype: entity\nentity_class: person\n---\n\n"
            f"{name} is an analyst. {label} United States, State of Delaware, {city}.\n",
            encoding="utf-8",
        )
    return root


def test_property_search_called_to_the_schema_returns_counts_then_pages(tmp_path: Path):
    ws = person_wiki(tmp_path / "ws")
    call = {"where": {"entity_class": "person", "office|location": "wilmington"}, "limit": 10}
    assert violations(SCHEMAS["find_wiki_pages"]["parameters"], call) == []
    (reply,) = run_calls(ws, [("find_wiki_pages", call)])
    assert reply["outcome"] == "ok", reply
    result = reply["result"]
    assert list(result)[:2] == ["total", "by_type"] and list(result)[-1] == "pages"
    assert result["total"] == 2
    assert [p["title"] for p in result["pages"]] == ["[ent] Ada Quill", "[ent] Cy Dunn"]


def test_the_property_search_schema_rejects_a_filter_value_that_is_not_text():
    call = {"where": {"office": 7}}
    assert violations(SCHEMAS["find_wiki_pages"]["parameters"], call) == ["$.where.office: expected string"]
    assert violations(SCHEMAS["find_wiki_pages"]["parameters"], {"where": "office=Wilmington"}) == [
        "$.where: expected object"
    ]


def test_the_property_search_description_names_the_fields_and_the_counts():
    schema = SCHEMAS["find_wiki_pages"]
    assert "total" in schema["description"] and "next_offset" in schema["description"]
    assert set(schema["parameters"]["properties"]) == {"where", "text", "path_prefix", "offset", "limit"}
    assert "required" not in schema["parameters"]


def test_a_slide_cite_is_described_as_a_wiki_relative_slug():
    cite = SCHEMAS["create_slideshow"]["parameters"]["properties"]["slides"]["items"]["properties"]["cite"]
    assert "wiki-relative slug" in cite["description"]
    assert "concepts/x" in cite["description"]
