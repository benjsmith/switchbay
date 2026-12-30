"""Deterministic wiki health checks.

Finds links that no longer reach anything, and extracted figures or
tables whose data is gone:

* every `[[wikilink]]` and markdown file link on a wiki page resolves;
* every `(vault:...)` citation names a file under `vault/`;
* every extracted figure page (`type: figure`) has its image under
  `wiki/figures/_assets/`, and a PNG there is a real PNG;
* every extracted table page (`type: extracted-table`) carries its
  table, and a snapshot page has its full rows in `.curator/tables.db`.

Resolution follows the rules the rest of the stack already uses, so the
checker does not call a link broken that the app or curiosity-engine
would open:

* curiosity-engine `sweep.py scan`: a wikilink target, lowercased with
  spaces turned into hyphens, matches a page stem anywhere in the wiki;
* the app's wiki-page opener: the target may also be a wiki-relative
  path or a page title, with or without its `[con] `-style prefix;
* curiosity-engine `figures.py check`: a figure's `asset` field names a
  file in `figures/_assets/`, and caption-only figures have no asset;
* `sweep.py scan` citations: `vault:vault/x` and `vault:x` are the same
  file, and a "path" with no file extension is a placeholder.

Links inside fenced code blocks, inline code and HTML comments are not
links and are skipped.

Every finding carries a confidence. `high` means the target is plainly
gone. `low` marks what a parser cannot settle: heading anchors,
placeholder-looking targets, links that leave the workspace. Only low
findings are sent to a model to confirm or dismiss.

The index is built once with a full scan, then updated per changed
file: a changed page is parsed again, and only the pages whose links
could resolve to a changed path are checked again.
"""

from __future__ import annotations

import bisect
import difflib
import hashlib
import os
import re
import sqlite3
import time
import urllib.parse
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

SCHEMA_VERSION = 1

# Folders inside wiki/ that hold no pages. Their files are still indexed,
# since figures and embeds point at them.
_SKIP_PAGE_PARTS = {"_assets", "_archive", "_suspect"}
# App folders a [[prefix:slug]] wikilink can name.
_SPECIAL_LINK_DIRS = {
    "slideshow": ("slideshows", "decks"),
    "report": ("reports",),
    "worksheet": ("worksheets",),
}
WATCHED_DIRS = ("wiki", "vault", "slideshows", "decks", "reports", "worksheets")

_FM_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
_FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_BLOCK_ID = re.compile(r"(?:^|\s)\^([A-Za-z0-9-]+)[ \t]*$")
_INLINE_CODE = re.compile(r"(?P<t>`+)(?!`)(.+?)(?<!`)(?P=t)(?!`)")
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
_WIKILINK = re.compile(r"(!?)\[\[([^\[\]\n]+?)\]\]")
# [text](dest "title"): one level of brackets in the text and one level
# of parentheses in the destination, as CommonMark allows.
_MD_LINK = re.compile(
    r"(!?)\[((?:[^\[\]\n]|\[[^\[\]\n]*\])*)\]\(\s*"
    r"(<[^>\n]*>|(?:[^()\s]|\([^()\s]*\))*)"
    r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\)))?\s*\)"
)
_REF_DEF = re.compile(r"^ {0,3}\[([^\]^][^\]]*)\]:[ \t]*(<[^>\n]*>|\S+)", re.M)
_HTML_SRC = re.compile(
    r"<(?:img|a|source|video|audio)\b[^>]*?\s(?:src|href)\s*=\s*(?P<q>[\"'])([^\"'\n]+)(?P=q)",
    re.I,
)
_VAULT_CITE = re.compile(r"\(vault:([^)\s]+)\)")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
_TABLE_DELIM = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)+\|?\s*$")
_TITLE_PREFIX = re.compile(r"^\[[A-Za-z]{2,5}\]\s*")
_FILE_EXT = re.compile(r"\.([A-Za-z0-9]{1,6})$")
_PLACEHOLDER = re.compile(r"[<>{}*]|\.\.\.|…")
_PLACEHOLDER_WORDS = {
    "page", "pages", "link", "target", "wikilink", "stem", "slug", "x",
    "foo", "bar", "baz", "example", "name", "title", "path", "file",
    "page-name", "page-stem", "some-page", "other-page",
}
_TEMPLATE_STEMS = {"schema", "prompts", "readme", "claude", "agents", "template"}
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

KIND_LABELS = {
    "broken_wikilink": "wikilinks to a page that does not exist",
    "broken_embed": "embeds of a file that does not exist",
    "broken_file_link": "file links to a path that does not exist",
    "missing_anchor": "links to a heading or block that is not on the page",
    "missing_vault_file": "citations of a vault file that does not exist",
    "vault_missing": "pages citing vault files in a workspace with no vault folder",
    "figure_no_asset": "figure pages with no asset field",
    "figure_asset_missing": "figure pages whose image is missing",
    "figure_asset_unreadable": "figure images that are empty or not a PNG",
    "figure_no_embed": "figure pages that do not embed their image",
    "table_missing": "extracted table pages with no table",
    "table_rows_missing": "snapshot table pages whose full rows are not in tables.db",
}


def norm_stem(s: str) -> str:
    """curiosity-engine's wikilink key: lowercase, whitespace to hyphens."""
    return re.sub(r"\s+", "-", s.strip().lower())


def _norm_title(s: str) -> str:
    s = s.strip().strip("\"'").strip()
    return re.sub(r"\s+", " ", s).lower()


