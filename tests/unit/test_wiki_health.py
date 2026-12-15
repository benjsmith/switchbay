"""Wiki health: the checker against a labelled corpus, incremental
checks against full scans, the monitor, and the fix-or-ask decision."""

from __future__ import annotations

import asyncio
import json
import random
import shutil
import sqlite3
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from wiki_health_corpus import build  # noqa: E402

from switchbay import app_settings  # noqa: E402
from switchbay import wiki_health as wh  # noqa: E402
from switchbay import wiki_health_watch as whw  # noqa: E402


def _keyset(report):
    return {(f["kind"], f["page"], f["target"], f["confidence"]) for f in report["findings"]}


def _fullset(report):
    return sorted((f["kind"], f["page"], f["target"], f["confidence"], f["line"], f["id"])
                  for f in report["findings"])


@pytest.fixture
def corpus(tmp_path):
    root = tmp_path / "deep" / "ws"
    expected = set(build(root))
    return root, expected


# the checker ---------------------------------------------------------


def test_corpus_matches_labels_exactly(corpus):
    root, expected = corpus
    _idx, rep = wh.check_workspace(root)
    got = _keyset(rep)
    assert got - expected == set(), "false positives"
    assert expected - got == set(), "false negatives"


def test_good_page_has_no_findings_and_many_links(corpus):
    root, _ = corpus
    idx, rep = wh.check_workspace(root)
    good = idx.pages["concepts/good.md"]
    assert len(good.links) >= 30
    # The one labelled finding: a wikilink inside a bare URL is still a link.
    assert [f["target"] for f in rep["findings"] if f["page"] == "concepts/good.md"] == ["not-a-link"]


def test_ignored_folders_are_not_pages(corpus):
    root, _ = corpus
    idx, _rep = wh.check_workspace(root)
    assert not [p for p in idx.pages if p.startswith((".git/", "_archive/")) or "/_archive/" in p]


def test_code_is_masked():
    text = "```\n[[nope]]\n```\nb §[[nope2]]§ c [[real]]\n<!-- [[nope3]] -->\n~~~~\n~~~\n[[nope4]]\n~~~\n~~~~\n"
    text = text.replace("§", chr(96))
    page = wh.parse_page("x.md", text)
    assert [lk.target for lk in page.links if lk.kind == "wikilink"] == ["real"]


def test_finding_ids_are_stable(corpus):
    root, _ = corpus
    _i, a = wh.check_workspace(root)
    _j, b = wh.check_workspace(root)
    assert [f["id"] for f in a["findings"]] == [f["id"] for f in b["findings"]]


def test_vault_missing_collapses_to_one(tmp_path):
    ws = tmp_path / "ws"
    (ws / "wiki").mkdir(parents=True)
    for i in range(5):
        (ws / "wiki" / f"p{i}.md").write_text(f"# p{i}\n\nSee [src](vault:paper{i}.pdf).\n")
    _idx, rep = wh.check_workspace(ws)
    kinds = [f["kind"] for f in rep["findings"]]
    assert kinds == ["vault_missing"]
    assert rep["findings"][0]["ambiguous"] is True


# incremental checks --------------------------------------------------


