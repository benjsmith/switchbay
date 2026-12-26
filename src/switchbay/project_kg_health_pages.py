"""Companion wiki pages, in-place health updates, and claim matching.

Living pages are rewritten in place when a health pass finds a stale
claim. Decision records keep their original text and gain a short
``Superseded by [[...]]`` pointer. Every change is appended to the
companion store journal ``entries.jsonl``. Leftover dated errata blocks
from earlier releases are folded into living pages on the next pass.

Claim matching is token-bounded so short code tokens cannot mint a
false update. Page writes use a temp file in the same directory, fsync,
then ``os.replace``. Journal writes are append-only LF bytes.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from switchbay.project_kg_health_git import short_sha
from switchbay.project_kg_health_journal import (
    append_change_unlocked,
    build_change_record,
    change_already_logged,
    read_change_log,
)
from switchbay.project_kg_health_store import (
    decisions_path,
    ensure_store,
    pages_dir,
    store_lock,
)

_ERRATA_HEAD = re.compile(
    r"^> \*\*Errata, (?P<date>\d{1,2} [A-Z][a-z]{2} \d{4})\*\* \((?P<meta>.*)\)\s*$"
)
_ERRATA_BODY = re.compile(
    r"^> (?P<superseded>.+?) Superseded: (?P<current>.+)\s*$"
)
_PROVENANCE = re.compile(r"^> Provenance: (?P<text>.+)\s*$")
_DECISION_LINE = re.compile(
    r"^(?:[-*]\s+)?(?:\d{1,2} [A-Z][a-z]{2} \d{4}:\s+)?"
    r"(?P<current>.+?)\s+Supersedes:\s+(?P<superseded>.+?)\s*$"
)
_DECISION_MARKER = re.compile(
    r"\(created:\s*[^,\n]+,\s*kind:\s*decision\)",
    re.IGNORECASE,
)
_SUPERSEDED_POINTER = re.compile(
    r"^Superseded by \[\[(?P<target>[^\]]+)\]\]\s*$",
)
_FRONTMATTER_TYPE = re.compile(
    r"^(?:type|kind):\s*[\"']?(?P<value>[A-Za-z0-9_-]+)[\"']?\s*$",
    re.IGNORECASE,
)
_DECISION_TYPES = frozenset({
    "decision",
    "adr",
    "design-decision",
    "design_decision",
})
_MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)
_MIN_CLAIM_CHARS = 24
_MIN_CLAIM_TOKENS = 4

_utcnow: Callable[[], datetime] = lambda: datetime.now(timezone.utc)


def set_utcnow(fn: Callable[[], datetime] | None) -> None:
    global _utcnow
    _utcnow = fn or (lambda: datetime.now(timezone.utc))


def utcnow() -> datetime:
    return _utcnow()


@dataclass
class ErrataBlock:
    date: str
    meta: str
    superseded: str
    current: str
    raw: str
    index: int
    provenance: str = ""

    @property
    def anchor(self) -> str:
        return f"errata-{self.index}"


@dataclass
class ParsedPage:
    rel: str
    original: str
    original_bytes: bytes
    blocks: list[ErrataBlock] = field(default_factory=list)
    extra: str = ""
    full_bytes: bytes = b""


@dataclass
class DiffHunk:
    path: str
    removed: list[str]
    added: list[str]


def format_errata_date(when: datetime | None = None) -> str:
    when = when or utcnow()
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    when = when.astimezone(timezone.utc)
    return f"{when.day} {_MONTHS[when.month - 1]} {when.year}"


def format_change_date(when: datetime | None = None) -> str:
    return format_errata_date(when)


def format_errata_block(
    *,
    date: str,
    commit_from: str,
    commit_to: str,
    superseded: str,
    current: str,
    pr: int | None = None,
    branch: str = "",
    worktree: str = "",
) -> str:
    """Dated errata block. Kept so leftover v0.43.x blocks still parse."""
    meta_parts = [f"commits `{short_sha(commit_from)}..{short_sha(commit_to)}`"]
    if pr is not None:
        meta_parts.append(f"PR #{int(pr)}")
    superseded = " ".join(superseded.split())
    current = " ".join(current.split())
    if superseded and superseded[-1] not in ".!?":
        superseded += "."
    lines = [
        f"> **Errata, {date}** ({', '.join(meta_parts)})",
        f"> {superseded} Superseded: {current}",
    ]
    prov = []
    if branch:
        prov.append(f"branch `{branch}`")
    if worktree:
        prov.append(f"worktree `{worktree}`")
    if prov:
        lines.append("> Provenance: " + ", ".join(prov))
    return "\n".join(lines) + "\n"


def split_page(text: str, rel: str = "") -> ParsedPage:
    lines = text.splitlines(keepends=True)
    cut = len(lines)
    for i, line in enumerate(lines):
        if _ERRATA_HEAD.match(line.rstrip("\r\n")):
            cut = i
            break
    original = "".join(lines[:cut])
    rest = lines[cut:]
    blocks: list[ErrataBlock] = []
    extra_lines: list[str] = []
    j = 0
    while j < len(rest):
        line = rest[j].rstrip("\r\n")
        if line.strip() == "":
            extra_lines.append(rest[j])
            j += 1
            continue
        head = _ERRATA_HEAD.match(line)
        if not head:
            extra_lines.append(rest[j])
            j += 1
            continue
        body_line = rest[j + 1].rstrip("\r\n") if j + 1 < len(rest) else ""
        body = _ERRATA_BODY.match(body_line)
        consumed = 2
        provenance = ""
        if j + 2 < len(rest):
            prov = _PROVENANCE.match(rest[j + 2].rstrip("\r\n"))
            if prov:
                provenance = prov.group("text")
                consumed = 3
        raw_block = "".join(rest[j:j + consumed])
        if body:
            blocks.append(ErrataBlock(
                date=head.group("date"),
                meta=head.group("meta"),
                superseded=body.group("superseded").strip(),
                current=body.group("current").strip(),
                raw=raw_block if raw_block.endswith("\n") else raw_block + "\n",
                index=len(blocks) + 1,
                provenance=provenance,
            ))
            j += consumed
        else:
            extra_lines.append(rest[j])
            j += 1
    extra = "".join(extra_lines)
    if extra.strip() == "":
        extra = ""
    return ParsedPage(
        rel=rel,
        original=original,
        original_bytes=original.encode("utf-8"),
        blocks=blocks,
        extra=extra,
        full_bytes=text.encode("utf-8"),
    )


def _frontmatter_block(text: str) -> tuple[str, str]:
    if not text.startswith("---"):
        return "", text
    end = text.find("\n---", 3)
    if end == -1:
        return "", text
    close = end + 4
    if close < len(text) and text[close] == "\n":
        close += 1
    return text[:close], text[close:]


def _strip_frontmatter(text: str) -> str:
    _head, body = _frontmatter_block(text)
    return body


def _frontmatter_fields(text: str) -> dict[str, str]:
    head, _body = _frontmatter_block(text)
    if not head:
        return {}
    fields: dict[str, str] = {}
    for raw in head.splitlines():
        match = _FRONTMATTER_TYPE.match(raw.strip())
        if match:
            key = raw.split(":", 1)[0].strip().lower()
            fields[key] = match.group("value").strip().lower()
    return fields


def is_decision_record(rel: str, text: str) -> bool:
    """True when a companion page is a dated decision record.

    A page is a decision record when any of these hold:
    - a path segment is ``decisions``
    - front matter ``type`` or ``kind`` is decision, adr, or design-decision
    - the page carries the capture marker ``(created: <date>, kind: decision)``
    """
    parts = [part.lower() for part in Path(str(rel or "").replace("\\", "/")).parts]
    if "decisions" in parts:
        return True
    name = Path(str(rel or "")).name.lower()
    if name in {"decision.md", "decisions.md"} or name.startswith(("adr-", "adr_")):
        return True
    fields = _frontmatter_fields(text)
    if fields.get("type") in _DECISION_TYPES or fields.get("kind") in _DECISION_TYPES:
        return True
    return bool(_DECISION_MARKER.search(text or ""))


def _protected_spans(line: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for match in re.finditer(r"`[^`]+`", line):
        spans.append((match.start(), match.end()))
    for match in re.finditer(r"https?://[^\s]+", line):
        end = match.end()
        while end > match.start() and line[end - 1] in ".,;:!?":
            end -= 1
        spans.append((match.start(), end))
    return spans


def _inside_span(index: int, spans: list[tuple[int, int]]) -> bool:
    return any(start <= index < end for start, end in spans)


def split_claims(line: str) -> list[str]:
    """Split a line into claims on sentence punctuation followed by space or end."""
    spans = _protected_spans(line)
    claims: list[str] = []
    start = 0
    i = 0
    while i < len(line):
        ch = line[i]
        if ch in ".!?" and not _inside_span(i, spans):
            nxt = line[i + 1] if i + 1 < len(line) else ""
            if nxt == "" or nxt.isspace():
                piece = line[start:i + 1].strip()
                if piece:
                    claims.append(piece)
                start = i + 1
        i += 1
    tail = line[start:].strip()
    if tail:
        claims.append(tail)
    return claims


def extract_claims(original: str) -> list[str]:
    body = _strip_frontmatter(original)
    claims: list[str] = []
    seen: set[str] = set()
    in_fence = False
    for raw_line in body.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped or stripped.startswith("#") or stripped.startswith(">"):
            continue
        if _SUPERSEDED_POINTER.match(stripped):
            continue
        stripped = re.sub(r"^[-*+]\s+", "", stripped)
        for claim in split_claims(stripped):
            claim = " ".join(claim.split()).strip()
            if len(claim) < 8:
                continue
            key = claim.casefold()
            if key in seen:
                continue
            seen.add(key)
            claims.append(claim)
    return claims


def _norm(text: str) -> str:
    return " ".join(text.split()).strip().casefold().rstrip(".!?")


def _tokens(text: str) -> list[str]:
    return [tok for tok in re.findall(r"[a-z0-9_./:`-]+", _norm(text)) if tok]


def claim_matches_line(claim: str, line: str) -> bool:
    """True when the claim and the line are the same statement.

    A short removed token such as ``return`` never matches a longer claim.
    """
    c = _norm(claim)
    l = _norm(line)
    if not c or not l:
        return False
    if c == l:
        return True
    claim_tokens = _tokens(claim)
    line_tokens = _tokens(line)
    if len(c) < _MIN_CLAIM_CHARS or len(claim_tokens) < _MIN_CLAIM_TOKENS:
        return False
    if len(l) < _MIN_CLAIM_CHARS or len(line_tokens) < _MIN_CLAIM_TOKENS:
        return False
    joined_claim = " ".join(claim_tokens)
    joined_line = " ".join(line_tokens)
    return joined_claim == joined_line or f" {joined_claim} " in f" {joined_line} "


def _looks_like_fact(text: str) -> bool:
    value = " ".join(text.split()).strip()
    if len(value) < _MIN_CLAIM_CHARS:
        return False
    if " " not in value:
        return False
    if value.startswith(("return", "if ", "for ", "def ", "class ")):
        return False
    return True


def parse_unified_diff(diff_text: str) -> list[DiffHunk]:
    hunks: list[DiffHunk] = []
    path = ""
    removed: list[str] = []
    added: list[str] = []

    def flush() -> None:
        nonlocal removed, added
        if path and (removed or added):
            hunks.append(DiffHunk(path=path, removed=removed, added=added))
        removed, added = [], []

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            flush()
            path = ""
            continue
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target.startswith("b/"):
                target = target[2:]
            path = target
            continue
        if line.startswith("@@"):
            flush()
            continue
        if line.startswith("-") and not line.startswith("---"):
            removed.append(line[1:])
        elif line.startswith("+") and not line.startswith("+++"):
            added.append(line[1:])
    flush()
    return hunks


def effective_claims(parsed: ParsedPage) -> dict[str, str]:
    claims = extract_claims(parsed.original)
    effective = {claim: claim for claim in claims}
    for block in parsed.blocks:
        for claim in claims:
            if _norm(block.superseded) in {_norm(claim), _norm(effective[claim])}:
                effective[claim] = block.current
    return effective


def _replacement_for_hunk(hunk: DiffHunk, removed_index: int) -> str:
    if 0 <= removed_index < len(hunk.added):
        candidate = hunk.added[removed_index].strip()
        if _looks_like_fact(candidate):
            return candidate
    for added in hunk.added:
        candidate = added.strip()
        if _looks_like_fact(candidate):
            return candidate
    return ""


def stale_claims_for_page(
    parsed: ParsedPage,
    hunks: list[DiffHunk],
    decisions: list[tuple[str, str]],
) -> list[tuple[str, str]]:
    effective = effective_claims(parsed)
    stale: list[tuple[str, str]] = []
    seen: set[str] = set()
    for claim, current_stmt in effective.items():
        replacement = ""
        for hunk in hunks:
            for idx, line in enumerate(hunk.removed):
                if claim_matches_line(current_stmt, line) or claim_matches_line(claim, line):
                    replacement = _replacement_for_hunk(hunk, idx)
                    break
            if replacement:
                break
        if not replacement:
            for superseded, current in decisions:
                if _norm(superseded) in {_norm(current_stmt), _norm(claim)}:
                    replacement = current
                    break
        if not replacement or _norm(replacement) == _norm(current_stmt):
            continue
        key = _norm(current_stmt)
        if key in seen:
            continue
        seen.add(key)
        stale.append((current_stmt, replacement))
    return stale


def stale_replacement_for_statement(
    statement: str,
    hunks: list[DiffHunk],
    decisions: list[tuple[str, str]],
) -> str:
    replacement = ""
    for hunk in hunks:
        for idx, line in enumerate(hunk.removed):
            if claim_matches_line(statement, line):
                replacement = _replacement_for_hunk(hunk, idx)
                break
        if replacement:
            break
    if not replacement:
        for superseded, current in decisions:
            if _norm(superseded) == _norm(statement):
                replacement = current
                break
    if not replacement or _norm(replacement) == _norm(statement):
        return ""
    return replacement


def load_decisions(workspace: Path) -> list[tuple[str, str]]:
    path = decisions_path(workspace)
    if not path.is_file():
        return []
    out: list[tuple[str, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = _DECISION_LINE.match(line.strip())
        if match:
            out.append((match.group("superseded").strip(), match.group("current").strip()))
    return out


def range_start_for_page(parsed: ParsedPage, watermark: str) -> str:
    if parsed.blocks:
        match = re.search(r"commits `([0-9a-f]+)\.\.([0-9a-f]+)`", parsed.blocks[-1].meta)
        if match:
            return match.group(2)
    return short_sha(watermark) if watermark else watermark


def page_rel(path: Path, workspace: Path) -> str:
    try:
        return path.resolve().relative_to(pages_dir(workspace).resolve()).as_posix()
    except ValueError:
        return path.name


def list_pages(workspace: Path) -> list[Path]:
    root = pages_dir(workspace)
    if not root.is_dir():
        return []
    return sorted(p for p in root.rglob("*.md") if p.is_file())


def validate_page_id(page: str) -> str | None:
    """Return a normalised companion page id, or None when the id is unsafe."""
    raw = str(page or "").strip().replace("\\", "/")
    if not raw or "\x00" in raw:
        return None
    if raw.startswith("/") or raw.startswith("~"):
        return None
    if len(raw) >= 2 and raw[1] == ":":
        return None
    if raw.startswith("wiki/"):
        raw = raw[5:]
    parts = Path(raw).parts
    if not parts or ".." in parts or any(p in {"", ".", ".."} for p in parts):
        return None
    if not raw.endswith(".md"):
        return None
    return raw


def resolve_page_path(workspace: Path, page: str) -> Path | None:
    rel = validate_page_id(page)
    if rel is None:
        return None
    root = pages_dir(workspace)
    try:
        target = (root / rel).resolve()
        target.relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return target if target.is_file() else None


def read_page(workspace: Path, rel: str) -> ParsedPage | None:
    path = resolve_page_path(workspace, rel)
    if path is None:
        return None
    data = path.read_bytes()
    parsed = split_page(data.decode("utf-8"), rel=page_rel(path, workspace))
    parsed.full_bytes = data
    return parsed


def _lf_bytes(text: str) -> bytes:
    normalised = text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalised.endswith("\n"):
        normalised += "\n"
    return normalised.encode("utf-8")


def _page_newline(data: bytes | str) -> str:
    text = data.decode("utf-8") if isinstance(data, (bytes, bytearray)) else str(data)
    if "\r\n" in text:
        return "\r\n"
    if "\r" in text and "\n" not in text:
        return "\r"
    return "\n"


def _encode_page(text: str, newline: str = "\n") -> bytes:
    normalised = text.replace("\r\n", "\n").replace("\r", "\n")
    if newline != "\n":
        normalised = normalised.replace("\n", newline)
    if not normalised.endswith(newline):
        normalised += newline
    return normalised.encode("utf-8")


def write_bytes_atomic(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = 0o644
    if path.exists():
        try:
            mode = path.stat().st_mode & 0o777
        except OSError:
            mode = 0o644
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def add_page_unlocked(workspace: Path, rel: str, text: str) -> Path:
    """Create a companion page exclusively. Caller must already hold the store lock."""
    page_id = validate_page_id(rel)
    if page_id is None:
        raise ValueError(f"invalid companion page id: {rel!r}")
    ensure_store(workspace)
    path = pages_dir(workspace) / page_id
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    payload = _lf_bytes(text)
    fd = os.open(str(path), flags, 0o644)
    try:
        os.write(fd, payload)
        os.fsync(fd)
    finally:
        os.close(fd)
    return path


def add_page(workspace: Path, rel: str, text: str) -> Path:
    """Create a companion page exclusively. Rebuild is the caller's job if batched."""
    with store_lock(workspace):
        return add_page_unlocked(workspace, rel, text)


