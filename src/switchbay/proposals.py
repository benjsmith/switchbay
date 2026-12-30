"""Page proposals — provisional wiki writes, reviewed in the Reviews tab.

Curation writes as it goes (status "proposed"). Reject restores the
previous file (or deletes a new one). Comments rewrite the provisional
page. A reviewer card may attach, but never auto-files or auto-reverts.

A proposal records a SHA-256 of every vault file its body cites as
`(vault:...)`. Accept is refused while any of those files differs from
the proposal-time copy, because the review was of the old evidence.

Store: `<workspace>/.workbench/state/page_proposals.json` (machine-local
state, regenerable; never on a sync service).
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any
from . import atomicio

# kind → wiki subfolder. CE's standard layout (see a real curiosity
# workspace): concepts/ entities/ analyses/ facts/ evidence/ sources/.
KIND_FOLDER = {
    "concept": "concepts",
    "entity": "entities",
    "analysis": "analyses",
    "fact": "facts",
    "evidence": "evidence",
    "source": "sources",
    "note": "notes",
}
TAG = {"concept": "con", "entity": "ent", "analysis": "ana",
       "fact": "fact", "evidence": "ev", "source": "src", "note": "note"}

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(name: str) -> str:
    return _SLUG_RE.sub("-", (name or "").strip().lower()).strip("-") or "untitled"


def _norm_title(title: str) -> str:
    return re.sub(r"\s+", " ", (title or "").strip().lower())


def find_duplicate_page(
    workspace: Path, *, kind: str, title: str, body: str = "",
) -> str | None:
    """Existing evidence/entity page with the same slug or title, if any."""
    folder = KIND_FOLDER.get(kind)
    if not folder:
        return None
    root = workspace / "wiki" / folder
    if not root.is_dir():
        return None
    want_slug = slugify(title)
    want_title = _norm_title(title)
    for path in sorted(root.glob("*.md")):
        rel = path.relative_to(workspace).as_posix()
        if path.stem == want_slug:
            return rel
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        fm_title = ""
        if text.startswith("---"):
            end = text.find("\n---", 3)
            block = text[3:end] if end != -1 else ""
            for line in block.splitlines():
                if line.lower().startswith("title:"):
                    fm_title = line.split(":", 1)[1].strip().strip("\"'")
                    break
        if fm_title and _norm_title(fm_title) == want_title:
            return rel
        if body and text.strip() == (body or "").strip():
            return rel
    return None


def _ensure_figure_embed(kind: str, body: str) -> str:
    """Figure pages must embed the produced image, not only describe it."""
    if (kind or "").strip().lower() not in ("figure", "extracted-figure"):
        # Also catch figure pages proposed under a generic kind.
        if "type: figure" not in (body or "") and "type:figure" not in (body or "").replace(" ", ""):
            return body
    text = body or ""
    asset = ""
    if text.startswith("---"):
        end = text.find("\n---", 3)
        block = text[3:end] if end != -1 else ""
        for line in block.splitlines():
            if line.lower().startswith("asset:"):
                asset = line.split(":", 1)[1].strip().strip("\"'")
                break
        origin = ""
        for line in block.splitlines():
            if line.lower().startswith("origin:"):
                origin = line.split(":", 1)[1].strip().strip("\"'").lower()
        if origin in ("caption-text", "caption_text"):
            return body
    if not asset:
        return body
    name = asset.rsplit("/", 1)[-1]
    if f"![[{name}]]" in text or f"![[figures/_assets/{name}]]" in text:
        return body
    if f"]({name})" in text or f"_assets/{name}" in text:
        return body
    insert = f"![[figures/_assets/{name}]]\n\n"
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            cut = end + 4
            return text[:cut] + "\n\n" + insert + text[cut:].lstrip("\n")
    return insert + text


def _store(workspace: Path) -> Path:
    return workspace / ".workbench" / "state" / "page_proposals.json"


def list_proposals(workspace: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(_store(workspace).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


def _save(workspace: Path, entries: list[dict[str, Any]]) -> None:
    p = _store(workspace)
    p.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_json_atomic(p, entries)


def get(workspace: Path, pid: str) -> dict[str, Any] | None:
    return next((e for e in list_proposals(workspace) if e.get("id") == pid), None)


def update(workspace: Path, pid: str, **fields: Any) -> dict[str, Any] | None:
    entries = list_proposals(workspace)
    out = None
    for e in entries:
        if e.get("id") == pid:
            e.update(fields)
            out = e
            break
    if out is not None:
        _save(workspace, entries)
    return out


def target_path(workspace: Path, kind: str, title: str) -> Path:
    folder = KIND_FOLDER.get(kind, "notes")
    return workspace / "wiki" / folder / f"{slugify(title)}.md"


CHARTER_REL = ".workbench/plan/charter.md"
_COMMENT_HEAD = "\n\n## Review comments\n\n"
_COMMENT_RE = re.compile(r"\n## Review comments\n.*\Z", re.S)


def _posix_rel(rel: str) -> str:
    return (rel or "").replace("\\", "/").lstrip("/")


def _writable_rel(rel: str) -> bool:
    rel = _posix_rel(rel)
    if not rel or ".." in rel.split("/"):
        return False
    return rel.startswith("wiki/") or rel == CHARTER_REL


_SCAFFOLD_BODY_CAP = 2000


def clip_scaffold_body(body: str, *, title: str = "", cap: int = _SCAFFOLD_BODY_CAP) -> str:
    """Keep a local-model draft short enough to be a Reviews scaffold."""
    text = (body or "").strip()
    if len(text) <= cap:
        return text
    cut = text[:cap].rsplit("\n", 1)[0]
    extra = (
        "\n\n## Open questions\n\n"
        "- Draft truncated — too long for a local-model scaffold. "
        "A reviewer should expand from sources, not from the cut-off prose."
    )
    if "## Open questions" in cut:
        extra = "\n\n*(truncated for scaffold cap)*"
    return cut + extra


_VAULT_CITE = re.compile(r"\(vault:([^)\s]+)")


def _cited_rels(body: str) -> list[str]:
    """Vault paths cited as `(vault:...)`, workspace-relative, in order."""
    out: list[str] = []
    for raw in _VAULT_CITE.findall(body or ""):
        rel = _posix_rel(raw.strip().rstrip("."))
        while rel.startswith("./"):
            rel = rel[2:]
        if not rel or ".." in rel.split("/"):
            continue
        if not rel.startswith("vault/"):
            rel = f"vault/{rel}"
        if rel not in out:
            out.append(rel)
    return out


def _sha256(path: Path) -> str | None:
    h = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                h.update(block)
    except OSError:
        return None
    return h.hexdigest()


def evidence_hashes(workspace: Path, body: str) -> dict[str, str]:
    """SHA-256 of each cited vault file that exists now."""
    out: dict[str, str] = {}
    for rel in _cited_rels(body):
        digest = _sha256(workspace / rel)
        if digest is not None:
            out[rel] = digest
    return out


def stale_evidence(workspace: Path, entry: dict[str, Any]) -> list[str]:
    """Cited files that changed or disappeared since the proposal was made."""
    recorded = entry.get("evidence") or {}
    if not isinstance(recorded, dict):
        return []
    return sorted(
        rel for rel, digest in recorded.items()
        if _sha256(workspace / rel) != digest
    )


def add(
    workspace: Path, *, op: str, kind: str, title: str, body: str,
    path: str | None = None, ts: float | None = None,
    scaffold: bool = False,
) -> dict[str, Any]:
    """Record a proposal (status 'proposed'). `op` is 'create' or 'edit'.
    Writes the page immediately (provisional). Reject restores `original`
    or deletes a new file. For 'create' the target is derived from
    kind+title; for 'edit' the caller supplies the existing page `path`
    (repo-relative, or the workspace charter)."""
    if op == "edit" and path:
        rel = _posix_rel(path)
        if rel != CHARTER_REL and not rel.startswith("wiki/"):
            rel = f"wiki/{rel}"
    else:
        rel = target_path(workspace, kind, title).relative_to(workspace).as_posix()
        if op == "create" and kind in ("evidence", "entity"):
            existing = find_duplicate_page(workspace, kind=kind, title=title, body=body)
            if existing:
                rel = existing
                op = "edit"
    original: str | None = None
    written = False
    if _writable_rel(rel):
        dest = workspace / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            original = dest.read_text(encoding="utf-8")
        except OSError:
            original = None
        body = _ensure_figure_embed(kind, body)
        dest.write_text((body or "").rstrip() + "\n", encoding="utf-8")
        written = True
    entry = {
        "id": f"prop-{uuid.uuid4().hex[:8]}",
        "op": op,
        "kind": kind,
        "title": title,
        "path": rel,
        "body": body,
        "status": "proposed",           # proposed → accepted | dismissed
        "created_at": ts if ts is not None else time.time(),
        "review": None,                 # {verdict, confidence, issues, one_line}
        "original": original,           # prior file text; None = new page
        "written": written,             # already on disk (provisional)
        "scaffold": bool(scaffold),     # light outline, not finished prose
        "evidence": evidence_hashes(workspace, body),  # cited vault rel -> sha256
    }
    entries = list_proposals(workspace)
    entries.append(entry)
    _save(workspace, entries)
    return entry


def accept(workspace: Path, pid: str) -> dict[str, Any] | None:
    """Keep the provisional page (rewrite if body changed), mark accepted.

    If cited evidence changed since the proposal, nothing is written and
    the entry stays "proposed" with `stale_evidence` listing the files.
    Dismiss it, or revise the body to record the current evidence.
    """
    e = get(workspace, pid)
    if e is None or e.get("status") != "proposed":
        return None
    rel = _posix_rel(str(e.get("path") or ""))
    if not _writable_rel(rel):
        return update(workspace, pid, status="dismissed",
                      error="unsafe path refused")
    stale = stale_evidence(workspace, e)
    if stale:
        return update(workspace, pid, stale_evidence=stale)
    dest = workspace / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text((e.get("body") or "").rstrip() + "\n", encoding="utf-8")
    return update(workspace, pid, status="accepted", accepted_at=time.time(),
                  stale_evidence=[])


def revise(workspace: Path, pid: str, body: str) -> dict[str, Any] | None:
    """Replace a proposal's body and record the evidence it cites now."""
    e = get(workspace, pid)
    if e is None or e.get("status") != "proposed":
        return None
    return update(workspace, pid, body=body,
                  evidence=evidence_hashes(workspace, body), stale_evidence=[])