def _mutations(root: Path, rng: random.Random):
    wiki = root / "wiki"

    def pages():
        return sorted(p for p in wiki.rglob("*.md")
                      if ".git" not in p.parts and "_archive" not in p.parts)

    def delete_page():
        p = rng.choice(pages())
        p.unlink()
        return [p]

    def create_page():
        name = f"concepts/new-{rng.randrange(10**6)}.md"
        target = rng.choice([q.stem for q in pages()] + ["no-such-page", "Real Page"])
        p = wiki / name
        p.write_text(f"---\ntitle: New\n---\n# New\n\n[[{target}]] and [x](../figures/chart.md)\n")
        return [p]

    def rename_page():
        p = rng.choice(pages())
        q = p.with_name(f"moved-{rng.randrange(10**6)}.md")
        p.rename(q)
        return [p, q]

    def edit_page():
        p = rng.choice(pages())
        p.write_text(p.read_text(encoding="utf-8", errors="replace") + "\n[[real-page]] [[gone-now]]\n")
        return [p]

    def delete_folder():
        dirs = sorted(d for d in wiki.iterdir() if d.is_dir() and not d.name.startswith("."))
        if not dirs:
            return []
        d = rng.choice(dirs)
        shutil.rmtree(d)
        return [d]

    def delete_asset():
        assets = sorted((wiki / "figures" / "_assets").glob("*")) if (wiki / "figures" / "_assets").is_dir() else []
        if not assets:
            return []
        a = rng.choice(assets)
        a.unlink()
        return [a]

    def delete_vault():
        files = sorted(p for p in (root / "vault").rglob("*") if p.is_file()) if (root / "vault").is_dir() else []
        if not files:
            return []
        f = rng.choice(files)
        f.unlink()
        return [f]

    def change_tables():
        db = root / ".curator" / "tables.db"
        if not db.exists():
            return []
        con = sqlite3.connect(db)
        try:
            con.execute("DELETE FROM _extracted_tables")
            con.commit()
        finally:
            con.close()
        return [db]

    def add_slideshow():
        d = root / "slideshows"
        d.mkdir(exist_ok=True)
        p = d / "late-deck.md"
        p.write_text("# deck\n")
        return [p]

    return [delete_page, create_page, rename_page, edit_page, delete_folder,
            delete_asset, delete_vault, change_tables, add_slideshow]


@pytest.mark.parametrize("seed", range(6))
def test_incremental_matches_full_scan(tmp_path, seed):
    root = tmp_path / "ws"
    build(root)
    idx, _rep = wh.check_workspace(root)
    rng = random.Random(seed)
    muts = _mutations(root, rng)
    for _ in range(12):
        changed = rng.choice(muts)()
        if not changed:
            continue
        idx.apply_changes(changed)
        inc = idx.report()
        _fresh, full = wh.check_workspace(root)
        assert _fullset(inc) == _fullset(full)


def test_incremental_rechecks_only_affected_pages(corpus):
    root, _ = corpus
    idx, _rep = wh.check_workspace(root)
    p = root / "wiki" / "concepts" / "real-page.md"
    p.unlink()
    res = idx.apply_changes([p])
    assert 0 < len(res["rechecked"]) < len(idx.pages)
    assert any(f["kind"] == "broken_wikilink" and f["target"].lower().startswith("real")
               for f in idx.report()["findings"])


# change detection ----------------------------------------------------


def test_relevant_paths(tmp_path):
    ws = tmp_path
    ok = [ws / "wiki/a.md", ws / "vault/x.pdf", ws / "slideshows/d.md", ws / ".curator/tables.db",
          ws / ".curator/tables.db-wal", ws / "wiki/figures/_assets/f.png"]
    bad = [ws / "wiki/.git/index", ws / "wiki/a.md.swp", ws / "wiki/.a.md.tmp", ws / ".workbench/state/x.json",
           ws / "wiki/4913", ws / "wiki/.DS_Store", ws / "src/main.py", ws / ".curator/vault.db",
           ws / ".grok", ws / ".grok/config.toml", ws / ".grok/hooks/switchbay-permission.json",
           ws / ".workbench", ws / ".curator", ws / ".curator/.wave-start.json",
           tmp_path.parent / "elsewhere.md"]
    assert all(whw.relevant(ws, str(p)) for p in ok)
    assert not any(whw.relevant(ws, str(p)) for p in bad)


def _count_reads(idx, monkeypatch):
    reads: list[str] = []
    real = idx._read_page

    def counting(rel):
        reads.append(rel)
        return real(rel)

    monkeypatch.setattr(idx, "_read_page", counting)
    return reads


def test_folder_event_with_no_change_reads_and_rechecks_nothing(corpus, monkeypatch):
    # A folder event (the wiki root, a subfolder) lists every file below it,
    # but nothing in the index has to be read again when none changed.
    root, _ = corpus
    idx, _rep = wh.check_workspace(root)
    before = _fullset(idx.report())
    reads = _count_reads(idx, monkeypatch)
    for folder in (root / "wiki", root / "wiki" / "concepts", root / "wiki" / "figures"):
        res = idx.apply_changes([folder])
        assert res["rechecked"] == [], folder
    assert reads == []
    assert _fullset(idx.report()) == before


