"""The Pi wave plan names real limits and scripts, and agrees with the pack."""

from __future__ import annotations

import re
from pathlib import Path

from switchbay.ce_protocol import CURATE_PI_PLAN
from switchbay.kernel.harness_pi import PACK_ROOT

LEDGER = (PACK_ROOT / "curator" / "wave_ledger.ts").read_text(encoding="utf-8")


def _const(name: str) -> int:
    match = re.search(rf"export const {name} = (\d+);", LEDGER)
    assert match, name
    return int(match.group(1))


def test_plan_read_cap_matches_the_ledger():
    assert f"at most {_const('READ_CAP')} reads" in CURATE_PI_PLAN
    assert f"Past {_const('READ_CAP')}, reads are" in CURATE_PI_PLAN


def test_plan_asks_for_one_page_then_a_commit_before_the_next():
    flat = " ".join(CURATE_PI_PLAN.split())
    assert "Commit that page before starting another" in flat
    assert "One page is enough" in flat
    assert "Start a second only after the first is committed" in flat


def test_plan_documents_the_scripts_pi_probed_and_forbids_help():
    for needle in ('vault_search.py ["QUERY","--limit","8"]', 'vault_index.py ["--count"]',
                   'naming.py ["recommend-analysis","wiki","--title"', "do not pass --help",
                   "JSON array string"):
        assert needle in " ".join(CURATE_PI_PLAN.split()) or needle in CURATE_PI_PLAN


def test_naming_script_is_exempt_from_the_read_cap_in_the_ledger():
    assert 'new Set(["naming.py", "naming"])' in LEDGER
    assert "does not count toward the read cap" in " ".join(CURATE_PI_PLAN.split())


def test_ledger_documents_its_defaults():
    assert (_const("READ_CAP"), _const("FIRST_NUDGE_AT"), _const("BLUNT_NUDGE_AT")) == (10, 15, 25)


def test_plan_points_the_wave_at_the_prime_brief_and_one_skill_section():
    flat = " ".join(CURATE_PI_PLAN.split())
    assert 'a "brief" with the page counts by type' in flat
    assert "Do not list pages by type" in flat
    assert "ce_epoch_summary or the ce_sweep candidate verbs" in flat
    assert 'load_skill the "Wiki page format" section once' in flat


def test_plan_does_not_still_tell_the_wave_to_load_a_section_for_the_mode():
    flat = " ".join(CURATE_PI_PLAN.split())
    assert "load_skill one section for that mode only" not in flat


def test_rail_orchestrator_names_the_brief():
    from switchbay.ce_protocol import CURATE_ORCHESTRATOR

    flat = " ".join(CURATE_ORCHESTRATOR.split())
    assert "ce_wave_prime also returns a brief" in flat
    assert "before listing directories or grepping the wiki" in flat