def _figure_body_embeds(page: Page, asset: str) -> bool:
    """True when the figure page embeds its asset (wikilink, markdown, or img)."""
    name = asset.replace("\\", "/").rsplit("/", 1)[-1].lower()
    stem_path = f"figures/_assets/{name}"
    for link in page.links:
        raw = (link.raw or "").lower()
        target = (link.target or "").lower()
        if link.kind in ("embed", "image", "file", "html"):
            if name in raw or name in target or stem_path in raw or stem_path in target:
                return True
        if name in raw and ("![[" in raw or "![" in raw or "<img" in raw or "<svg" in raw):
            return True
    return False


def anchor_key(s: str) -> str:
    """One key for a heading however a link spells it: Obsidian keeps the
    heading text, GitHub-style anchors lowercase and hyphenate it."""
    s = urllib.parse.unquote(s).strip().lower()
    s = re.sub(r"[*_`\[\]()]", "", s)
    s = re.sub(r"[^\w]+", "-", s, flags=re.U)
    return s.strip("-")


@dataclass
class Link:
    kind: str          # wikilink | embed | file | image | ref | html | vault
    raw: str           # as written
    line: int
    target: str = ""   # wikilinks: target without display text or anchor
    anchor: str = ""


@dataclass
class Page:
    rel: str
    mtime_ns: int = 0
    size: int = 0
    fm_type: str = ""
    title: str = ""
    aliases: tuple[str, ...] = ()
    fm: dict[str, Any] = field(default_factory=dict)
    links: list[Link] = field(default_factory=list)
    anchors: frozenset[str] = frozenset()
    block_ids: frozenset[str] = frozenset()
    table_rows: int = -1   # data rows in the first GFM table; -1 if none


@dataclass
class Finding:
    kind: str
    page: str          # wiki-relative path
    target: str
    line: int
    confidence: str    # "high" or "low"
    reason: str
    suggestion: str = ""
    id: str = ""

    @property
    def ambiguous(self) -> bool:
        return self.confidence != "high"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["ambiguous"] = self.ambiguous
        return d


def finding_id(kind: str, page: str, target: str, n: int) -> str:
    """Stable across edits that only move the link to another line."""
    h = hashlib.sha1(f"{kind}\0{page}\0{target}\0{n}".encode("utf-8"))
    return h.hexdigest()[:16]


# parsing ------------------------------------------------------------


def parse_frontmatter(text: str) -> tuple[dict[str, Any], int]:
    """A flat YAML subset: `key: value`, inline `[a, b]` lists and
    `- item` block lists. Returns (fields, characters consumed).

    Full YAML costs tens of seconds over 27,000 pages, and the keys read
    here are all flat."""
    m = _FM_RE.match(text)
    if not m:
        return {}, 0
    out: dict[str, Any] = {}
    key: str | None = None
    for line in m.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = re.match(r"^\s*-\s+(.*)$", line)
        if key is not None and item:
            cur = out.get(key)
            if isinstance(cur, list):
                cur.append(_unquote(item.group(1).strip()))
            continue
        km = re.match(r"^([A-Za-z_][\w\-]*)\s*:\s*(.*)$", line)
        if not km:
            key = None
            continue
        key, val = km.group(1), km.group(2).strip()
        if val == "":
            out[key] = []
            continue
        if val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            out[key] = [_unquote(v.strip()) for v in _split_inline(inner)] if inner else []
            key = None
        else:
            out[key] = _unquote(val)
            key = None
    return out, m.end()