def write_page_unlocked(workspace: Path, rel: str, text: str) -> ParsedPage:
    """Rewrite a companion page atomically. Caller must already hold the store lock."""
    path = resolve_page_path(workspace, rel)
    if path is None:
        raise FileNotFoundError(rel)
    write_bytes_atomic(path, _encode_page(text, _page_newline(path.read_bytes())))
    after = path.read_bytes()
    parsed = split_page(after.decode("utf-8"), rel=rel)
    parsed.full_bytes = after
    return parsed


def _replace_spans(line: str) -> list[tuple[int, int]]:
    spans = _protected_spans(line)
    for match in re.finditer(r"\[\[[^\]]+\]\]", line):
        spans.append((match.start(), match.end()))
    for match in re.finditer(r"\[[^\]]*\]\([^)]+\)", line):
        spans.append((match.start(), match.end()))
    return spans


def _claim_needles(claim: str) -> list[str]:
    raw = " ".join(str(claim or "").split()).strip()
    if not raw:
        return []
    needles = [raw]
    stripped = raw.rstrip(".!?")
    if stripped and stripped not in needles:
        needles.append(stripped)
    return needles


def _spans_overlap(start: int, end: int, used: list[tuple[int, int]]) -> bool:
    return any(start < other_end and end > other_start for other_start, other_end in used)


