"""Immutable companion pages, dated errata blocks, and claim matching.

Original page bytes are never rewritten. Errata blocks are appended with
an atomic replace. Claim matching is token-bounded so short code tokens
cannot mint a false errata.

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
    """Dated errata block. Provenance stays on its own line so paths with ')' parse."""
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
    j = 0
    while j < len(rest):
        line = rest[j].rstrip("\r\n")
        if line.strip() == "":
            j += 1
            continue
        head = _ERRATA_HEAD.match(line)
        if not head:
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
            j += 1
    return ParsedPage(
        rel=rel,
        original=original,
        original_bytes=original.encode("utf-8"),
        blocks=blocks,
        full_bytes=text.encode("utf-8"),
    )


def _strip_frontmatter(text: str) -> str:
    if not text.startswith("---"):
        return text
    end = text.find("\n---", 3)
    if end == -1:
        return text
    rest = text[end + 4:]
    return rest[1:] if rest.startswith("\n") else rest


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


def write_bytes_atomic(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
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


def append_errata_block_unlocked(
    workspace: Path,
    rel: str,
    block: str,
) -> ParsedPage:
    """Append one errata block. Caller must already hold the store lock."""
    path = resolve_page_path(workspace, rel)
    if path is None:
        raise FileNotFoundError(rel)
    before = path.read_bytes()
    parsed = split_page(before.decode("utf-8"), rel=rel)
    original = parsed.original_bytes
    if before[:len(original)] != original:
        raise RuntimeError(f"companion page prefix drifted before append: {rel}")
    addition = _lf_bytes(block)
    if before and not before.endswith(b"\n"):
        new = before + b"\n\n" + addition
    elif before.endswith(b"\n\n") or not before:
        new = before + addition
    else:
        new = before + b"\n" + addition
    if new[:len(before)] != before or new[:len(original)] != original:
        raise RuntimeError(f"errata append would rewrite existing page bytes: {rel}")
    write_bytes_atomic(path, new)
    after = path.read_bytes()
    if after[:len(original)] != original or after[:len(before)] != before:
        write_bytes_atomic(path, before)
        raise RuntimeError(f"refusing to keep a mutated companion page: {rel}")
    return split_page(after.decode("utf-8"), rel=rel)


def append_errata_block(
    workspace: Path,
    rel: str,
    block: str,
    *,
    rebuild: bool = False,
) -> ParsedPage:
    """Append one errata block via temp file + replace. Original bytes stay a prefix."""
    with store_lock(workspace):
        parsed = append_errata_block_unlocked(workspace, rel, block)
    if rebuild:
        from switchbay.project_kg_health_view import rebuild_current_state
        rebuild_current_state(workspace)
    return parsed
