"""A curator node that answers a question is offered find_wiki_pages; a CURATE wave is not."""

from __future__ import annotations

from switchbay.agents.orchestration import CURATE_SYNTH_TOOLS
from switchbay.kernel.packages import (
    CURATOR_CORE_TOOLS,
    CURATOR_ID,
    CURATOR_TOOLS,
    get_package,
    is_curator_question,
    package_tool_names,
)

QA_TOOLS = ["search_wiki", "find_wiki_pages", "read_wiki_page", "list_wiki_pages", "ce_query", "ce_graph_retrieve"]


def test_a_question_answering_curator_node_is_offered_the_property_search() -> None:
    names = package_tool_names(CURATOR_ID, QA_TOOLS)
    assert "find_wiki_pages" in names
    assert names.count("find_wiki_pages") == 1
    for tool in ("search_wiki", "read_wiki_page", "list_wiki_pages", "ce_query", "ce_graph_retrieve"):
        assert tool in names


def test_a_question_answering_node_gets_it_even_when_its_list_does_not_name_it() -> None:
    names = package_tool_names(CURATOR_ID, ["search_wiki", "read_wiki_page"])
    assert "find_wiki_pages" in names


def test_the_offer_survives_a_second_pass_over_the_resolved_list() -> None:
    once = package_tool_names(CURATOR_ID, QA_TOOLS)
    assert package_tool_names(CURATOR_ID, once) == once


def test_a_curate_wave_sees_the_same_tools_as_before() -> None:
    assert package_tool_names(CURATOR_ID, None) == list(CURATOR_TOOLS)
    assert package_tool_names(CURATOR_ID, []) == list(CURATOR_TOOLS)
    assert "find_wiki_pages" not in package_tool_names(CURATOR_ID, None)
    wave = package_tool_names(CURATOR_ID, list(CURATE_SYNTH_TOOLS))
    assert "find_wiki_pages" not in wave
    assert not is_curator_question(CURATOR_ID, list(CURATE_SYNTH_TOOLS))
    for tool in ("ce_wave_prime", "ce_score_diff", "ce_wiki_commit", "propose_wiki_page"):
        assert "find_wiki_pages" not in package_tool_names(CURATOR_ID, ["search_wiki", tool])


def test_the_curator_package_lists_do_not_change() -> None:
    pkg = get_package(CURATOR_ID)
    assert pkg is not None
    assert "find_wiki_pages" not in pkg.tools
    assert "find_wiki_pages" not in pkg.core_tools
    assert tuple(pkg.core_tools) == CURATOR_CORE_TOOLS


def test_other_packages_are_not_changed() -> None:
    assert is_curator_question("project-sense", ["search_wiki"]) is False
    assert package_tool_names("project-sense", ["search_wiki", "read_wiki_page"]) == ["search_wiki", "read_wiki_page"]
    assert package_tool_names("slideshow", None) == list(get_package("slideshow").tools)