def _find_claim_span(
    line: str,
    claim: str,
    *,
    start_at: int = 0,
    used: list[tuple[int, int]] | None = None,
) -> tuple[int, int] | None:
    spans = _replace_spans(line)
    taken = used or []
    for needle in _claim_needles(claim):
        start = max(0, start_at)
        while True:
            idx = line.find(needle, start)
            if idx == -1:
                idx = line.casefold().find(needle.casefold(), start)
            if idx == -1:
                break
            end = idx + len(needle)
            if (
                not _inside_span(idx, spans)
                and not _inside_span(end - 1, spans)
                and not _spans_overlap(idx, end, taken)
            ):
                before_ok = idx == 0 or not (line[idx - 1].isalnum() or line[idx - 1] in "_")
                after_ok = end >= len(line) or not (line[end].isalnum() or line[end] in "_")
                if before_ok and after_ok:
                    return idx, end
            start = idx + 1
    return None


def replace_claim_in_page(text: str, old: str, new: str) -> str:
    """Replace every matching claim in the page body, or none if a match is ambiguous.

    Matching follows ``extract_claims``: sentence claims on eligible lines,
    outside fenced code, inline code, URLs, and links. Front matter stays
    unchanged.
    """
    replacement = " ".join(str(new or "").split()).strip()
    if not replacement or not _norm(old):
        return text
    head, body = _frontmatter_block(text)
    lines = body.splitlines(keepends=True)
    in_fence = False
    sites: list[tuple[int, int, int, str]] = []
    ambiguous = False
    for line_no, raw_line in enumerate(lines):
        ending = ""
        line = raw_line
        if line.endswith("\r\n"):
            ending = "\r\n"
            line = line[:-2]
        elif line.endswith("\n"):
            ending = "\n"
            line = line[:-1]
        elif line.endswith("\r"):
            ending = "\r"
            line = line[:-1]
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if (
            in_fence
            or not stripped
            or stripped.startswith("#")
            or stripped.startswith(">")
            or _SUPERSEDED_POINTER.match(stripped)
        ):
            continue
        claim_line = re.sub(r"^[-*+]\s+", "", stripped)
        matched_here = False
        search_from = 0
        used: list[tuple[int, int]] = []
        for claim in split_claims(claim_line):
            claim = " ".join(claim.split()).strip()
            if _norm(claim) != _norm(old):
                continue
            span = _find_claim_span(line, claim, start_at=search_from, used=used)
            if span is None:
                ambiguous = True
                break
            sites.append((line_no, span[0], span[1], ending))
            used.append(span)
            search_from = span[1]
            matched_here = True
        if ambiguous:
            break
        if matched_here:
            continue
    if ambiguous or not sites:
        return text
    out = list(lines)
    for line_no, start, end, ending in reversed(sites):
        raw_line = out[line_no]
        if ending and raw_line.endswith(ending):
            line = raw_line[:-len(ending)]
        else:
            line = raw_line.rstrip("\r\n")
        insert = replacement
        after = line[end:]
        matched = line[start:end]
        if matched[-1:] in ".!?" and insert[-1:] not in ".!?":
            insert = insert + matched[-1]
        elif matched[-1:] not in ".!?" and insert[-1:] not in ".!?" and after[:1] in ".!?":
            insert = insert + after[0]
            after = after[1:]
        out[line_no] = line[:start] + insert + after + ending
    new_body = "".join(out)
    if body.endswith("\n") and not new_body.endswith("\n"):
        new_body += "\n"
    return head + new_body