def _unquote(v: str) -> str:
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def _split_inline(s: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    quote = ""
    for ch in s:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch == ",":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return [p for p in parts if p.strip()]


def _blank(s: str) -> str:
    """Same length and newlines; everything else a space."""
    return re.sub(r"[^\n]", " ", s)


def mask_code(body: str) -> str:
    """Blank out fenced code, inline code and HTML comments so links in
    them are not seen. Offsets and line numbers are unchanged."""
    out: list[str] = []
    fence: str | None = None
    for ln in body.split("\n"):
        if fence is None:
            m = _FENCE_OPEN.match(ln)
            if m:
                fence = m.group(1)
                out.append(_blank(ln))
                continue
            out.append(_INLINE_CODE.sub(lambda mm: _blank(mm.group(0)), ln))
            continue
        out.append(_blank(ln))
        s = ln.strip()
        indent = len(ln) - len(ln.lstrip(" "))
        if s and indent <= 3 and set(s) == {fence[0]} and len(s) >= len(fence):
            fence = None
    masked = "\n".join(out)
    masked = _HTML_COMMENT.sub(lambda mm: _blank(mm.group(0)), masked)
    # \[ and \] are escaped literals, not link brackets.
    return re.sub(r"\\[\[\]]", "  ", masked)


def parse_page(rel: str, text: str, mtime_ns: int = 0, size: int = 0) -> Page:
    fm, fm_end = parse_frontmatter(text)
    page = Page(rel=rel, mtime_ns=mtime_ns, size=size, fm=fm)
    page.fm_type = str(fm.get("type") or "").strip().lower()
    title = fm.get("title")
    page.title = title if isinstance(title, str) else ""
    aliases = fm.get("aliases") or fm.get("alias") or []
    if isinstance(aliases, str):
        aliases = [aliases]
    page.aliases = tuple(a for a in aliases if isinstance(a, str) and a.strip())

    starts = [0] + [m.end() for m in re.finditer("\n", text)]

    def line_at(pos: int) -> int:
        return bisect.bisect_right(starts, pos)

    links: list[Link] = []
    # Wikilinks in frontmatter are properties, and Obsidian resolves them.
    for m in _WIKILINK.finditer(text, 0, fm_end):
        links.append(_wikilink(m, line_at(m.start())))
    masked = mask_code(text[fm_end:])
    off = fm_end
    for m in _WIKILINK.finditer(masked):
        links.append(_wikilink(m, line_at(off + m.start())))
    work = _WIKILINK.sub(lambda mm: _blank(mm.group(0)), masked)
    for m in _MD_LINK.finditer(work):
        dest = _angle(m.group(3).strip())
        if dest:
            kind = "image" if m.group(1) else "file"
            links.append(Link(kind, dest, line_at(off + m.start())))
    work = _MD_LINK.sub(lambda mm: _blank(mm.group(0)), work)
    for m in _REF_DEF.finditer(work):
        dest = _angle(m.group(2).strip())
        if dest:
            links.append(Link("ref", dest, line_at(off + m.start())))
    for m in _HTML_SRC.finditer(work):
        links.append(Link("html", m.group(2).strip(), line_at(off + m.start())))
    for m in _VAULT_CITE.finditer(work):
        links.append(Link("vault", m.group(1).strip(), line_at(off + m.start())))
    page.links = links

    anchors: set[str] = set()
    blocks: set[str] = set()
    rows = -1
    mlines = masked.split("\n")
    for i, ln in enumerate(mlines):
        h = _HEADING.match(ln)
        if h:
            anchors.add(anchor_key(h.group(2)))
        b = _BLOCK_ID.search(ln)
        if b:
            blocks.add(b.group(1).lower())
        if rows < 0 and i > 0 and "|" in mlines[i - 1] and _TABLE_DELIM.match(ln):
            n = 0
            for nxt in mlines[i + 1:]:
                if "|" not in nxt or not nxt.strip():
                    break
                n += 1
            rows = n
    for m in re.finditer(r"\bid\s*=\s*[\"']([^\"']+)[\"']", masked):
        anchors.add(anchor_key(m.group(1)))
    page.anchors = frozenset(anchors)
    page.block_ids = frozenset(blocks)
    page.table_rows = rows
    return page


def _angle(dest: str) -> str:
    if dest.startswith("<") and dest.endswith(">"):
        return dest[1:-1].strip()
    return dest


def _wikilink(m: re.Match[str], line: int) -> Link:
    inner = m.group(2)
    target = inner.split("|", 1)[0]
    # Inside a markdown table the pipe is escaped: [[page\|label]].
    if target.endswith("\\"):
        target = target[:-1]
    anchor = ""
    if "#" in target:
        target, anchor = target.split("#", 1)
    kind = "embed" if m.group(1) else "wikilink"
    return Link(kind, inner, line, target.strip(), anchor.strip())


def _stem_of(rel: str) -> str:
    name = rel.rsplit("/", 1)[-1]
    return name[:-3] if name.lower().endswith(".md") else name


def _join(page_rel: str, target: str) -> str | None:
    """A target relative to the linking page's folder, as a lowercase
    wiki-relative path, or None when it climbs out of the wiki."""
    base = page_rel.rsplit("/", 1)[0] if "/" in page_rel else ""
    joined = os.path.normpath(os.path.join(base, target)).replace(os.sep, "/")
    if joined == ".." or joined.startswith("../"):
        return None
    return joined.lower()


def _variants(stem: str) -> list[str]:
    s = stem.replace("_", "-")
    out = [s, re.sub(r"-+", "-", s), norm_stem(_TITLE_PREFIX.sub("", stem))]
    out.append(s[:-1] if s.endswith("s") else s + "s")
    if s.endswith("ies"):
        out.append(s[:-3] + "y")
    return [v for v in dict.fromkeys(out) if v and v != stem]


def _is_table_page(page: Page) -> bool:
    if page.fm_type == "extracted-table":
        return True
    return bool(page.fm.get("extracted_from")) and "table_index" in page.fm


AddFn = Callable[..., None]


# the index ----------------------------------------------------------


class WikiIndex:
    """What the checker needs to resolve any link without touching the
    disk: each page's links, every page stem, title and path, every file
    name under wiki/ and vault/, and which pages looked up which key, so
    a changed path re-checks only the pages that could resolve to it."""

    def __init__(self, workspace: Path):
        from . import project_kg
        coding = Path(workspace)
        self.workspace = project_kg.ce_workspace(coding)
        self.wiki = self.workspace / "wiki"
        self.vault = self.workspace / "vault"
        self.tables_db = self.workspace / ".curator" / "tables.db"
        self._reset()

    def _reset(self) -> None:
        self.pages: dict[str, Page] = {}
        self.files: dict[str, str] = {}          # lowercase rel -> rel
        self.dirs: set[str] = set()              # lowercase rel dirs
        self.by_name: dict[str, set[str]] = {}   # lowercase name -> rels
        self.by_stem: dict[str, set[str]] = {}   # stem key -> page rels
        self.by_title: dict[str, set[str]] = {}  # title key -> page rels
        self.sigs: dict[str, tuple[int, int]] = {}   # non-page rel -> (mtime_ns, size)
        self.vault_files: set[str] | None = None
        self.vault_dirs: set[str] = set()
        self.vault_names: dict[str, set[str]] = {}
        self.table_stems: set[str] | None = None
        self.refs: dict[str, set[str]] = {}      # lookup key -> page rels
        self.page_keys: dict[str, set[str]] = {}
        self.findings: dict[str, list[Finding]] = {}
        self.scanned_at = 0.0

    # walking ------------------------------------------------------------

    @staticmethod
    def _walk(root: Path) -> Iterable[tuple[str, bool]]:
        """(path, is_dir) for everything under root, skipping dot entries."""
        if not root.is_dir():
            return
        stack = [str(root)]
        while stack:
            d = stack.pop()
            try:
                with os.scandir(d) as it:
                    entries = list(it)
            except OSError:
                continue
            for e in entries:
                if e.name.startswith("."):
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                        yield e.path, True
                    elif e.is_file():
                        yield e.path, False
                except OSError:
                    continue

    @staticmethod
    def _rel(path: str | Path, root: Path) -> str | None:
        try:
            rel = Path(path).relative_to(root).as_posix()
        except ValueError:
            return None
        return None if rel == "." else rel

    @staticmethod
    def is_page(rel: str) -> bool:
        if not rel.lower().endswith(".md"):
            return False
        return not any(p in _SKIP_PAGE_PARTS or p.startswith(".") for p in rel.split("/"))

    def _add_file(self, rel: str) -> None:
        self.files[rel.lower()] = rel
        self.by_name.setdefault(rel.rsplit("/", 1)[-1].lower(), set()).add(rel)
        parts = rel.lower().split("/")[:-1]
        for i in range(1, len(parts) + 1):
            self.dirs.add("/".join(parts[:i]))

    def _drop_file(self, rel: str) -> None:
        self.sigs.pop(rel, None)
        if self.files.pop(rel.lower(), None) is None:
            return
        name = rel.rsplit("/", 1)[-1].lower()
        s = self.by_name.get(name)
        if s is not None:
            s.discard(rel)
            if not s:
                del self.by_name[name]

    def page_lookup_keys(self, page: Page) -> set[str]:
        """Every key a link could use to reach this page."""
        rel = page.rel
        low = rel.lower()
        keys = {
            f"stem:{norm_stem(_stem_of(rel))}",
            f"path:{low}",
            f"path:{low[:-3]}",
            f"name:{low.rsplit('/', 1)[-1]}",
        }
        for t in (page.title, *page.aliases):
            if t:
                keys.add(f"title:{_norm_title(t)}")
                keys.add(f"title:{_norm_title(_TITLE_PREFIX.sub('', t.strip()))}")
        return keys

    def _title_keys(self, page: Page) -> set[str]:
        out: set[str] = set()
        for t in (page.title, *page.aliases):
            if t:
                out.add(_norm_title(t))
                out.add(_norm_title(_TITLE_PREFIX.sub("", t.strip())))
        return out

    def _index_page(self, page: Page) -> None:
        self.pages[page.rel] = page
        self.by_stem.setdefault(norm_stem(_stem_of(page.rel)), set()).add(page.rel)
        for k in self._title_keys(page):
            self.by_title.setdefault(k, set()).add(page.rel)

    def _forget_refs(self, rel: str) -> None:
        for k in self.page_keys.pop(rel, set()):
            r = self.refs.get(k)
            if r is not None:
                r.discard(rel)
                if not r:
                    del self.refs[k]

    def _unindex_page(self, rel: str) -> Page | None:
        page = self.pages.pop(rel, None)
        if page is None:
            return None
        sk = norm_stem(_stem_of(rel))
        s = self.by_stem.get(sk)
        if s is not None:
            s.discard(rel)
            if not s:
                del self.by_stem[sk]
        for k in self._title_keys(page):
            s2 = self.by_title.get(k)
            if s2 is not None:
                s2.discard(rel)
                if not s2:
                    del self.by_title[k]
        self._forget_refs(rel)
        self.findings.pop(rel, None)
        return page

    def _read_page(self, rel: str) -> Page | None:
        p = self.wiki / rel
        try:
            st = p.stat()
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        return parse_page(rel, text, st.st_mtime_ns, st.st_size)

    def _load_vault(self) -> None:
        if not self.vault.is_dir():
            self.vault_files = None
            self.vault_dirs = set()
            self.vault_names = {}
            return
        files: set[str] = set()
        dirs: set[str] = set()
        names: dict[str, set[str]] = {}
        for path, is_dir in self._walk(self.vault):
            rel = self._rel(path, self.vault)
            if not rel:
                continue
            if is_dir:
                dirs.add(rel.lower())
                continue
            files.add(rel.lower())
            names.setdefault(rel.rsplit("/", 1)[-1].lower(), set()).add(rel)
        self.vault_files = files
        self.vault_dirs = dirs
        self.vault_names = names

    def _load_tables_db(self) -> None:
        if not self.tables_db.is_file():
            self.table_stems = None
            return
        try:
            conn = sqlite3.connect(f"file:{self.tables_db}?mode=ro", uri=True, timeout=2)
            try:
                rows = conn.execute(
                    "SELECT DISTINCT table_stem FROM _extracted_tables",
                ).fetchall()
            finally:
                conn.close()
        except sqlite3.Error:
            # No _extracted_tables yet: nothing has been promoted.
            self.table_stems = set()
            return
        self.table_stems = {str(r[0]) for r in rows}

    # scans --------------------------------------------------------------

    def full_scan(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        self._reset()
        for path, is_dir in self._walk(self.wiki):
            rel = self._rel(path, self.wiki)
            if rel and not is_dir:
                self._add_file(rel)
                if not self.is_page(rel):
                    self._note_sig(rel)
            elif rel:
                self.dirs.add(rel.lower())
        for rel in list(self.files.values()):
            if self.is_page(rel):
                page = self._read_page(rel)
                if page is not None:
                    self._index_page(page)
        self._load_vault()
        self._load_tables_db()
        t1 = time.perf_counter()
        for rel in list(self.pages):
            self._check_page(rel)
        self.scanned_at = time.time()
        return {
            "pages": len(self.pages), "files": len(self.files),
            "index_s": round(t1 - t0, 3),
            "check_s": round(time.perf_counter() - t1, 3),
        }

    def apply_changes(self, paths: Iterable[str | Path]) -> dict[str, Any]:
        """Bring the index up to date for these absolute paths (created,
        changed, moved or gone) and re-check only the pages they can
        affect. Returns the pages re-checked."""
        t0 = time.perf_counter()
        keys: set[str] = set()
        recheck: set[str] = set()
        vault_touched = False
        tables_changed = False
        for raw in paths:
            p = Path(raw)
            if p.parent == self.tables_db.parent and p.name.startswith("tables.db"):
                tables_changed = True
                continue
            rel = self._rel(p, self.wiki)
            if rel is not None:
                if any(part.startswith(".") for part in rel.split("/")):
                    continue
                self._apply_wiki_path(rel, keys, recheck)
                continue
            if p == self.wiki:
                self._apply_wiki_path("", keys, recheck)
                continue
            vrel = self._rel(p, self.vault)
            if vrel is not None or p == self.vault:
                vault_touched = True
                continue
            srel = self._rel(p, self.workspace)
            if srel:
                parts = srel.split("/")
                for kind, dirs in _SPECIAL_LINK_DIRS.items():
                    if parts[0] in dirs and len(parts) > 1:
                        keys.add(f"special:{kind}:{parts[1].lower()}")
                keys.add(f"wsfile:{srel.lower()}")
        if vault_touched:
            self._apply_vault_change(keys)
        if tables_changed:
            self._load_tables_db()
            keys.add("tablesdb:")
        for k in keys:
            recheck.update(self.refs.get(k, ()))
        recheck &= set(self.pages)
        for rel in recheck:
            self._check_page(rel)
        return {"rechecked": sorted(recheck), "s": round(time.perf_counter() - t0, 4)}

    def _apply_vault_change(self, keys: set[str]) -> None:
        """Reload the vault listing and queue the lookup keys of what
        changed in it. A vault folder event names the folder, not the
        file, so the listing is compared with the one before: a page is
        checked again only when a path it cites appeared or went away, or
        when the vault folder itself appeared or was removed."""
        before_files, before_dirs = self.vault_files, self.vault_dirs
        self._load_vault()
        if (before_files is None) != (self.vault_files is None):
            keys.add("vaultdir:")
            return
        changed = (
            (before_files or set()) ^ (self.vault_files or set())
        ) | (before_dirs ^ self.vault_dirs)
        for path in changed:
            keys.add(f"vault:{path}")
            keys.add(f"vault:vault/{path}")

    def _apply_wiki_path(self, rel: str, keys: set[str], recheck: set[str]) -> None:
        p = self.wiki / rel if rel else self.wiki
        if p.is_dir() or (not p.exists() and (rel.lower() in self.dirs or not rel)):
            # A folder changed (moved, deleted, created): reconcile every
            # file under it. Folder events can arrive without one event
            # per file inside, so this cannot rely on file events.
            prefix = (rel.lower() + "/") if rel else ""
            known = [r for k, r in self.files.items() if k.startswith(prefix)]
            on_disk = []
            if p.is_dir():
                for path, is_dir in self._walk(p):
                    r = self._rel(path, self.wiki)
                    if r and not is_dir:
                        on_disk.append(r)
                    elif r:
                        self.dirs.add(r.lower())
            else:
                self.dirs = {d for d in self.dirs if not (d == rel.lower() or d.startswith(prefix))}
            for r in dict.fromkeys(known + on_disk):
                if self._unchanged(r):
                    continue
                self._apply_wiki_file(r, keys, recheck)
            return
        self._apply_wiki_file(rel, keys, recheck)

    def _note_sig(self, rel: str) -> None:
        """Remember a non-page file's size and modification time."""
        try:
            st = os.stat(self.wiki / rel)
        except OSError:
            self.sigs.pop(rel, None)
            return
        self.sigs[rel] = (st.st_mtime_ns, st.st_size)

    def _unchanged(self, rel: str) -> bool:
        """A file the index already holds, still on disk with the size and
        modification time it was read with. A folder event can list
        thousands of files of which none changed; those are not read again."""
        known = self.files.get(rel.lower())
        if known != rel:
            return False
        try:
            st = os.stat(self.wiki / rel)
        except OSError:
            return False
        page = self.pages.get(rel)
        if page is not None:
            return (page.mtime_ns, page.size) == (st.st_mtime_ns, st.st_size)
        if self.is_page(rel):
            return False
        return self.sigs.get(rel) == (st.st_mtime_ns, st.st_size)

    def _apply_wiki_file(self, rel: str, keys: set[str], recheck: set[str]) -> None:
        low = rel.lower()
        old = self.pages.get(rel)
        if old is not None:
            keys.update(self.page_lookup_keys(old))
        keys.add(f"path:{low}")
        keys.add(f"name:{low.rsplit('/', 1)[-1]}")
        if low.endswith(".md"):
            keys.add(f"path:{low[:-3]}")
            keys.add(f"stem:{norm_stem(_stem_of(rel))}")
        parts = low.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            keys.add(f"dir:{'/'.join(parts[:i])}")
        if not (self.wiki / rel).is_file():
            self._drop_file(rel)
            self._unindex_page(rel)
            return
        self._add_file(rel)
        if not self.is_page(rel):
            self._note_sig(rel)
        if self.is_page(rel):
            self._unindex_page(rel)
            page = self._read_page(rel)
            if page is not None:
                self._index_page(page)
                keys.update(self.page_lookup_keys(page))
                recheck.add(rel)

    # checks -------------------------------------------------------------

    def _register(self, page_rel: str, keys: Iterable[str]) -> None:
        mine = self.page_keys.setdefault(page_rel, set())
        for k in keys:
            mine.add(k)
            self.refs.setdefault(k, set()).add(page_rel)

    def _check_page(self, rel: str) -> None:
        page = self.pages.get(rel)
        if page is None:
            return
        self._forget_refs(rel)
        out: list[Finding] = []
        seen: dict[tuple[str, str], int] = {}

        def add(kind: str, target: str, line: int, conf: str, reason: str,
                suggestion: str = "") -> None:
            n = seen.get((kind, target), 0)
            seen[(kind, target)] = n + 1
            out.append(Finding(kind, rel, target, line, conf, reason, suggestion,
                               finding_id(kind, rel, target, n)))

        template = _stem_of(rel).lower() in _TEMPLATE_STEMS
        vault_flagged = False
        for link in page.links:
            if link.kind not in ("wikilink", "embed", "vault") and link.raw.lower().startswith("vault:"):
                link = Link("vault", link.raw[6:], link.line)
            if link.kind in ("wikilink", "embed"):
                self._check_wikilink(page, link, add, template)
            elif link.kind == "vault":
                if "." not in link.raw.rsplit("/", 1)[-1]:
                    continue
                if self.vault_files is None:
                    self._register(rel, ["vaultdir:"])
                    if not vault_flagged:
                        vault_flagged = True
                        add("vault_missing", "vault/", link.line, "low",
                            "the page cites vault files and the workspace has no vault folder")
                    continue
                self._check_vault(page, link, add)
            else:
                self._check_file_link(page, link, add, template)
        self._check_figure(page, add)
        self._check_table(page, add)
        if out:
            self.findings[rel] = out
        else:
            self.findings.pop(rel, None)

    def resolve_page(self, target: str, page: Page) -> tuple[set[str], list[str]]:
        """Pages a wikilink target opens, and the keys it looked up."""
        t = urllib.parse.unquote(target).strip()
        low = t.lower()
        while low.startswith("./"):
            low = low[2:]
        low = low.lstrip("/")
        if low.startswith("wiki/"):
            low = low[5:]
        if low.endswith(".md"):
            low = low[:-3]
        keys: list[str] = []
        hits: set[str] = set()
        if "/" in low:
            for cand in dict.fromkeys([low, _join(page.rel, low)]):
                if not cand:
                    continue
                keys.append(f"path:{cand}.md")
                real = self.files.get(cand + ".md")
                if real in self.pages:
                    hits.add(real)
        if not hits:
            key = norm_stem(low.rsplit("/", 1)[-1])
            keys.append(f"stem:{key}")
            hits |= self.by_stem.get(key, set())
        if not hits:
            for tk in dict.fromkeys([_norm_title(t), _norm_title(_TITLE_PREFIX.sub("", t))]):
                keys.append(f"title:{tk}")
                hits |= self.by_title.get(tk, set())
        return hits, keys

    def _check_wikilink(self, page: Page, link: Link, add: AddFn, template: bool) -> None:
        t = link.target
        low = t.lower()
        prefix = low.split(":", 1)[0] if ":" in low else ""
        if prefix in _SPECIAL_LINK_DIRS:
            slug = low.split(":", 1)[1].strip()
            self._register(page.rel, [f"special:{prefix}:{slug}"])
            if not any((self.workspace / d / slug).exists() for d in _SPECIAL_LINK_DIRS[prefix]):
                add("broken_wikilink", link.raw, link.line, "high",
                    f"no {prefix} named {slug!r} in this workspace")
            return
        if not t:
            if link.anchor:   # [[#Heading]] is the same page
                self._check_anchor(page, link, add)
            return
        broken_kind = "broken_embed" if link.kind == "embed" else "broken_wikilink"
        ext = _FILE_EXT.search(t)
        if ext and ext.group(1).lower() != "md" and not self.resolve_page(t, page)[0]:
            hits, keys = self._resolve_file_like(page, t)
            self._register(page.rel, keys)
            if not hits:
                conf, why = self._confidence(t, template)
                add(broken_kind, link.raw, link.line, conf,
                    why or "no file with that name in the wiki", self._suggest_file(t))
            return
        hits, keys = self.resolve_page(t, page)
        self._register(page.rel, keys)
        if not hits:
            conf, why = self._confidence(t, template)
            folder = t.strip().strip("/").lower()
            if conf == "high" and folder in self.dirs:
                self._register(page.rel, [f"dir:{folder}"])
                conf, why = "low", "the target names a wiki folder, not a page"
            add(broken_kind, link.raw, link.line, conf,
                why or "no page with that name, path or title", self._suggest_page(t))
            return
        if link.anchor and len(hits) == 1:
            target = self.pages.get(next(iter(hits)))
            if target is not None:
                self._check_anchor(target, link, add)

    def _check_anchor(self, target: Page, link: Link, add: AddFn) -> None:
        a = link.anchor
        if a.startswith("^"):
            if a[1:].lower() not in target.block_ids:
                add("missing_anchor", link.raw, link.line, "low",
                    f"block {a} is not on {target.rel}")
            return
        # Obsidian nests headings as #h1#h2; the last one is the target.
        last = a.split("#")[-1]
        if anchor_key(last) and anchor_key(last) not in target.anchors:
            add("missing_anchor", link.raw, link.line, "low",
                f"heading {last!r} is not on {target.rel}")

    def _resolve_file_like(self, page: Page, t: str) -> tuple[set[str], list[str]]:
        low = urllib.parse.unquote(t).strip().lower()
        while low.startswith("./"):
            low = low[2:]
        name = low.rsplit("/", 1)[-1]
        keys = [f"name:{name}"]
        hits: set[str] = set()
        if "/" in low:
            for cand in dict.fromkeys([low.lstrip("/"), _join(page.rel, low)]):
                if not cand:
                    continue
                keys.append(f"path:{cand}")
                if cand in self.files:
                    hits.add(self.files[cand])
        if not hits:
            hits |= self.by_name.get(name, set())
        return hits, keys

    def _check_file_link(self, page: Page, link: Link, add: AddFn, template: bool) -> None:
        raw = link.raw
        if raw.startswith("//"):
            return
        if raw.startswith("#"):
            self._check_hash_link(page, link, add)
            return
        if _SCHEME.match(raw):
            return
        path, _, frag = raw.partition("#")
        path = urllib.parse.unquote(path.split("?", 1)[0]).strip()
        if not path:
            return
        base = (self.wiki / page.rel).parent
        if path.startswith("/"):
            cands = [self.wiki / path.lstrip("/"), self.workspace / path.lstrip("/")]
        else:
            cands = [base / path, self.wiki / path, self.workspace / path]
        if not _FILE_EXT.search(path):
            cands += [Path(str(c) + ".md") for c in cands]
        keys: list[str] = []
        found: Path | None = None
        all_outside = True
        for c in cands:
            c = Path(os.path.normpath(c))
            r = self._rel(c, self.wiki)
            if r is not None:
                all_outside = False
                rl = r.lower()
                keys += [f"path:{rl}", f"name:{rl.rsplit('/', 1)[-1]}", f"dir:{rl}"]
                if rl in self.files:
                    found = self.wiki / self.files[rl]
                    break
                if rl in self.dirs:
                    found = c
                    break
                continue
            vr = self._rel(c, self.vault)
            if vr is not None:
                all_outside = False
                keys.append(f"vault:{vr.lower()}")
                if self.vault_files is not None and (
                        vr.lower() in self.vault_files or vr.lower() in self.vault_dirs):
                    found = c
                    break
                continue
            sr = self._rel(c, self.workspace)
            if sr is not None:
                all_outside = False
                keys.append(f"wsfile:{sr.lower()}")
            if c.exists():
                found = c
                break
        if found is None and "/" not in path:
            # A bare file name: Obsidian's shortest-path links resolve it
            # anywhere in the wiki when the name is unique.
            name = path.lower()
            keys.append(f"name:{name}")
            hits = self.by_name.get(name) or (
                self.by_name.get(name + ".md") if not _FILE_EXT.search(path) else None)
            if hits:
                found = self.wiki / sorted(hits)[0]
        self._register(page.rel, keys)
        if found is None:
            if all_outside:
                add("broken_file_link", raw, link.line, "low",
                    "the link points outside the workspace; the file may exist on another machine")
                return
            conf, why = self._confidence(path, template)
            add("broken_file_link", raw, link.line, conf, why or "no file at that path",
                self._suggest_file(path))
            return
        if frag and found.suffix.lower() == ".md":
            r = self._rel(found, self.wiki)
            target = self.pages.get(r) if r else None
            if target is not None:
                self._check_anchor(target, Link("file", raw, link.line, anchor=frag), add)

    def _check_hash_link(self, page: Page, link: Link, add: AddFn) -> None:
        frag = link.raw[1:]
        if "=" not in frag:
            if frag:
                self._check_anchor(page, Link("file", link.raw, link.line, anchor=frag), add)
            return
        # App routes: #page=<slug>, #file=<workspace path>.
        key, _, val = frag.partition("=")
        val = urllib.parse.unquote(val).strip()
        if key == "page" and val:
            hits, keys = self.resolve_page(val, page)
            self._register(page.rel, keys)
            if not hits:
                add("broken_file_link", link.raw, link.line, "high",
                    "no page with that name", self._suggest_page(val))
        elif key == "file" and val and ".." not in val.split("/"):
            self._register(page.rel, [f"wsfile:{val.lower()}", f"path:{val.lower().removeprefix('wiki/')}"])
            if not (self.workspace / val).exists():
                add("broken_file_link", link.raw, link.line, "high",
                    "no file at that workspace path")

    def _check_vault(self, page: Page, link: Link, add: AddFn) -> None:
        path = urllib.parse.unquote(link.raw.strip())
        name = path.rsplit("/", 1)[-1]
        if "." not in name:
            return
        low = path.lower()
        alt = low[len("vault/"):] if low.startswith("vault/") else low
        self._register(page.rel, [f"vault:{low}", f"vault:{alt}", "vaultdir:"])
        files = self.vault_files or set()
        if low in files or alt in files:
            return
        same = self.vault_names.get(name.lower())
        sugg = f"(vault:{sorted(same)[0]})" if same else ""
        add("missing_vault_file", link.raw, link.line, "high", f"no file at vault/{alt}", sugg)

    def _check_figure(self, page: Page, add: AddFn) -> None:
        fm = page.fm
        is_figure = page.fm_type in ("figure", "extracted-figure") or (
            page.rel.lower().startswith("figures/") and "asset" in fm)
        if not is_figure:
            return
        origin = str(fm.get("origin") or "").strip().lower()
        method = str(fm.get("extraction_method") or "").strip().lower()
        asset_raw = fm.get("asset")
        asset = asset_raw.strip() if isinstance(asset_raw, str) else ""
        # figures.py check: caption-only figures have no image by design.
        if origin in ("caption-text", "caption_text") or (not asset and method.startswith("caption")):
            return
        if not asset:
            add("figure_no_asset", "asset", 1, "high", "the figure page has no asset field")
            return
        rel = f"figures/_assets/{asset}".lower()
        self._register(page.rel, [f"path:{rel}", f"name:{asset.lower().rsplit('/', 1)[-1]}"])
        real = self.files.get(rel)
        if real is None:
            if (self.workspace / "assets" / "figures" / asset).is_file():
                add("figure_asset_missing", asset, 1, "low",
                    "the image is only in the old assets/figures/ folder")
            else:
                add("figure_asset_missing", asset, 1, "high", f"no file at wiki/figures/_assets/{asset}")
            return
        if not _figure_body_embeds(page, asset):
            add("figure_no_embed", asset, 1, "high",
                "the figure page does not embed its image")
        suffix = asset.lower().rsplit(".", 1)[-1] if "." in asset else ""
        if suffix == "svg":
            try:
                head = (self.wiki / real).read_text(encoding="utf-8", errors="replace")[:200].lstrip()
            except OSError:
                head = ""
            if "<svg" not in head.lower():
                add("figure_asset_unreadable", asset, 1, "high",
                    "the image file is empty" if not head else "the image file is not an SVG")
            return
        if suffix != "png":
            return
        try:
            with open(self.wiki / real, "rb") as fh:
                head_b = fh.read(8)
        except OSError:
            head_b = b""
        if head_b != _PNG_MAGIC:
            add("figure_asset_unreadable", asset, 1, "high",
                "the image file is empty" if not head_b else "the image file is not a PNG")

    def _check_table(self, page: Page, add: AddFn) -> None:
        if not _is_table_page(page):
            return
        stem = _stem_of(page.rel)
        self._register(page.rel, ["tablesdb:"])
        snapshot = str(page.fm.get("is_snapshot") or "").strip().lower() == "true"
        try:
            declared = int(str(page.fm.get("row_count") or "-1"))
        except ValueError:
            declared = -1
        in_db = self.table_stems is not None and stem in self.table_stems
        if page.table_rows < 0 or (page.table_rows == 0 and declared > 0):
            why = ("the page has no table rows; tables.db still has them" if in_db
                   else "the page has no table rows, and tables.db has none for it")
            add("table_missing", stem, 1, "high", why)
            return
        if snapshot and not in_db:
            if self.table_stems is None:
                add("table_rows_missing", stem, 1, "low",
                    "a snapshot page, and the workspace has no tables.db for its full rows")
            else:
                add("table_rows_missing", stem, 1, "high",
                    "a snapshot page whose full rows are not in tables.db")

    # helpers ------------------------------------------------------------

    @staticmethod
    def _confidence(target: str, template: bool) -> tuple[str, str]:
        t = target.strip()
        if _PLACEHOLDER.search(t) or norm_stem(t) in _PLACEHOLDER_WORDS:
            return "low", "the target looks like placeholder or example text"
        if template:
            return "low", "the page reads like a template or schema"
        if len(t) > 120:
            return "low", "the target is unusually long for a page name"
        return "high", ""

    def _suggest_page(self, target: str) -> str:
        last = urllib.parse.unquote(target).strip().rsplit("/", 1)[-1]
        if last.lower().endswith(".md"):
            last = last[:-3]
        low = norm_stem(last)
        for v in _variants(low):
            hit = self.by_stem.get(v)
            if hit:
                return f"[[{_stem_of(sorted(hit)[0])}]]"
        pool = [s for s in self.by_stem if s[:3] == low[:3]]
        close = difflib.get_close_matches(low, pool, n=1, cutoff=0.85)
        if close:
            return f"[[{_stem_of(sorted(self.by_stem[close[0]])[0])}]]"
        return ""

    def _suggest_file(self, target: str) -> str:
        name = urllib.parse.unquote(target).rsplit("/", 1)[-1].lower()
        hit = self.by_name.get(name)
        return f"wiki/{sorted(hit)[0]}" if hit else ""

    # report -------------------------------------------------------------

    def all_findings(self) -> list[Finding]:
        out: list[Finding] = []
        for rel in sorted(self.findings):
            out.extend(self.findings[rel])
        return out

    def report(self) -> dict[str, Any]:
        items = collapse_vault_missing(self.all_findings())
        return {
            "version": SCHEMA_VERSION,
            "checked_at": time.time(),
            "pages": len(self.pages),
            "files": len(self.files),
            "findings": [f.to_dict() for f in items],
            "counts": count_findings(items),
        }


def collapse_vault_missing(items: list[Finding]) -> list[Finding]:
    """One finding for a workspace with no vault folder, not one per
    citing page: it is one problem with one fix."""
    missing = [f for f in items if f.kind == "vault_missing"]
    if len(missing) <= 1:
        return items
    rest = [f for f in items if f.kind != "vault_missing"]
    first = missing[0]
    one = Finding("vault_missing", first.page, "vault/", first.line, "low",
                  f"{len(missing)} pages cite vault files and the workspace has no vault folder",
                  id=finding_id("vault_missing", "", "vault/", 0))
    return [one] + rest


def count_findings(items: Iterable[Finding | dict[str, Any]]) -> dict[str, Any]:
    by_kind: dict[str, int] = {}
    high = low = 0
    for f in items:
        kind = f.kind if isinstance(f, Finding) else str(f.get("kind"))
        amb = f.ambiguous if isinstance(f, Finding) else bool(f.get("ambiguous"))
        by_kind[kind] = by_kind.get(kind, 0) + 1
        if amb:
            low += 1
        else:
            high += 1
    return {"total": high + low, "high": high, "low": low, "by_kind": by_kind}


def check_workspace(workspace: Path) -> tuple[WikiIndex, dict[str, Any]]:
    """One full scan: the index (for later updates) and its report."""
    idx = WikiIndex(workspace)
    timing = idx.full_scan()
    rep = idx.report()
    rep["timing"] = timing
    return idx, rep


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    ap = argparse.ArgumentParser(
        prog="python -m switchbay.wiki_health",
        description="Check a workspace's wiki links, figure images and extracted tables.",
    )
    ap.add_argument("workspace", type=Path)
    ap.add_argument("--json", action="store_true", help="print the whole report as JSON")
    args = ap.parse_args(argv)
    _idx, rep = check_workspace(args.workspace)
    if args.json:
        print(json.dumps(rep, indent=2))
        return 0
    c = rep["counts"]
    print(f"{rep['pages']} pages, {c['total']} findings "
          f"({c['high']} certain, {c['low']} to confirm)")
    for kind, n in sorted(c["by_kind"].items()):
        print(f"  {kind}: {n}")
    t = rep["timing"]
    print(f"index {t['index_s']} s, check {t['check_s']} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
