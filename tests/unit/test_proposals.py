"""Propose → accept/reject write path (local-model curation)."""

from __future__ import annotations

from switchbay import proposals


def test_scaffold_flag_and_clip(tmp_path):
    (tmp_path / "wiki").mkdir()
    huge = "# T\n\n" + ("claim\n" * 800)
    clipped = proposals.clip_scaffold_body(huge, title="T", cap=200)
    assert len(clipped) < len(huge)
    assert "truncated" in clipped.lower() or "Open questions" in clipped
    e = proposals.add(
        tmp_path, op="create", kind="note", title="Scaffolded",
        body="# Scaffolded\n\n- claim", scaffold=True,
    )
    assert e["scaffold"] is True


def test_accept_writes_page(tmp_path):
    (tmp_path / "wiki").mkdir()
    e = proposals.add(
        tmp_path, op="create", kind="concept", title="Scaling Laws",
        body="# Scaling Laws\n\nBody text.",
    )
    assert e["status"] == "proposed"
    # Provisional: the page is already on disk.
    assert (tmp_path / e["path"]).is_file()
    done = proposals.accept(tmp_path, e["id"])
    assert done is not None and done["status"] == "accepted"
    written = tmp_path / done["path"]
    assert written.is_file()
    assert "Scaling Laws" in written.read_text()


def test_dismiss_reverts_provisional_create(tmp_path):
    (tmp_path / "wiki").mkdir()
    e = proposals.add(
        tmp_path, op="create", kind="concept", title="Ghost",
        body="nothing should be written",
    )
    assert (tmp_path / e["path"]).is_file()
    done = proposals.dismiss(tmp_path, e["id"])
    assert done["status"] == "dismissed"
    assert not (tmp_path / e["path"]).exists()


def test_accept_refuses_unsafe_path(tmp_path):
    (tmp_path / "wiki").mkdir()
    e = proposals.add(
        tmp_path, op="edit", kind="concept", title="Escape",
        body="pwned", path="../../etc/evil.md",
    )
    done = proposals.accept(tmp_path, e["id"])
    # Path-traversal in an edit target is refused, not written.
    assert done["status"] == "dismissed"
    assert not (tmp_path.parent / "etc" / "evil.md").exists()


def test_dismiss_restores_edited_page(tmp_path):
    dest = tmp_path / "wiki" / "concepts" / "keep.md"
    dest.parent.mkdir(parents=True)
    dest.write_text("original\n", encoding="utf-8")
    e = proposals.add(
        tmp_path, op="edit", kind="concept", title="Keep",
        body="changed", path="wiki/concepts/keep.md",
    )
    assert dest.read_text(encoding="utf-8") == "changed\n"
    proposals.dismiss(tmp_path, e["id"])
    assert dest.read_text(encoding="utf-8") == "original\n"


def test_comments_rewrite_provisional_page(tmp_path):
    (tmp_path / "wiki").mkdir()
    e = proposals.add(
        tmp_path, op="create", kind="note", title="Draft",
        body="# Draft\n\nBody.",
    )
    dest = tmp_path / e["path"]
    proposals.apply_comments(tmp_path, e["id"], "tone down the claim")
    text = dest.read_text(encoding="utf-8")
    assert "tone down the claim" in text
    assert "Review comments" in text
    # A second save replaces the section, does not stack it.
    proposals.apply_comments(tmp_path, e["id"], "shorter")
    text = dest.read_text(encoding="utf-8")
    assert "shorter" in text
    assert text.count("Review comments") == 1
    assert "tone down the claim" not in text


def test_charter_proposal_reverts(tmp_path):
    from switchbay import workspace_plan
    workspace_plan.ensure(tmp_path)
    dest = workspace_plan.plan_root(tmp_path) / "charter.md"
    original = dest.read_text(encoding="utf-8")
    e = proposals.add(
        tmp_path, op="edit", kind="note", title="Charter",
        body="# Charter\n\nNew goals.\n",
        path=proposals.CHARTER_REL,
    )
    assert dest.read_text(encoding="utf-8").startswith("# Charter")
    proposals.dismiss(tmp_path, e["id"])
    assert dest.read_text(encoding="utf-8") == original


def test_comment_and_keep_finalizes_and_records_feedback(tmp_path):
    (tmp_path / "wiki").mkdir()
    e = proposals.add(
        tmp_path, op="create", kind="note", title="Draft",
        body="# Draft\n\nBody.",
    )
    done = proposals.comment_and_keep(tmp_path, e["id"], "tone down the claim")
    assert done is not None and done["status"] == "accepted"
    text = (tmp_path / e["path"]).read_text(encoding="utf-8")
    assert "tone down the claim" in text
    fb = proposals.recent_review_feedback(tmp_path)
    assert any("tone down the claim" in line for line in fb)