def page_link_id(rel: str) -> str:
    raw = str(rel or "").replace("\\", "/")
    if raw.endswith(".md"):
        raw = raw[:-3]
    return raw


def find_superseding_page(
    workspace: Path,
    current_rel: str,
    replacement: str,
) -> str | None:
    """Pick a decision record that already states the replacement claim."""
    hits: list[str] = []
    for path in list_pages(workspace):
        rel = page_rel(path, workspace)
        if rel == current_rel:
            continue
        text = path.read_text(encoding="utf-8")
        if not is_decision_record(rel, text):
            continue
        parsed = split_page(text, rel=rel)
        claims = extract_claims(parsed.original)
        if any(_norm(claim) == _norm(replacement) for claim in claims):
            hits.append(rel)
    return page_link_id(hits[0]) if hits else None


def add_superseded_pointer(text: str, target: str | None, current: str = "") -> str:
    """Keep a decision record's original text and add a short pointer."""
    parsed = split_page(text)
    body = parsed.original.rstrip() + "\n"
    if target:
        line = f"Superseded by [[{target}]]"
    else:
        return text
    if line in body:
        rebuilt = body
    else:
        rebuilt = body + "\n" + line + "\n"
    if parsed.extra:
        rebuilt += "\n" + parsed.extra.lstrip("\n")
        if not rebuilt.endswith("\n"):
            rebuilt += "\n"
    if parsed.blocks:
        rebuilt += "\n" + "".join(block.raw if block.raw.endswith("\n") else block.raw + "\n" for block in parsed.blocks)
    return rebuilt