def dismiss(workspace: Path, pid: str) -> dict[str, Any] | None:
    """Reject: revert a provisional write (restore original or delete)."""
    e = get(workspace, pid)
    if e is None or e.get("status") != "proposed":
        return None
    rel = _posix_rel(str(e.get("path") or ""))
    if e.get("written") and _writable_rel(rel):
        dest = workspace / rel
        original = e.get("original")
        if original is None:
            try:
                dest.unlink()
            except OSError:
                pass
        else:
            try:
                dest.write_text(str(original), encoding="utf-8")
            except OSError:
                pass
    return update(workspace, pid, status="dismissed", dismissed_at=time.time())


def apply_comments(workspace: Path, pid: str, comments: str) -> dict[str, Any] | None:
    """Store comments and rewrite the provisional page with them.

    A `## Review comments` section is replaced in-place so the wiki
    reflects the user's notes immediately. Reject still restores
    `original`.
    """
    e = get(workspace, pid)
    if e is None or e.get("status") != "proposed":
        return None
    note = (comments or "").strip()
    body = _COMMENT_RE.sub("", str(e.get("body") or "")).rstrip()
    if note:
        body = body + _COMMENT_HEAD + note + "\n"
    rel = _posix_rel(str(e.get("path") or ""))
    if e.get("written") and _writable_rel(rel):
        dest = workspace / rel
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(body.rstrip() + "\n", encoding="utf-8")
        except OSError:
            pass
    return update(workspace, pid, comments=note, body=body)


