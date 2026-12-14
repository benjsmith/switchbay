"""find_wiki_pages: filter wiki pages by frontmatter field or labelled phrase."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from switchbay import tools

PERSON = (
    "---\ntitle: \"[ent] {name}\"\ntype: entity\nentity_class: person\n"
    "aliases: [{first}, {first}x]\nsources: [a.md, b.md]\n---\n\n"
    "[[{slug}|{name}]] is {role} at [[acme|Acme]]. Work mailbox {first}@acme.example. "
    "{label} United States, State of Delaware, {city}. Phone +1 (510) 000-0000.\n"
)


def write(root: Path, rel: str, text: str) -> None:
    p = root / "wiki" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def person(root: Path, name: str, city: str, label: str = "Office", role: str = "Analyst") -> None:
    slug = name.lower().replace(" ", "-")
    write(root, f"entities/{slug}.md", PERSON.format(
        name=name, first=name.split()[0], slug=slug, role=role, label=label, city=city,
    ))


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    person(tmp_path, "Ada Quill", "Wilmington")
    person(tmp_path, "Bo Marsh", "wilmington")
    person(tmp_path, "Cy Dunn", "Wilmington", label="Location")
    person(tmp_path, "Di Frost", "Dover")
    person(tmp_path, "Ed Gray", "Newark", role="Director of the Wilmington programme")
    write(tmp_path, "entities/acme.md",
          "---\ntitle: Acme\ntype: entity\nentity_class: organization\n---\n\nAcme has an office in Wilmington.\n")
    write(tmp_path, "facts/fact-ada-office.md",
          "---\ntitle: Ada office\ntype: fact\n---\n\nAda Quill office is Wilmington.\n")
    write(tmp_path, "concepts/attention.md",
          "---\ntitle: Attention\nkind: concept\nstatus: draft\ntags:\n  - nlp\n  - Transformers\n---\n\nBody about attention.\n")
    write(tmp_path, "concepts/no-frontmatter.md", "Plain page. Office Wilmington.\n")
    write(tmp_path, ".hidden/secret.md", "---\ntype: entity\n---\nOffice Wilmington\n")
    return tmp_path


def find(ws: Path, **payload: Any) -> dict[str, Any]:
    out = tools.execute("find_wiki_pages", ws, payload)
    assert isinstance(out, dict)
    return out


def names(out: dict[str, Any]) -> list[str]:
    return [Path(p["page"]).stem for p in out["pages"]]


def test_filters_on_a_frontmatter_field_and_a_labelled_phrase(ws: Path) -> None:
    out = find(ws, where={"entity_class": "person", "office": "Wilmington"})
    assert names(out) == ["ada-quill", "bo-marsh"]
    assert out["total"] == 2
    ada = out["pages"][0]
    assert ada["page"] == "wiki/entities/ada-quill.md"
    assert ada["title"] == "[ent] Ada Quill"
    assert ada["type"] == "entity"
    assert ada["matched"] == {
        "entity_class": "person",
        "office": "Office United States, State of Delaware, Wilmington",
    }


def test_the_result_starts_with_the_counts(ws: Path) -> None:
    out = find(ws, where={"office|location": "wilmington"})
    assert list(out)[:3] == ["total", "by_type", "scanned"]
    # three people, the organisation, the fact, and the page with no frontmatter
    assert out["total"] == 6
    assert out["by_type"] == {"entity": 4, "fact": 1, "untyped": 1}
    assert out["scanned"] == 9  # every page but the one in the hidden folder


def test_matching_ignores_case_and_accepts_part_of_a_value(ws: Path) -> None:
    assert names(find(ws, where={"TYPE": "ENT"}))[0] == "acme"
    assert find(ws, where={"entity_class": "PERS", "office": "wilm"})["total"] == 2
    assert find(ws, where={"office": "delaware, wilmington"})["total"] == 2


def test_alternative_field_names_find_pages_that_say_location(ws: Path) -> None:
    out = find(ws, where={"entity_class": "person", "office|location": "Wilmington"})
    assert names(out) == ["ada-quill", "bo-marsh", "cy-dunn"]
    assert out["pages"][2]["matched"]["office|location"].startswith("Location United States")
    assert find(ws, where={"entity_class": "person", "office": "Wilmington"})["total"] == 2


def test_a_value_elsewhere_in_the_sentence_or_page_is_not_the_property(ws: Path) -> None:
    # Ed Gray's role mentions Wilmington; his office is Newark.
    assert "ed-gray" not in names(find(ws, where={"entity_class": "person", "office": "Wilmington"}))
    # The same word found by text alone does match him.
    assert "ed-gray" in names(find(ws, where={"entity_class": "person"}, text="wilmington"))


def test_kind_stands_in_for_type_and_list_values_match_any_item(ws: Path) -> None:
    out = find(ws, where={"type": "concept", "tags": "transform"})
    assert names(out) == ["attention"]
    assert out["pages"][0]["type"] == "concept"
    assert out["pages"][0]["matched"]["tags"] == "nlp, Transformers"
    assert find(ws, where={"aliases": "Adaq"})["total"] == 0
    assert find(ws, where={"aliases": "Adax"})["total"] == 1  # the second alias


def test_text_needs_every_word_and_returns_a_snippet(ws: Path) -> None:
    out = find(ws, text="programme DIRECTOR")
    assert names(out) == ["ed-gray"]
    assert "Director of the Wilmington programme" in out["pages"][0]["snippet"]
    assert find(ws, text="programme zebra")["total"] == 0


def test_path_prefix_limits_the_search(ws: Path) -> None:
    out = find(ws, path_prefix="wiki/facts", text="office")
    assert names(out) == ["fact-ada-office"]
    assert out["scanned"] == 1
    assert find(ws, path_prefix="nowhere", text="office")["total"] == 0


def test_pages_come_back_in_batches_with_the_whole_count(ws: Path) -> None:
    first = find(ws, where={"type": "entity"}, limit=2)
    assert (first["total"], first["count"], first["offset"], first["next_offset"]) == (6, 2, 0, 2)
    seen = names(first)
    nxt = first["next_offset"]
    while nxt is not None:
        more = find(ws, where={"type": "entity"}, limit=2, offset=nxt)
        assert more["total"] == 6
        seen += names(more)
        nxt = more["next_offset"]
    assert len(seen) == len(set(seen)) == 6


def test_a_where_sent_as_json_text_is_read(ws: Path) -> None:
    out = find(ws, where=json.dumps({"office": "Dover"}))
    assert names(out) == ["di-frost"]


@pytest.mark.parametrize("payload", [
    {},
    {"where": {}},
    {"where": "not json"},
    {"where": ["office"]},
    {"where": {"office": ""}},
])
def test_a_call_with_no_usable_filter_is_refused_with_a_hint(ws: Path, payload: dict[str, Any]) -> None:
    out = find(ws, **payload)
    assert "error" in out and "pages" not in out


def test_a_missing_wiki_finds_nothing(tmp_path: Path) -> None:
    out = find(tmp_path, text="anything")
    assert out["total"] == 0 and out["scanned"] == 0 and out["pages"] == []


def test_a_default_batch_fits_in_the_twelve_thousand_characters_pi_keeps(tmp_path: Path) -> None:
    for i in range(80):
        person(tmp_path, f"Person{i:02d} Surname", "Wilmington", role="Department Manager, Operations")
    out = find(tmp_path, where={"entity_class": "person", "office": "Wilmington"})
    assert out["total"] == 80 and out["count"] == 25
    assert len(json.dumps(out, indent=2)) < 12_000
    biggest = find(tmp_path, where={"entity_class": "person", "office": "Wilmington"}, limit=500)
    assert biggest["count"] == 50