def superseded_pointer(text: str) -> str:
    for raw in (text or "").splitlines():
        match = _SUPERSEDED_POINTER.match(raw.strip())
        if match:
            return match.group("target")
    return ""


def _parse_errata_commits(meta: str) -> tuple[str, str, int | None]:
    commit_from = ""
    commit_to = ""
    pr = None
    match = re.search(r"commits `([0-9a-f]+)\.\.([0-9a-f]+)`", meta or "")
    if match:
        commit_from, commit_to = match.group(1), match.group(2)
    pr_match = re.search(r"PR #(\d+)", meta or "")
    if pr_match:
        pr = int(pr_match.group(1))
    return commit_from, commit_to, pr


def _parse_errata_provenance(text: str) -> tuple[str, str]:
    branch = ""
    worktree = ""
    branch_match = re.search(r"branch `([^`]*)`", text or "")
    if branch_match:
        branch = branch_match.group(1)
    worktree_match = re.search(r"worktree `([^`]*)`", text or "")
    if worktree_match:
        worktree = worktree_match.group(1)
    return branch, worktree


def migrate_errata_unlocked(
    workspace: Path,
    rel: str,
    *,
    date: str,
    branch: str = "",
    worktree: str = "",
    timestamp: str = "",
) -> int:
    """Fold leftover errata into a living page and log every block.

    Decision records keep their original claims, lose the errata blocks,
    and gain a ``Superseded by`` pointer. If a block cannot be folded,
    the page is left readable with its existing errata.
    """
    path = resolve_page_path(workspace, rel)
    if path is None:
        raise FileNotFoundError(rel)
    before = path.read_bytes()
    parsed = split_page(before.decode("utf-8"), rel=rel)
    if not parsed.blocks:
        return 0
    body = parsed.original
    decision = is_decision_record(rel, before.decode("utf-8"))
    if decision:
        latest = parsed.blocks[-1].current
        target = find_superseding_page(workspace, rel, latest)
        if not target:
            return 0
        rebuilt = add_superseded_pointer(body, target, latest)
        new_text = split_page(rebuilt, rel=rel).original
        if parsed.extra:
            new_text = new_text.rstrip() + "\n\n" + parsed.extra.lstrip("\n")
            if not new_text.endswith("\n"):
                new_text += "\n"
    else:
        folded = body
        for block in parsed.blocks:
            nxt = replace_claim_in_page(folded, block.superseded, block.current)
            if nxt == folded:
                if any(_norm(claim) == _norm(block.current) for claim in extract_claims(folded)):
                    continue
                return 0
            folded = nxt
        new_text = folded
        if parsed.extra:
            new_text = new_text.rstrip() + "\n\n" + parsed.extra.lstrip("\n")
            if not new_text.endswith("\n"):
                new_text += "\n"
    existing = {
        (
            str(item.get("page") or ""),
            str(item.get("old_text") or ""),
            str(item.get("new_text") or ""),
            str(item.get("date") or ""),
            str(item.get("reason") or ""),
        )
        for item in read_change_log(workspace, rel)
    }
    logged = 0
    for block in parsed.blocks:
        commit_from, commit_to, pr = _parse_errata_commits(block.meta)
        block_branch, block_worktree = _parse_errata_provenance(block.provenance)
        key = (rel, block.superseded, block.current, block.date or date, "errata_migration")
        if key not in existing:
            append_change_unlocked(workspace, build_change_record(
                page=rel,
                old_text=block.superseded,
                new_text=block.current,
                date=block.date or date,
                commit_from=commit_from,
                commit_to=commit_to,
                pr=pr,
                branch=block_branch or branch,
                worktree=block_worktree or worktree,
                timestamp=timestamp,
                reason="errata_migration",
            ))
            existing.add(key)
        logged += 1
    write_page_unlocked(workspace, rel, new_text)
    return logged