def comment_and_keep(workspace: Path, pid: str, comments: str) -> dict[str, Any] | None:
    """Record reviewer comments, keep the provisional page, mark accepted.

    Comments stay on the page and on the store entry so the next
    curation cycle can read them via ``recent_review_feedback``.
    """
    if apply_comments(workspace, pid, comments) is None:
        return None
    return accept(workspace, pid)


def accept_all_proposed(workspace: Path) -> list[dict[str, Any]]:
    """Finalize every open proposal (close/ignore = keep). A proposal whose
    cited evidence changed stays open."""
    done: list[dict[str, Any]] = []
    for e in list_proposals(workspace):
        if e.get("status") != "proposed":
            continue
        kept = accept(workspace, str(e.get("id") or ""))
        if kept is not None and kept.get("status") == "accepted":
            done.append(kept)
    return done


def recent_review_feedback(workspace: Path, *, limit: int = 12) -> list[str]:
    """Accepted Reviews comments, newest first, for the next curate prompt."""
    rows = [
        e for e in list_proposals(workspace)
        if e.get("status") == "accepted" and str(e.get("comments") or "").strip()
    ]
    rows.sort(key=lambda e: float(e.get("accepted_at") or e.get("created_at") or 0), reverse=True)
    out: list[str] = []
    for e in rows[:limit]:
        title = str(e.get("title") or e.get("path") or "page")
        note = " ".join(str(e.get("comments") or "").split())
        if len(note) > 240:
            note = note[:237] + "…"
        out.append(f"{title}: {note}")
    return out


def has_proposed(workspace: Path) -> bool:
    return any(e.get("status") == "proposed" for e in list_proposals(workspace))
