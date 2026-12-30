"""A labelled corpus of tricky wiki links for the health checker.

`build(root)` writes a small workspace and returns the findings it must
produce: (kind, page, target, confidence). Anything not listed must not
be flagged, so every page mixes links that resolve with links that do
not, and the cases that trip naive parsers (code, escapes, titles,
aliases, folders, encoded paths) sit beside real breakage.
"""

from __future__ import annotations

import sqlite3
import struct
import zlib
from pathlib import Path

Label = tuple[str, str, str, str]


def tiny_png() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _w(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


REAL_PAGE = """---
title: "[con] Real Title"
type: concept
aliases: [Other Name, "Second Alias"]
---

# Some Heading

Body text. ^blockid

## Local Heading

| a | b |
|---|---|
| 1 | 2 |
"""

GOOD = r"""---
title: Good links
type: concept
related: "[[real-page]]"
---

# Good

Plain: [[real-page]] and [[Real Page]] and [[REAL-PAGE]] and [[real-page|Label]].
Headings: [[real-page#Some Heading]], [[real-page#some-heading]], [[real-page#^blockid]],
nested [[real-page#Some Heading#Local Heading]], and here [[#Good]].
Paths: [[concepts/real-page]], [[real-page.md]], [[./concepts/real-page]], [[wiki/concepts/real-page]].
Titles: [[[con] Real Title]] is odd, but [[Real Title]] and [[Other Name]] and [[second alias]] work.
Embeds: ![[chart.png]] and [[data.csv]] and ![[figures/_assets/chart.png]].
Specials: [[slideshow:real-deck|Deck]], [[report:real-report]], [[worksheet:real-sheet]].

Markdown: [a](real-page.md), [b](../concepts/real-page.md), [c](real-page), [d](<sub dir/file with space.md>),
[e](sub%20dir/file%20with%20space.md), [f](real-page.md "A title"), [g](https://example.com/x.md),
[h](mailto:someone@example.com), [i](#good), [j](/concepts/real-page.md), [k](../../vault/source.pdf),
[l](vault:source.pdf), [m [with] brackets](real-page.md), [n](file_(1).md), [o](real-page.md?x=1),
[p](real-page.md#local-heading), [q](#page=real-page), [r](#file=vault/source.pdf), [s](../concepts/).
![img](../figures/_assets/chart.png) <img src="../figures/_assets/chart.png" alt="x">
[ref link][ok] and the definition:

[ok]: real-page.md

Citations: (vault:source.pdf), (vault:vault/source.pdf), (vault:path) and (vault:<path>).

| col | link |
|-----|------|
| x   | [[real-page\|Real]] |

Code is not a link: `[[ghost-inline]]` and ``two [[ghost-double]] ticks``.

```
[[ghost-fence]] [x](ghost-fence.md)
```

~~~python
[[ghost-tilde]]
~~~

````
```
[[ghost-nested-fence]]
```
````

<!-- [[ghost-comment]] [y](ghost-comment.md) -->

Escaped: \[\[ghost-escaped\]\].

Brackets inside a bare URL still make a wikilink: https://example.com/[[not-a-link]].
"""

BAD = r"""---
title: Bad links
type: analysis
see_also: "[[ghost-frontmatter]]"
---

# Bad

[[missing-page]] and [[Missing Thing|label]] and [[concepts/nope]] and ![[gone.png]].
[[real-page#No Such Heading]] and [[real-page#^noblock]] and [[#Not Here]].
[[foo_bar]] should be [[foo-bar]].
[[concepts]] is a folder.
[[slideshow:no-such-deck]]
[[...]] and [[<stem>]] are placeholders.
[[Café Ghost]]

[a](../nope.md) and ![b](../figures/_assets/missing.png) and [c](sub%20dir/gone.md)
and [d](real-page.md#nope) and [e](#page=ghost-route) and [f](../../../../../../nowhere/file.md).
<img src="nothere.png">

[r]: ../missing.csv

(vault:missing.pdf.extracted.md) and (vault:vault/also-missing.md)

| col | link |
|-----|------|
| x   | [[ghost-two\|Ghost]] |

```
fenced
```

[[after-fence]]
"""

FIG_OK = """---
title: "[fig] A chart"
type: figure
asset: chart.png
origin: extracted
---
![[chart.png]]
"""

FIG_CAPTION = """---
title: "[fig] Caption only"
type: figure
origin: caption-text
---
Caption.
"""

FIG_MISSING = """---
title: "[fig] Missing"
type: figure
asset: lost.png
---
"""

FIG_NO_ASSET = """---
title: "[fig] No asset"
type: figure
origin: extracted
---
"""

FIG_TEXT = """---
title: "[fig] Not a png"
type: figure
asset: fake.png
---
![[fake.png]]
"""

FIG_EMPTY = """---
title: "[fig] Empty"
type: figure
asset: empty.png
---
![[empty.png]]
"""

FIG_NO_EMBED = """---
title: "[fig] Described only"
type: figure
asset: chart.png
origin: created
---
The chart rises through the quarter. No image is embedded.
"""

TAB_OK = """---
title: "[tab] Ok"
type: extracted-table
row_count: 2
is_snapshot: false
---

| a | b |
|---|---|
| 1 | 2 |
| 3 | 4 |
"""

TAB_SNAP_OK = """---
title: "[tab] Snapshot ok"
type: extracted-table
row_count: 400
is_snapshot: true
---

| a | b |
|---|---|
| 1 | 2 |
"""

TAB_SNAP_NO_ROWS = """---
title: "[tab] Snapshot without rows"
type: extracted-table
row_count: 400
is_snapshot: true
---

| a | b |
|---|---|
| 1 | 2 |
"""

TAB_EMPTY_DECLARED = """---
title: "[tab] Empty by design"
type: extracted-table
row_count: 0
---

| a | b |
|---|---|
"""

TAB_NONE = """---
title: "[tab] Gone"
type: extracted-table
row_count: 3
---

The table was here.
"""

TAB_FENCED = """---
title: "[tab] Only in code"
type: extracted-table
row_count: 1
---

```
| a | b |
|---|---|
| 1 | 2 |
```
"""

SCHEMA = """---
title: Schema
type: note
---
Write links as [[target-page]] or [[some page|label]].
"""

EXPECTED: list[Label] = [
    ("broken_wikilink", "analyses/bad.md", "ghost-frontmatter", "high"),
    ("broken_wikilink", "analyses/bad.md", "missing-page", "high"),
    ("broken_wikilink", "analyses/bad.md", "Missing Thing|label", "high"),
    ("broken_wikilink", "analyses/bad.md", "concepts/nope", "high"),
    ("broken_embed", "analyses/bad.md", "gone.png", "high"),
    ("missing_anchor", "analyses/bad.md", "real-page#No Such Heading", "low"),
    ("missing_anchor", "analyses/bad.md", "real-page#^noblock", "low"),
    ("missing_anchor", "analyses/bad.md", "#Not Here", "low"),
    ("broken_wikilink", "analyses/bad.md", "foo_bar", "high"),
    ("broken_wikilink", "analyses/bad.md", "concepts", "low"),
    ("broken_wikilink", "analyses/bad.md", "slideshow:no-such-deck", "high"),
    ("broken_wikilink", "analyses/bad.md", "...", "low"),
    ("broken_wikilink", "analyses/bad.md", "<stem>", "low"),
    ("broken_wikilink", "analyses/bad.md", "Café Ghost", "high"),
    ("broken_file_link", "analyses/bad.md", "../nope.md", "high"),
    ("broken_file_link", "analyses/bad.md", "../figures/_assets/missing.png", "high"),
    ("broken_file_link", "analyses/bad.md", "sub%20dir/gone.md", "high"),
    ("missing_anchor", "analyses/bad.md", "real-page.md#nope", "low"),
    ("broken_file_link", "analyses/bad.md", "#page=ghost-route", "high"),
    ("broken_file_link", "analyses/bad.md", "../../../../../../nowhere/file.md", "low"),
    ("broken_file_link", "analyses/bad.md", "nothere.png", "high"),
    ("broken_file_link", "analyses/bad.md", "../missing.csv", "high"),
    ("missing_vault_file", "analyses/bad.md", "missing.pdf.extracted.md", "high"),
    ("missing_vault_file", "analyses/bad.md", "vault/also-missing.md", "high"),
    ("broken_wikilink", "analyses/bad.md", "ghost-two\\|Ghost", "high"),
    ("broken_wikilink", "analyses/bad.md", "after-fence", "high"),
    ("broken_wikilink", "concepts/good.md", "not-a-link", "high"),
    ("figure_asset_missing", "figures/missing.md", "lost.png", "high"),
    ("figure_no_asset", "figures/no-asset.md", "asset", "high"),
    ("figure_asset_unreadable", "figures/not-png.md", "fake.png", "high"),
    ("figure_asset_unreadable", "figures/empty.md", "empty.png", "high"),
    ("figure_no_embed", "figures/no-embed.md", "chart.png", "high"),
    ("table_rows_missing", "tables/tab-snap-no-rows.md", "tab-snap-no-rows", "high"),
    ("table_missing", "tables/tab-gone.md", "tab-gone", "high"),
    ("table_missing", "tables/tab-fenced.md", "tab-fenced", "high"),
    ("broken_wikilink", "schema.md", "target-page", "low"),
    ("broken_wikilink", "schema.md", "some page|label", "low"),
]

def build(root: Path) -> list[Label]:
    w = root / "wiki"
    _w(w, "concepts/real-page.md", REAL_PAGE)
    _w(w, "concepts/foo-bar.md", "---\ntitle: Foo bar\ntype: concept\n---\nx\n")
    _w(w, "concepts/good.md", GOOD)
    _w(w, "concepts/file_(1).md", "---\ntitle: Parens\ntype: concept\n---\n")
    _w(w, "concepts/sub dir/file with space.md", "---\ntitle: Spaced\ntype: note\n---\n")
    _w(w, "analyses/bad.md", BAD)
    _w(w, "schema.md", SCHEMA)
    _w(w, "data/data.csv", "a,b\n1,2\n")
    _w(w, "figures/chart.md", FIG_OK)
    _w(w, "figures/caption.md", FIG_CAPTION)
    _w(w, "figures/missing.md", FIG_MISSING)
    _w(w, "figures/no-asset.md", FIG_NO_ASSET)
    _w(w, "figures/not-png.md", FIG_TEXT)
    _w(w, "figures/empty.md", FIG_EMPTY)
    _w(w, "figures/no-embed.md", FIG_NO_EMBED)
    assets = w / "figures" / "_assets"
    assets.mkdir(parents=True, exist_ok=True)
    (assets / "chart.png").write_bytes(tiny_png())
    (assets / "fake.png").write_text("not an image", encoding="utf-8")
    (assets / "empty.png").write_bytes(b"")
    _w(w, "tables/tab-ok.md", TAB_OK)
    _w(w, "tables/tab-snap-ok.md", TAB_SNAP_OK)
    _w(w, "tables/tab-snap-no-rows.md", TAB_SNAP_NO_ROWS)
    _w(w, "tables/tab-empty.md", TAB_EMPTY_DECLARED)
    _w(w, "tables/tab-gone.md", TAB_NONE)
    _w(w, "tables/tab-fenced.md", TAB_FENCED)
    # Dot folders are never pages.
    _w(w, ".git/x.md", "[[ghost-git]]")
    _w(w, "_archive/old.md", "[[ghost-archive]]")
    v = root / "vault"
    v.mkdir(parents=True, exist_ok=True)
    (v / "source.pdf").write_bytes(b"%PDF-1.4\n")
    for slug, d in (("real-deck", "slideshows"), ("real-report", "reports"), ("real-sheet", "worksheets")):
        (root / d / slug).mkdir(parents=True, exist_ok=True)
    cur = root / ".curator"
    cur.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(cur / "tables.db")
    conn.execute(
        "CREATE TABLE _extracted_tables (id INTEGER PRIMARY KEY, table_stem TEXT, "
        "source_stub TEXT, source_extraction TEXT, headers_json TEXT, row_idx INTEGER, "
        "cells_json TEXT, extraction_sha TEXT)")
    conn.execute("INSERT INTO _extracted_tables (table_stem, source_extraction, headers_json, "
                 "row_idx, cells_json, extraction_sha) VALUES ('tab-snap-ok', 'x', '[]', 0, '[]', 's')")
    conn.commit()
    conn.close()
    return list(EXPECTED)