def apply_living_update_unlocked(
    workspace: Path,
    rel: str,
    *,
    old_text: str,
    new_text: str,
    date: str,
    commit_from: str,
    commit_to: str,
    pr: int | None,
    branch: str,
    worktree: str,
    timestamp: str,
) -> bool:
    path = resolve_page_path(workspace, rel)
    if path is None:
        raise FileNotFoundError(rel)
    before = path.read_text(encoding="utf-8")
    parsed = split_page(before, rel=rel)
    updated = replace_claim_in_page(parsed.original, old_text, new_text)
    if updated == parsed.original:
        return False
    if parsed.extra:
        updated = updated.rstrip() + "\n\n" + parsed.extra.lstrip("\n")
        if not updated.endswith("\n"):
            updated += "\n"
    if parsed.blocks:
        updated = updated.rstrip() + "\n\n" + "".join(
            block.raw if block.raw.endswith("\n") else block.raw + "\n"
            for block in parsed.blocks
        )
    if not change_already_logged(
        workspace,
        page=rel,
        old_text=old_text,
        new_text=new_text,
        commit_from=commit_from,
        commit_to=commit_to,
        reason="health_pass",
    ):
        append_change_unlocked(workspace, build_change_record(
            page=rel,
            old_text=old_text,
            new_text=new_text,
            date=date,
            commit_from=commit_from,
            commit_to=commit_to,
            pr=pr,
            branch=branch,
            worktree=worktree,
            timestamp=timestamp,
            reason="health_pass",
        ))
    write_page_unlocked(workspace, rel, updated)
    return True