def test_accept_all_proposed_keeps_files(tmp_path):
    (tmp_path / "wiki").mkdir()
    a = proposals.add(tmp_path, op="create", kind="note", title="A", body="a")
    b = proposals.add(tmp_path, op="create", kind="note", title="B", body="b")
    kept = proposals.accept_all_proposed(tmp_path)
    assert {e["id"] for e in kept} == {a["id"], b["id"]}
    assert (tmp_path / a["path"]).is_file()
    assert (tmp_path / b["path"]).is_file()
    assert proposals.has_proposed(tmp_path) is False


def test_review_feedback_system_is_injected(tmp_path):
    from switchbay import daemon
    (tmp_path / "wiki").mkdir()
    e = proposals.add(tmp_path, op="create", kind="note", title="Draft", body="x")
    proposals.comment_and_keep(tmp_path, e["id"], "prefer shorter titles")
    text = daemon._review_feedback_system(tmp_path)
    assert "prefer shorter titles" in text
    assert "Reviewer feedback" in text


def test_accept_is_idempotent_once_resolved(tmp_path):
    (tmp_path / "wiki").mkdir()
    e = proposals.add(tmp_path, op="create", kind="note", title="N", body="x")
    proposals.accept(tmp_path, e["id"])
    # A second accept on an already-resolved proposal is a no-op (None).
    assert proposals.accept(tmp_path, e["id"]) is None


def _evidence_workspace(tmp_path):
    (tmp_path / "wiki").mkdir()
    (tmp_path / "vault").mkdir()
    (tmp_path / "vault" / "grid.csv").write_text("x,y\n1,2\n2,4\n", encoding="utf-8")
    return tmp_path


def test_add_records_cited_evidence_hash(tmp_path):
    ws = _evidence_workspace(tmp_path)
    e = proposals.add(
        ws, op="create", kind="evidence", title="Slope",
        body="# Slope\n\nThe slope is 2 (vault:grid.csv). See (vault:missing.csv).",
    )
    assert list(e["evidence"]) == ["vault/grid.csv"]
    assert len(e["evidence"]["vault/grid.csv"]) == 64


def test_accept_refused_when_cited_evidence_changed(tmp_path):
    ws = _evidence_workspace(tmp_path)
    e = proposals.add(
        ws, op="edit", kind="evidence", title="Slope", path="evidence/slope.md",
        body="# Slope\n\nThe slope is 2 (vault:grid.csv).",
    )
    page = ws / e["path"]
    page.write_text("edited on disk\n", encoding="utf-8")
    (ws / "vault" / "grid.csv").write_text("x,y\n1,200\n2,400\n", encoding="utf-8")
    done = proposals.accept(ws, e["id"])
    assert done["status"] == "proposed"
    assert done["stale_evidence"] == ["vault/grid.csv"]
    assert "accepted_at" not in done
    # Nothing was written: the page keeps whatever was on disk.
    assert page.read_text(encoding="utf-8") == "edited on disk\n"
    assert proposals.accept_all_proposed(ws) == []
    assert proposals.get(ws, e["id"])["status"] == "proposed"


def test_accept_refused_when_cited_evidence_deleted(tmp_path):
    ws = _evidence_workspace(tmp_path)
    e = proposals.add(
        ws, op="create", kind="evidence", title="Slope",
        body="The slope is 2 (vault:vault/grid.csv).",
    )
    (ws / "vault" / "grid.csv").unlink()
    done = proposals.accept(ws, e["id"])
    assert done["status"] == "proposed"
    assert done["stale_evidence"] == ["vault/grid.csv"]


def test_accept_with_unchanged_evidence(tmp_path):
    ws = _evidence_workspace(tmp_path)
    e = proposals.add(
        ws, op="create", kind="evidence", title="Slope",
        body="The slope is 2 (vault:grid.csv).",
    )
    done = proposals.accept(ws, e["id"])
    assert done["status"] == "accepted"
    assert done["stale_evidence"] == []


def test_revise_records_current_evidence(tmp_path):
    ws = _evidence_workspace(tmp_path)
    e = proposals.add(
        ws, op="create", kind="evidence", title="Slope",
        body="The slope is 2 (vault:grid.csv).",
    )
    (ws / "vault" / "grid.csv").write_text("x,y\n1,200\n2,400\n", encoding="utf-8")
    assert proposals.accept(ws, e["id"])["status"] == "proposed"
    revised = proposals.revise(ws, e["id"], "The slope is 200 (vault:grid.csv).")
    assert revised["stale_evidence"] == []
    done = proposals.accept(ws, e["id"])
    assert done["status"] == "accepted"
    assert "200" in (ws / done["path"]).read_text(encoding="utf-8")


def test_accept_without_recorded_evidence(tmp_path):
    ws = _evidence_workspace(tmp_path)
    e = proposals.add(ws, op="create", kind="note", title="Old", body="No citations.")
    entries = proposals.list_proposals(ws)
    for row in entries:
        row.pop("evidence", None)
    proposals._save(ws, entries)
    assert proposals.accept(ws, e["id"])["status"] == "accepted"