def test_folder_event_still_finds_what_changed_below_it(corpus, monkeypatch):
    # Folder events can arrive with no event for the files inside; the
    # changed files are still found, and only they are read again.
    root, _ = corpus
    idx, _rep = wh.check_workspace(root)
    gone = root / "wiki" / "concepts" / "real-page.md"
    gone.unlink()
    edited = root / "wiki" / "concepts" / "good.md"
    edited.write_text(edited.read_text(encoding="utf-8") + "\nSee [[a-page-that-is-not-there]].\n",
                      encoding="utf-8")
    new = root / "wiki" / "concepts" / "brand-new.md"
    new.write_text("# new\n[[also-not-there]]\n", encoding="utf-8")
    reads = _count_reads(idx, monkeypatch)
    res = idx.apply_changes([root / "wiki"])
    assert sorted(reads) == ["concepts/brand-new.md", "concepts/good.md"]
    assert "concepts/good.md" in res["rechecked"] and "concepts/brand-new.md" in res["rechecked"]
    assert len(res["rechecked"]) < len(idx.pages)
    _fresh, full = wh.check_workspace(root)
    assert _fullset(idx.report()) == _fullset(full)


def test_folder_event_notices_a_changed_asset_of_the_same_size(corpus):
    root, _ = corpus
    idx, _rep = wh.check_workspace(root)
    asset = next((root / "wiki" / "figures" / "_assets").glob("*.png"))
    idx.apply_changes([root / "wiki" / "figures"])   # records the asset's signature
    size = asset.stat().st_size
    asset.write_bytes(b"x" * size)
    import os
    st = asset.stat()
    os.utime(asset, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    res = idx.apply_changes([root / "wiki" / "figures"])
    assert any(f["kind"] == "figure_asset_unreadable" for f in idx.report()["findings"])
    assert res["rechecked"], "the figure page citing the asset is checked again"


def test_vault_folder_event_rechecks_only_pages_citing_what_changed(corpus):
    root, _ = corpus
    idx, _rep = wh.check_workspace(root)
    vault = root / "vault"
    assert idx.vault_files is not None
    # The folder is reported but its listing is the same.
    assert idx.apply_changes([vault])["rechecked"] == []
    # A file a page cites appears: that page, and no other, is checked again.
    (vault / "missing.pdf.extracted.md").write_text("now here\n", encoding="utf-8")
    res = idx.apply_changes([vault])
    assert res["rechecked"] == ["analyses/bad.md"]
    targets = {f["target"] for f in idx.report()["findings"] if f["kind"] == "missing_vault_file"}
    assert "missing.pdf.extracted.md" not in targets and "vault/also-missing.md" in targets
    # An unrelated file does not touch any page.
    (vault / "unrelated-notes.txt").write_text("x\n", encoding="utf-8")
    assert idx.apply_changes([vault / "unrelated-notes.txt"])["rechecked"] == []
    # Removing the whole vault folder is seen by every page that cites it.
    shutil.rmtree(vault)
    res = idx.apply_changes([vault])
    assert "analyses/bad.md" in res["rechecked"]
    _fresh, full = wh.check_workspace(root)
    assert _fullset(idx.report()) == _fullset(full)


def _monitor(ws, got, **kw):
    async def on_checked(report, info):
        got.append((report, info))
    kw.setdefault("startup_delay_s", 0.0)
    kw.setdefault("use_events", False)
    return whw.HealthMonitor(ws, on_checked, **kw)


async def _wait_for(pred, timeout=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        await asyncio.sleep(0.02)
    return False


async def test_debounce_batches_a_burst(corpus):
    root, _ = corpus
    got: list = []
    mon = _monitor(root, got, debounce_s=0.3, max_wait_s=5.0)
    await mon.start()
    try:
        assert await _wait_for(lambda: len(got) == 1)
        assert got[0][1]["full"] is True
        for i in range(5):
            mon.collector.add(str(root / "wiki" / "concepts" / f"burst-{i}.md"))
            await asyncio.sleep(0.05)
        assert await _wait_for(lambda: len(got) == 2)
        await asyncio.sleep(0.5)
        assert len(got) == 2, "a burst is one check"
        assert got[1][1]["full"] is False
        assert len(got[1][1]["paths"]) == 5
    finally:
        await mon.stop()


async def test_max_wait_bounds_a_steady_stream(corpus):
    root, _ = corpus
    got: list = []
    mon = _monitor(root, got, debounce_s=0.3, max_wait_s=0.6)
    await mon.start()
    try:
        assert await _wait_for(lambda: len(got) == 1)
        t0 = time.monotonic()
        while len(got) < 2 and time.monotonic() - t0 < 3.0:
            mon.collector.add(str(root / "wiki" / "concepts" / "busy.md"))
            await asyncio.sleep(0.1)
        assert len(got) >= 2
        assert time.monotonic() - t0 < 1.5
    finally:
        await mon.stop()


async def test_irrelevant_paths_do_not_wake(corpus):
    root, _ = corpus
    got: list = []
    mon = _monitor(root, got, debounce_s=0.05)
    await mon.start()
    try:
        assert await _wait_for(lambda: len(got) == 1)
        mon.collector.add(str(root / ".workbench" / "state" / "wiki-health.json"),
                          str(root / "wiki" / ".git" / "HEAD"))
        await asyncio.sleep(0.3)
        assert len(got) == 1
    finally:
        await mon.stop()


async def test_periodic_full_scan(corpus):
    root, _ = corpus
    got: list = []
    mon = _monitor(root, got, full_every_s=0.3)
    await mon.start()
    try:
        assert await _wait_for(lambda: len(got) >= 3, timeout=5.0)
        assert all(info["full"] for _r, info in got)
    finally:
        await mon.stop()


async def test_watchdog_sees_an_outside_delete(corpus):
    pytest.importorskip("watchdog")
    root, _ = corpus
    got: list = []
    mon = _monitor(root, got, use_events=True, debounce_s=0.2)
    await mon.start()
    try:
        assert await _wait_for(lambda: len(got) == 1)
        assert mon.events_on
        (root / "wiki" / "concepts" / "real-page.md").unlink()
        assert await _wait_for(lambda: len(got) >= 2, timeout=10.0)
        rep, info = got[-1]
        assert info["full"] is False
        assert any(f["kind"] == "broken_wikilink" and "real" in f["target"].lower()
                   for f in rep["findings"])
    finally:
        await mon.stop()


# what to fix ---------------------------------------------------------


def _f(fid, kind="broken_wikilink", amb=False, page="a.md"):
    return {"id": fid, "kind": kind, "page": page, "target": "x", "line": 1,
            "confidence": "low" if amb else "high", "ambiguous": amb, "reason": "r"}


def _state(**kw):
    s = {"verdicts": {}, "attempted": {}, "runs": [], "model_found": [],
         "pending": None, "last_fix_at": 0.0, "last_verify_at": 0.0}
    s.update(kw)
    return s


NOW = 1_800_000_000.0


def test_plan_without_cap_asks_unless_automatic_fixes_are_on():
    kw = dict(cap=None, used_today=0, curate_active=False, last_curate_end=0.0, now=NOW)
    p = whw.plan_fix({"findings": [_f("a")]}, _state(), **kw)
    assert p.action == "ask" and [f["id"] for f in p.findings] == ["a"]
    p = whw.plan_fix({"findings": [_f("a")]}, _state(), auto_fix=True, **kw)
    assert p.action == "auto" and [f["id"] for f in p.findings] == ["a"]
    # A cap asks whether or not automatic fixes are on.
    p = whw.plan_fix({"findings": [_f("a")]}, _state(), auto_fix=True,
                     **{**kw, "cap": 3})
    assert p.action == "ask"


def test_plan_waits_for_a_cooling_provider():
    kw = dict(cap=None, used_today=0, curate_active=False, last_curate_end=0.0, auto_fix=True)
    st = _state(fix_not_before=NOW + 600)
    assert whw.plan_fix({"findings": [_f("a")]}, st, now=NOW, **kw).action == "wait"
    assert whw.plan_fix({"findings": [_f("a")]}, st, now=NOW + 601, **kw).action == "auto"


def test_verify_interval_doubles_per_empty_reply_and_is_capped():
    base = whw.VERIFY_MIN_INTERVAL_S
    assert whw.verify_interval({}) == base
    assert whw.verify_interval({"verify_failures": 1}) == 2 * base
    assert whw.verify_interval({"verify_failures": 3}) == 8 * base
    assert whw.verify_interval({"verify_failures": 50}) == whw.VERIFY_MAX_INTERVAL_S
    assert not whw.model_check_unavailable({"verify_failures": 1})
    assert whw.model_check_unavailable({"verify_failures": whw.VERIFY_UNAVAILABLE_AFTER})
    status = whw.status_slice({"checked_at": 1, "findings": []}, _state(verify_failures=5))
    assert status["model_check"] == "unavailable"
    assert whw.status_slice({"checked_at": 1, "findings": []}, _state())["model_check"] == "ok"


def test_plan_asks_with_cap_then_capped():
    rep = {"findings": [_f("a")]}
    assert whw.plan_fix(rep, _state(), cap=2, used_today=0, curate_active=False, last_curate_end=0.0, now=NOW).action == "ask"
    assert whw.plan_fix(rep, _state(), cap=2, used_today=2, curate_active=False, last_curate_end=0.0, now=NOW).action == "capped"
    assert whw.plan_fix(rep, _state(), cap=0, used_today=0, curate_active=False, last_curate_end=0.0, now=NOW).action == "capped"


def test_plan_waits_for_curate_and_cooldown():
    rep = {"findings": [_f("a")]}
    kw = dict(cap=None, used_today=0, now=NOW)
    assert whw.plan_fix(rep, _state(), curate_active=True, last_curate_end=0.0, **kw).action == "wait"
    assert whw.plan_fix(rep, _state(), curate_active=False, last_curate_end=NOW - 10, **kw).action == "wait"
    cool = _state(last_fix_at=NOW - 60)
    assert whw.plan_fix(rep, cool, curate_active=False, last_curate_end=0.0, **kw).action == "wait"


def test_plan_skips_attempted_unfixable_and_unchecked():
    rep = {"findings": [_f("a"), _f("v", kind="vault_missing", amb=True), _f("u", amb=True)]}
    st = _state(attempted={"a": NOW - 3600})
    p = whw.plan_fix(rep, st, cap=None, used_today=0, curate_active=False, last_curate_end=0.0, now=NOW)
    assert p.action == "none"
    st = _state(attempted={"a": NOW - 8 * 86400}, verdicts={"u": {"verdict": "confirmed"}})
    p = whw.plan_fix(rep, st, cap=None, used_today=0, curate_active=False, last_curate_end=0.0, now=NOW)
    assert sorted(f["id"] for f in p.findings) == ["a", "u"]


def test_plan_drops_dismissed():
    rep = {"findings": [_f("a", amb=True)]}
    st = _state(verdicts={"a": {"verdict": "dismissed"}})
    assert whw.open_findings(rep, st) == []


def test_plan_bounds_findings_per_fix():
    rep = {"findings": [_f(str(i)) for i in range(100)]}
    p = whw.plan_fix(rep, _state(), cap=None, used_today=0, curate_active=False, last_curate_end=0.0, now=NOW)
    assert len(p.findings) == whw.MAX_FIX_FINDINGS


def test_summary_counts_and_examples():
    s = whw.summarize([_f("a"), _f("b"), _f("c", kind="figure_asset_missing", page="figures/x.md")])
    assert s["total"] == 3 and s["pages"] == 2
    assert s["groups"][0]["kind"] == "broken_wikilink" and s["groups"][0]["count"] == 2
    assert "2 " in s["text"]


# the model check -----------------------------------------------------


def test_verify_candidates_only_ambiguous_and_bounded():
    rep = {"findings": [_f("h")] + [_f(f"l{i}", amb=True) for i in range(30)]
           + [_f("v", kind="vault_missing", amb=True)]}
    c = whw.verify_candidates(rep, _state(verdicts={"l0": {"verdict": "dismissed"}}))
    ids = [f["id"] for f in c]
    assert "h" not in ids and "v" not in ids and "l0" not in ids
    assert len(ids) == whw.VERIFY_MAX_FINDINGS


def test_verify_prompt_is_bounded(corpus):
    root, _ = corpus
    idx, rep = wh.check_workspace(root)
    big = root / "wiki" / "concepts" / "big.md"
    big.write_text("# big\n" + "word " * 20000)
    asked = whw.verify_candidates(rep, _state())
    prompt = whw.build_verify_prompt(root, asked, ["concepts/big.md"] * 10)
    budget = (len(asked) * (whw.VERIFY_CONTEXT_CHARS + 400)
              + whw.VERIFY_MAX_PAGES * (whw.VERIFY_PAGE_CHARS + 100) + 2000)
    assert len(prompt) < budget


def test_apply_verify_guards(corpus):
    root, _ = corpus
    idx, rep = wh.check_workspace(root)
    asked = whw.verify_candidates(rep, _state())
    assert asked
    page = root / "wiki" / "concepts" / "typo.md"
    page.write_text("# typo\n\nSee [[real-page] for more.\n")
    idx.apply_changes([page])
    st = _state()
    reply = whw.parse_verify_reply("here:\n```json\n" + json.dumps({
        "verdicts": [{"id": asked[0]["id"], "verdict": "dismiss", "why": "template"},
                     {"id": "not-asked", "verdict": "confirm"},
                     {"id": asked[-1]["id"], "verdict": "maybe"}],
        "missed": [{"page": "concepts/typo.md", "quote": "[[real-page]", "why": "missing ]"},
                   {"page": "concepts/typo.md", "quote": "[[invented]", "why": "not on page"},
                   {"page": "concepts/typo.md", "quote": "for more", "why": "not a link"},
                   {"page": "concepts/nope.md", "quote": "[[x]", "why": "no page"}],
    }) + "\n```".replace("§", chr(96)))
    res = whw.apply_verify(idx, st, asked, reply, now=NOW)
    assert res == {"confirmed": 0, "dismissed": 1, "missed": 1}
    assert set(st["verdicts"]) == {asked[0]["id"], st["model_found"][0]["id"]}
    mf = st["model_found"][0]
    assert mf["kind"] == "malformed_link" and mf["suggestion"] == "[[real-page]]"
    # Fixed on disk: the model-found link goes away.
    page.write_text("# typo\n\nSee [[real-page]] for more.\n")
    idx.apply_changes([page])
    whw.refresh_model_found(idx, st)
    assert st["model_found"] == []


def test_parse_verify_reply_tolerates_junk():
    assert whw.parse_verify_reply("no json") == {"verdicts": [], "missed": []}
    assert whw.parse_verify_reply("{bad") == {"verdicts": [], "missed": []}
    assert whw.parse_verify_reply('{"verdicts": 3}') == {"verdicts": [], "missed": []}


# settings ------------------------------------------------------------


def test_curate_usage_cap_setting():
    assert app_settings.get_curate_usage_cap() is None
    app_settings.set_curate_usage_cap(3)
    assert app_settings.get_curate_usage_cap() == 3
    app_settings.set_curate_usage_cap(0)
    assert app_settings.get_curate_usage_cap() == 0
    app_settings.set_curate_usage_cap(None)
    assert app_settings.get_curate_usage_cap() is None
    for bad in (-1, True, "2"):
        with pytest.raises(ValueError):
            app_settings.set_curate_usage_cap(bad)
    assert app_settings.get_wiki_health_checks() is True
    assert app_settings.get_wiki_health_model_check() is True
    assert app_settings.get_wiki_health_model_check_allow_api() is False


def test_state_round_trip(tmp_path):
    st = whw.load_state(tmp_path)
    assert st["verdicts"] == {} and st["pending"] is None
    st["attempted"]["a"] = NOW
    whw.save_state(tmp_path, st)
    assert whw.load_state(tmp_path)["attempted"] == {"a": NOW}
    (whw.state_dir(tmp_path) / "wiki-health-state.json").write_text("{broken")
    assert whw.load_state(tmp_path)["attempted"] == {}