def apply_decision_update_unlocked(
    workspace: Path,
    rel: str,
    *,
    old_text: str,
    new_text: str,
    date: str,
    commit_from: str,
    commit_to: str,
    pr: int | None,
    branch: str,
    worktree: str,
    timestamp: str,
) -> bool:
    path = resolve_page_path(workspace, rel)
    if path is None:
        raise FileNotFoundError(rel)
    before = path.read_text(encoding="utf-8")
    target = find_superseding_page(workspace, rel, new_text)
    already = change_already_logged(
        workspace,
        page=rel,
        old_text=old_text,
        new_text=new_text,
        commit_from=commit_from,
        commit_to=commit_to,
        reason="decision_superseded",
    )
    current_pointer = superseded_pointer(before)
    if already and (not target or current_pointer == target):
        return False
    if not already:
        append_change_unlocked(workspace, build_change_record(
            page=rel,
            old_text=old_text,
            new_text=new_text,
            date=date,
            commit_from=commit_from,
            commit_to=commit_to,
            pr=pr,
            branch=branch,
            worktree=worktree,
            timestamp=timestamp,
            reason="decision_superseded",
        ))
    if target and current_pointer != target:
        write_page_unlocked(workspace, rel, _set_superseded_pointer(before, target))
    return True


def _set_superseded_pointer(text: str, target: str) -> str:
    line = f"Superseded by [[{target}]]"
    if superseded_pointer(text) == target:
        return text
    if superseded_pointer(text):
        out = []
        replaced = False
        for raw in text.splitlines(keepends=True):
            if not replaced and _SUPERSEDED_POINTER.match(raw.strip()):
                if raw.endswith("\r\n"):
                    ending = "\r\n"
                elif raw.endswith("\n"):
                    ending = "\n"
                elif raw.endswith("\r"):
                    ending = "\r"
                else:
                    ending = ""
                out.append(line + ending)
                replaced = True
            else:
                out.append(raw)
        return "".join(out)
    return add_superseded_pointer(text, target)


def reconcile_decision_pointer_unlocked(workspace: Path, rel: str) -> bool:
    """Add or refresh a decision pointer once a newer decision page exists."""
    path = resolve_page_path(workspace, rel)
    if path is None:
        return False
    before = path.read_text(encoding="utf-8")
    if not is_decision_record(rel, before):
        return False
    history = read_change_log(workspace, rel)
    if not history:
        return False
    latest = str(history[-1].get("new_text") or "")
    target = find_superseding_page(workspace, rel, latest)
    if not target or superseded_pointer(before) == target:
        return False
    write_page_unlocked(workspace, rel, _set_superseded_pointer(before, target))
    return True


def latest_logged_statement(workspace: Path, rel: str) -> str:
    history = read_change_log(workspace, rel)
    if not history:
        return ""
    return str(history[-1].get("new_text") or "")
