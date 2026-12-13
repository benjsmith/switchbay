"""Skill discovery + loading.

A "skill" is a directory containing a `SKILL.md` with a small
frontmatter + a markdown body. Anthropic's Claude Skills format —
we follow it byte-for-byte so user-global skills under
`~/.agents/skills/` (the host-neutral `npx skills add -g` target)
and the older Claude-only `~/.claude/skills/` both work.

Discovery roots (scanned in priority order; later wins on name
collision):

  1. `~/.agents/skills/<name>/SKILL.md`        — user-global (any CLI)
  2. `~/.claude/skills/` (and sibling CLI dirs) — host-specific aliases
  3. `<workspace>/.workbench/skills/<name>/SKILL.md` — workspace
  4. `<workspace>/.workbench/packs/<pack>/skills/<name>/SKILL.md` — pack
  5. `~/.config/switchbay/packs/<pack>/skills/<name>/SKILL.md` — user-global pack

Plus the curiosity-engine repo itself as a single-skill bundle
(its top-level SKILL.md describes the whole tool surface; we
register it as the `curiosity-engine` skill).

Loading model: discovery + listing today (this commit). The
agent's existing system prompt mentions tools rail-default knows
about; making a skill *active* — i.e. injecting its body as
additional system context for the next turn — is a follow-up
once the rail has a per-conversation skill-set state to attach.
For now `get_skill(name).body` returns the full markdown so the
agent can read it via the `load_skill` MCP tool inline.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import cebridge, packstore

log = logging.getLogger("switchbay.skillkit")

SKILL_FILE = "SKILL.md"


_FM_RE = re.compile(r"\A---\s*\n(?P<fm>.*?)\n---\s*\n(?P<body>.*)\Z", re.DOTALL)


@dataclass
class Skill:
    name: str
    description: str
    source: str          # 'user' | 'workspace' | 'pack:<pack-name>' | 'ce'
    path: str            # absolute path to the SKILL.md
    body: str = ""       # markdown body (sans frontmatter)
    when_to_use: str = ""  # extracted from description / frontmatter
    extras: dict[str, str] = field(default_factory=dict)


# ── Roots ───────────────────────────────────────────────────────────


def _user_skills_root() -> Path:
    """Where NEW user-global skills are written.

    Host-neutral: `npx skills add -g` installs here. Claude Code may
    also symlink the same tree into `~/.claude/skills`, but a machine
    with only Copilot / Grok / Codex has no Claude dir at all.
    """
    return Path.home() / ".agents" / "skills"


def _global_skill_roots() -> list[Path]:
    """Every directory that may hold user-global skills.

    Agents-first so a no-Claude-Code install still sees CE / merge.
    Sibling CLI dirs are scanned next (often symlinks to the same
    files). Dedup is by resolved SKILL.md path in list_skills.
    """
    home = Path.home()
    return [
        home / ".agents" / "skills",
        home / ".claude" / "skills",
        home / ".codex" / "skills",
        home / ".grok" / "skills",
        home / ".cursor" / "skills",
        home / ".gemini" / "skills",
    ]


def global_skill_roots() -> list[Path]:
    """Public view of the user-global skill directories."""
    return _global_skill_roots()


def _workspace_skills_root(workspace: Path) -> Path:
    return workspace / ".workbench" / "skills"


def _pack_skill_dirs(workspace: Path) -> list[tuple[str, Path]]:
    """`(pack_name, skills_dir)` for every pack that ships skills.

    Each pack contributes two flavours of skill directory, both
    shaped as `<parent>/<skill-name>/SKILL.md` so `_scan_root` can
    walk them uniformly:

      1. `<pack>/skills/` — bundled, declared in the manifest as a
         bare-name string or just dropped in by the pack author.
      2. `<pack>/.fetched-skills/` — populated by
         packstore.fetch_remote_skills() from `github:owner/repo`
         / `git+https://…` refs in the manifest. Each cloned repo
         lives in `.fetched-skills/<safe-id>/` and contains its own
         SKILL.md, matching the bundled shape."""
    out: list[tuple[str, Path]] = []
    for p in packstore.list_packs(workspace):
        pack_dir = Path(str(p.get("path") or ""))
        if not pack_dir.is_dir():
            continue
        pack_name = str(p.get("name") or pack_dir.name)
        bundled = pack_dir / "skills"
        if bundled.is_dir():
            out.append((pack_name, bundled))
        fetched = pack_dir / packstore.FETCHED_SKILLS_DIR
        if fetched.is_dir():
            out.append((f"{pack_name}/remote", fetched))
    return out


# ── Manifest parsing ────────────────────────────────────────────────


def _parse_skill_md(text: str) -> tuple[dict[str, str], str]:
    """Read a SKILL.md. Frontmatter is YAML-ish key/value lines matching
    what Anthropic's skill format actually emits; we don't pull a YAML
    dep for this. Handles **block scalars** (`>`, `>-`, `|`, `|-`, and
    their `+` variants) — real skills wrap long descriptions with
    `description: >-`, which a naive `partition(':')` would read as the
    literal string ">-". Returns (frontmatter dict, body)."""
    m = _FM_RE.match(text)
    if not m:
        return {}, text
    fm: dict[str, str] = {}
    lines = m.group("fm").splitlines()
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#") or ":" not in line:
            i += 1
            continue
        k, _, v = line.partition(":")
        key_indent = len(line) - len(line.lstrip())
        k = k.strip()
        v = v.strip()
        if k and v and v[0] in "|>" and v.strip("|>+-") == "":
            # Block scalar: collect the more-indented continuation lines.
            folded = v[0] == ">"
            block: list[str] = []
            i += 1
            while i < n:
                nxt = lines[i]
                if nxt.strip() == "":
                    block.append("")
                    i += 1
                    continue
                if (len(nxt) - len(nxt.lstrip())) <= key_indent:
                    break
                block.append(nxt.strip())
                i += 1
            if folded:
                # Folded: join lines with spaces (blank lines would mark
                # paragraph breaks; descriptions are one paragraph).
                v = " ".join(x for x in block if x).strip()
            else:
                v = "\n".join(block).strip()
            fm[k] = v
            continue
        if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
            v = v[1:-1]
        if k:
            fm[k] = v
        i += 1
    return fm, m.group("body").lstrip()


def _read_skill(skill_md: Path, *, source: str, fallback_name: str) -> Skill | None:
    if not skill_md.is_file():
        return None
    try:
        text = skill_md.read_text(encoding="utf-8")
    except OSError:
        return None
    fm, body = _parse_skill_md(text)
    name = fm.get("name", "").strip() or fallback_name
    description = fm.get("description", "").strip()
    extras = {k: v for k, v in fm.items() if k not in ("name", "description")}
    when_to_use = extras.get("when_to_use") or _extract_when_clause(description)
    return Skill(
        name=name,
        description=description,
        source=source,
        path=str(skill_md),
        body=body,
        when_to_use=when_to_use,
        extras=extras,
    )


def _extract_when_clause(description: str) -> str:
    """Pull a "when to use" hint out of a long description so the
    Agent Dashboard can show a short trigger summary without rendering
    the whole blurb. Heuristic: the first sentence that contains
    "use" / "when" / "trigger". Falls back to the first sentence."""
    if not description:
        return ""
    sentences = re.split(r"(?<=[.!?])\s+", description.strip())
    for s in sentences:
        sl = s.lower()
        if "when " in sl or "trigger" in sl or "use this" in sl or "use when" in sl:
            return s
    return sentences[0] if sentences else ""


# ── Public API ──────────────────────────────────────────────────────


def list_skills(workspace: Path) -> list[Skill]:
    """Discover every skill visible to this workspace. Later sources
    override earlier ones on name collision: workspace-installed
    beats user-global, pack-provided beats both (so a project can
    pin specific behaviour by dropping a SKILL.md into
    `.workbench/skills/<name>/`)."""
    by_name: dict[str, Skill] = {}

    # 0. Built-in interface skill, generated from the verb registry so it
    #    stays current. Any installed skill of the same name overrides it.
    from . import interface_skill
    builtin = interface_skill.skill()
    by_name[builtin.name] = builtin

    # 1. CE repo as a single-skill bundle. Resolve CE's root the same way
    #    cebridge does (env override → bundled global skill → legacy
    #    checkout) so it works on any machine, not a hardcoded path.
    ce_md = cebridge.ce_root() / SKILL_FILE
    sk = _read_skill(ce_md, source="ce", fallback_name="curiosity-engine")
    if sk is not None:
        by_name[sk.name] = sk

    # 2. user-global skills. ~/.agents/skills is the skills-CLI
    #    target; ~/.claude/skills is Claude-only and may be absent.
    seen_paths: set[str] = set()
    for root in _global_skill_roots():
        for sk in _scan_root(root, source="user"):
            try:
                rp = str(Path(sk.path).resolve())
            except OSError:
                rp = sk.path
            if rp in seen_paths:
                continue
            seen_paths.add(rp)
            by_name[sk.name] = sk

    # 3. workspace .workbench/skills/<name>/SKILL.md
    for sk in _scan_root(_workspace_skills_root(workspace), source="workspace"):
        by_name[sk.name] = sk

    # 4. pack-bundled skills (workspace + user-global pack scopes).
    for pack_name, skills_dir in _pack_skill_dirs(workspace):
        for sk in _scan_root(skills_dir, source=f"pack:{pack_name}"):
            by_name[sk.name] = sk

    out = list(by_name.values())
    out.sort(key=lambda s: (s.source, s.name))
    try:
        from . import playwright_cli
        if not playwright_cli.browser_use_enabled():
            out = [
                sk for sk in out
                if not playwright_cli.is_browser_skill(sk.name, sk.path)
            ]
    except Exception:  # noqa: BLE001
        log.exception("browser skill filter failed")
    return out


def _scan_root(root: Path, *, source: str) -> list[Skill]:
    if not root.is_dir():
        return []
    out: list[Skill] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        sk = _read_skill(child / SKILL_FILE, source=source, fallback_name=child.name)
        if sk is not None:
            out.append(sk)
    return out


def get_skill(workspace: Path, name: str) -> Skill | None:
    """Look up a single skill by name across all roots; same priority
    order as list_skills."""
    if not name:
        return None
    for sk in list_skills(workspace):
        if sk.name == name:
            return sk
    return None


# First-party skills whose work is already reachable via Switch Bay
# tools. The agent should use these instead of (or before) loading the
# full SKILL.md — skills drift, so a peek still matters.
SKILL_TOOL_COVERAGE: dict[str, tuple[str, ...]] = {
    "curiosity-engine": (
        "ce_epoch_summary", "ce_planner", "ce_sweep", "ce_run",
        "ce_graph_rebuild", "ce_graph_retrieve", "ce_graph_neighbors",
        "ce_graph_path", "ce_shared_sources", "ce_bridge_candidates",
        "ce_ingest", "read_source", "ce_lint", "ce_vault_search", "ce_vault_index",
        "ce_query", "ce_score_diff", "ce_scrub_check", "ce_naming",
        "ce_tables", "ce_figures", "ce_scan",
        "ce_wiki_commit", "ce_evolve_guard", "ce_wave_prime",
        "ce_wave_finish", "ce_dispatch_worker",
        "search_wiki", "read_wiki_page", "list_wiki_pages",
        "wiki_neighbors", "wiki_path", "wiki_shared_sources",
        "wiki_related_by_sources",
        "propose_wiki_page", "propose_page_edit",
    ),
}

MIRROR_DIR = Path(".workbench") / "skill-mirrors"
_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")


def coverage_for(name: str) -> list[str]:
    return list(SKILL_TOOL_COVERAGE.get(name or "", ()))


def body_headings(body: str) -> list[str]:
    out: list[str] = []
    for line in (body or "").splitlines():
        m = _HEADING_RE.match(line)
        if m and len(m.group(1)) >= 2:
            out.append(m.group(2).strip())
        if len(out) >= 40:
            break
    return out


def extract_section(body: str, heading: str) -> str | None:
    """Return one `##` / `###` section (heading line + body), or None."""
    chunk = extract_section_chunk(body, heading)
    return None if chunk is None else chunk[0]


def extract_section_chunk(
    body: str, heading: str,
) -> tuple[str, int, list[str]] | None:
    """(section text, heading-level, child headings) or None."""
    want = (heading or "").strip().lstrip("#").strip().lower()
    if not want or not body:
        return None
    lines = body.splitlines()
    start: int | None = None
    level = 2
    for i, line in enumerate(lines):
        m = _HEADING_RE.match(line)
        if m and m.group(2).strip().lower() == want:
            start = i
            level = len(m.group(1))
            break
    if start is None:
        return None
    end = len(lines)
    for j in range(start + 1, len(lines)):
        m = _HEADING_RE.match(lines[j])
        if m and len(m.group(1)) <= level:
            end = j
            break
    text = "\n".join(lines[start:end]).strip()
    children: list[str] = []
    for line in lines[start + 1:end]:
        m = _HEADING_RE.match(line)
        if m and len(m.group(1)) > level:
            children.append(m.group(2).strip())
    return text, level, children


SECTION_SOFT_CAP = 4000  # chars fed to a small model per section


def progressive_section(body: str, heading: str) -> dict[str, object] | None:
    """Load one heading. If it is still huge, return an outline of
    child headings instead of the whole chapter (small-context path)."""
    chunk = extract_section_chunk(body, heading)
    if chunk is None:
        return None
    text, _level, children = chunk
    if len(text) <= SECTION_SOFT_CAP:
        return {
            "detail": "section",
            "section": heading,
            "body": text,
            "child_headings": children,
        }
    preview = text[:SECTION_SOFT_CAP].rsplit("\n", 1)[0]
    return {
        "detail": "section-outline",
        "section": heading,
        "body": preview + "\n\n…[truncated — load a child heading]",
        "child_headings": children,
        "body_chars": len(text),
        "hint": (
            "This chapter is too large for a small context window. "
            "Call load_skill again with section set to one of "
            "child_headings."
        ),
    }


def skill_read_roots() -> list[Path]:
    """Directories the rail may Read without a card: global skill
    installs (and the CE checkout). Write is still refused."""
    roots: list[Path] = []
    seen: set[str] = set()
    for r in _global_skill_roots():
        try:
            if r.is_dir():
                key = str(r.resolve())
                if key not in seen:
                    seen.add(key)
                    roots.append(r.resolve())
        except OSError:
            continue
    try:
        from . import cebridge
        ce = cebridge.ce_root()
        if ce.is_dir():
            key = str(ce.resolve())
            if key not in seen:
                seen.add(key)
                roots.append(ce.resolve())
    except Exception:  # noqa: BLE001
        pass
    return roots


def path_is_skill_read(path: str) -> bool:
    raw = (path or "").strip().strip("'\"")
    if not raw:
        return False
    try:
        p = Path(raw).expanduser()
        if not p.is_absolute():
            # relative skill paths aren't global; workspace Read covers those
            return False
        p = p.resolve()
    except OSError:
        return False
    for root in skill_read_roots():
        try:
            p.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def to_summary(sk: Skill) -> dict[str, object]:
    """Listing-friendly dict: drops the body to keep the listing API
    cheap. Use get_skill / load_skill (the MCP tool) for the body."""
    covered = coverage_for(sk.name)
    return {
        "name": sk.name,
        "description": sk.description,
        "when_to_use": sk.when_to_use,
        "source": sk.source,
        "path": sk.path,
        "body_chars": len(sk.body or ""),
        "headings": body_headings(sk.body),
        "covered_by": covered,
    }


def to_peek(sk: Skill) -> dict[str, object]:
    """Frontmatter + map of already-available tools. Prefer this
    over the full body; load a section or `detail=full` only if the
    peek says you need extra skill prose."""
    covered = coverage_for(sk.name)
    if covered:
        hint = (
            "Prefer the covered_by tools (they work in this sandbox). "
            "Call load_skill again with section='Heading' or "
            "detail=full only if you need skill prose those tools "
            "do not cover."
        )
    else:
        hint = (
            "No first-party tools cover this skill yet — load "
            "detail=full or a named section."
        )
    return {
        **to_summary(sk),
        "extras": sk.extras,
        "detail": "frontmatter",
        "hint": hint,
    }


def to_full(sk: Skill) -> dict[str, object]:
    """Full record incl. body. Used by the load_skill MCP tool the
    agent calls when it actually needs the skill's content."""
    return {
        **to_summary(sk),
        "body": sk.body,
        "extras": sk.extras,
        "writable": sk.source in WRITABLE_SOURCES,
        "detail": "full",
    }


def peek_from_payload(skill: dict[str, object]) -> dict[str, object]:
    """Shrink a full load_skill payload to a frontmatter peek."""
    body = str(skill.get("body") or "")
    name = str(skill.get("name") or "")
    covered = skill.get("covered_by")
    if not isinstance(covered, list):
        covered = coverage_for(name)
    return {
        "name": name,
        "description": skill.get("description") or "",
        "when_to_use": skill.get("when_to_use") or "",
        "source": skill.get("source") or "",
        "path": skill.get("path") or "",
        "extras": skill.get("extras") or {},
        "body_chars": skill.get("body_chars") or len(body),
        "headings": skill.get("headings") or body_headings(body),
        "covered_by": covered,
        "detail": "frontmatter",
        "hint": (
            "Full body exceeded this model's context. Use covered_by "
            "tools, or load_skill with section='Heading'."
        ),
    }


def mirror_root(workspace: Path) -> Path:
    return Path(workspace) / MIRROR_DIR


def mirror_into_workspace(workspace: Path) -> Path:
    """Copy each discovered SKILL.md into `.workbench/skill-mirrors/`
    so a workspace-sandboxed shell can Read it. Not a symlink — a
    write through a symlink would escape the sandbox into the real
    skill install. Scripts stay at the real skill root (use ce_run)."""
    root = mirror_root(workspace)
    root.mkdir(parents=True, exist_ok=True)
    cards: list[str] = [
        "# Skill index",
        "",
        "Auto-generated. Prefer Switch Bay tools, then "
        "`load_skill(name, detail=frontmatter)`. Full SKILL.md copies "
        "live beside this file so a sandboxed shell can Read them. "
        "Do not `cat`/`find` `~/.agents/skills` — that tree is outside "
        "the rail sandbox.",
        "",
    ]
    for sk in list_skills(workspace):
        dest_dir = root / sk.name
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / SKILL_FILE
        src = Path(sk.path)
        try:
            src_mtime = src.stat().st_mtime if src.is_file() else 0
            dst_mtime = dest.stat().st_mtime if dest.is_file() else 0
            if src.is_file() and src_mtime > dst_mtime:
                dest.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
            elif not dest.is_file():
                dest.write_text(
                    f"---\nname: {sk.name}\ndescription: {sk.description}\n---\n\n"
                    + (sk.body or ""),
                    encoding="utf-8",
                )
        except OSError:
            log.exception("skill mirror failed for %s", sk.name)
        covered = coverage_for(sk.name)
        cards.append(f"## {sk.name}")
        cards.append(f"- path: `.workbench/skill-mirrors/{sk.name}/SKILL.md`")
        cards.append(f"- source: {sk.source}")
        if sk.when_to_use:
            cards.append(f"- when: {sk.when_to_use}")
        if covered:
            cards.append(f"- covered_by: {', '.join(covered)}")
        cards.append("")
    index = root / "INDEX.md"
    try:
        atomic_text = "\n".join(cards).rstrip() + "\n"
        if not index.is_file() or index.read_text(encoding="utf-8") != atomic_text:
            index.write_text(atomic_text, encoding="utf-8")
    except OSError:
        log.exception("skill index write failed")
    return root


# ── Authoring (create / edit / delete / promote) ────────────────────
#
# Skills are just directories with a SKILL.md — so authoring is plain
# file writes, no new store. Only the two USER-OWNED scopes are
# writable: a private per-workspace skill (`workspace`) and a personal
# user-global skill (`user`). CE's bundled skill and pack-provided
# skills are read-only upstream — editing those would fight their
# source of truth, so we refuse. Local-first authoring (workspace →
# personal → publish) is the whole security posture: nothing here ever
# fetches a skill from the web.

WRITABLE_SOURCES = ("workspace", "user")

# Scope → where a new/edited skill's directory lives.
_SCOPES = ("workspace", "user")

# First-party bundled skills are read-only upstream (charter: never
# modify the curiosity-engine repo). `npx skills add -g` drops them
# in `~/.agents/skills/` and *may* symlink into `~/.claude/skills`.
# Discovery reports them with source="user" even though they are NOT
# user-authored. Editing one would clobber the upstream skill.
# Belt-and-suspenders: a name denylist PLUS a symlink check.
_PROTECTED_NAMES = frozenset({"curiosity-engine", "curiosity-merge"})


class SkillError(Exception):
    """Authoring failure with a human-facing message."""


def _real(p: Path) -> Path:
    try:
        return p.resolve()
    except OSError:
        return p


def _is_writable_dir(workspace: Path, skill_dir: Path) -> bool:
    """True only when `skill_dir` is a REAL directory sitting directly
    inside one of the two writable roots. A symlink (how bundled
    first-party skills are installed) or a dir whose real parent is
    somewhere else (e.g. `~/.agents/skills`, a pack, the CE repo) is
    read-only — editing it would fight its upstream source of truth."""
    if skill_dir.is_symlink():
        return False
    real_parent = _real(skill_dir).parent
    writable_roots = {
        str(_real(_workspace_skills_root(workspace))),
        *(str(_real(r)) for r in _global_skill_roots()),
    }
    return str(real_parent) in writable_roots


_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(name: str) -> str:
    """Directory-safe slug for a skill name. Matches the Anthropic
    convention (kebab-case)."""
    s = _SLUG_RE.sub("-", (name or "").strip().lower()).strip("-")
    return s or "skill"


def _scope_root(workspace: Path, scope: str) -> Path:
    if scope == "workspace":
        return _workspace_skills_root(workspace)
    if scope == "user":
        return _user_skills_root()
    raise SkillError(f"unknown or read-only scope: {scope!r}")


def render_skill_md(name: str, description: str, body: str,
                    extras: dict[str, str] | None = None) -> str:
    """Serialise a SKILL.md. Frontmatter is the minimal name/description
    the loader reads, plus any preserved extras (e.g. metadata:). Values
    are quoted when they contain a colon so the flat parser round-trips."""
    def _fm_val(v: str) -> str:
        v = (v or "").replace("\n", " ").strip()
        return f'"{v}"' if (":" in v or v.startswith(("'", '"'))) else v

    lines = ["---", f"name: {slugify(name)}", f"description: {_fm_val(description)}"]
    for k, v in (extras or {}).items():
        if k in ("name", "description"):
            continue
        lines.append(f"{k}: {_fm_val(str(v))}")
    lines.append("---")
    lines.append("")
    lines.append((body or "").strip() + "\n")
    return "\n".join(lines)


# Broad on purpose — a "weak trigger" is a heuristic, and a false
# positive on a skill that fires fine is worse than a miss (the user
# flagged this). Accept the many natural ways a description signals when
# to fire. The reliable judge is the on-demand model "Test", not this.
_TRIGGER_RE = re.compile(
    r"\buse (?:when|this|for|it)\b|\bwhen (?:the|you|a|an|it|they|user|users|asked|asking|mention)"
    r"|\bwhenever\b|\btrigger|\bhelps? (?:you|the )?users?\b|\bapplies? to\b"
    r"|\bfor (?:when|tasks|building|creating|any)\b|\bauto-?trigger",
    re.I)


def _named_sources(workspace: Path, name: str) -> list[str]:
    """Every scope that defines a skill of `name`, deduped by REAL path
    (later = higher priority / the one that actually fires). Deduping by
    resolved path is load-bearing: bundled first-party skills are
    symlinked into `~/.claude/skills`, so the same SKILL.md is reachable
    as both `ce` (via cebridge) and `user` (via the link) — that is NOT
    a collision and must not be flagged as one."""
    slug = name
    order: list[str] = []
    seen: set[str] = set()

    def _add(md: Path, src: str) -> None:
        try:
            rp = str(md.resolve())
        except OSError:
            rp = str(md)
        if rp not in seen:
            seen.add(rp)
            order.append(src)

    # Mirror list_skills' roots + order (ce < user < workspace < pack).
    try:
        ce_md = cebridge.ce_root() / SKILL_FILE
        sk = _read_skill(ce_md, source="ce", fallback_name="curiosity-engine")
        if sk is not None and sk.name == slug:
            _add(ce_md, "ce")
    except Exception:  # noqa: BLE001
        pass
    for root in _global_skill_roots():
        md = root / slug / SKILL_FILE
        if md.exists():
            _add(md, "user")
    md = _workspace_skills_root(workspace) / slug / SKILL_FILE
    if md.exists():
        _add(md, "workspace")
    for pack_name, skills_dir in _pack_skill_dirs(workspace):
        md = skills_dir / slug / SKILL_FILE
        if md.exists():
            _add(md, f"pack:{pack_name}")
    return order


def diagnose(workspace: Path, sk: Skill) -> list[dict[str, str]]:
    """Deterministic "why won't it fire?" checks for one skill. Each is
    `{level: ok|warn|fail, code, message}`. These need no model — they
    catch the common novice failures (weak/absent trigger, shadowing,
    empty body) precisely and for free. The model-judgment half (does a
    given request match?) lives in the daemon explain endpoint."""
    out: list[dict[str, str]] = []

    if not sk.name:
        out.append({"level": "fail", "code": "no-name",
                    "message": "SKILL.md has no `name:` — it won't be discovered."})
    else:
        out.append({"level": "ok", "code": "discoverable",
                    "message": f"Discovered as '{sk.name}' ({sk.source})."})

    if not (sk.description or "").strip():
        out.append({"level": "fail", "code": "no-description",
                    "message": "No description — the agent has nothing to match on. "
                               "Add a 'Use when …' sentence."})
    elif not _TRIGGER_RE.search(sk.description):
        out.append({"level": "warn", "code": "weak-trigger",
                    "message": "The description has no clear trigger. Skills fire "
                               "when the agent matches a 'Use when the user …' "
                               "clause — start the description with one."})
    else:
        out.append({"level": "ok", "code": "has-trigger",
                    "message": "Has a trigger clause."})

    if not (sk.body or "").strip():
        out.append({"level": "warn", "code": "empty-body",
                    "message": "The body is empty — even if it fires, there are no "
                               "instructions to follow."})

    if sk.name:
        srcs = _named_sources(workspace, sk.name)
        if len(srcs) > 1:
            winner = srcs[-1]
            if winner != sk.source:
                out.append({"level": "warn", "code": "shadowed",
                            "message": f"Another '{sk.name}' in {winner} outranks this "
                                       f"{sk.source} one — the agent loads {winner}'s, "
                                       "not this. Rename one of them."})
            else:
                out.append({"level": "warn", "code": "name-collision",
                            "message": f"'{sk.name}' is also defined in "
                                       f"{', '.join(s for s in srcs if s != sk.source)} "
                                       "— this one wins, but the duplicate is confusing."})
    return out


# ── Route skills (a saved /route: task pattern + sub-task split) ────

ROUTE_KIND = "route"
_ROUTE_TASK_RE = re.compile(
    r"^\s*\d+[.)]\s*(?:\[(?P<diff>trivial|normal|hard)\]\s*)?(?P<desc>.+?)\s*$", re.I)


def is_route_skill(sk: Skill) -> bool:
    """A route-skill carries `kind: route` and a parseable sub-task list —
    re-invoking it replays the split instead of loading prose."""
    return (sk.extras.get("kind") or "").strip().lower() == ROUTE_KIND


def route_body(tasks: list[dict[str, Any]]) -> str:
    """Render fan-out tasks (`{description, difficulty}`) into a SKILL.md
    body a route-skill can round-trip through `parse_route_tasks`."""
    lines = ["Route this into parallel sub-tasks across the model ladder.", "",
             "## Sub-tasks"]
    for i, t in enumerate(tasks, 1):
        diff = str(t.get("difficulty") or "normal").lower()
        if diff not in ("trivial", "normal", "hard"):
            diff = "normal"
        lines.append(f"{i}. [{diff}] {str(t.get('description') or '').strip()}")
    lines += ["", "Then merge the sub-task results into a single answer."]
    return "\n".join(lines)


def parse_route_tasks(sk: Skill) -> list[dict[str, Any]] | None:
    """Extract a route-skill's stored sub-tasks (from its `## Sub-tasks`
    section), or None if it isn't a route-skill / has no parseable list."""
    if not is_route_skill(sk):
        return None
    tasks: list[dict[str, Any]] = []
    in_section = False
    for line in (sk.body or "").splitlines():
        low = line.strip().lower()
        if low.startswith("## sub-tasks") or low.startswith("## subtasks"):
            in_section = True
            continue
        if in_section and line.startswith("## "):
            break
        if in_section:
            m = _ROUTE_TASK_RE.match(line)
            if m and m.group("desc").strip():
                tasks.append({
                    "description": m.group("desc").strip(),
                    "difficulty": (m.group("diff") or "normal").lower(),
                })
    return tasks or None


def worst_level(diags: list[dict[str, str]]) -> str:
    """The most severe level across diagnostics: fail > warn > ok."""
    levels = {d.get("level") for d in diags}
    if "fail" in levels:
        return "fail"
    if "warn" in levels:
        return "warn"
    return "ok"


def is_writable_skill(workspace: Path, sk: Skill) -> bool:
    """Cheap writability check for a Skill we already hold (no re-scan)."""
    if sk.source not in WRITABLE_SOURCES:
        return False
    if sk.name in _PROTECTED_NAMES:
        return False
    return _is_writable_dir(workspace, Path(sk.path).parent)


def find_writable(workspace: Path, name: str) -> Skill | None:
    """Locate an existing WRITABLE skill by name (workspace or user
    scope only). None if absent, read-only (ce/pack), a protected
    first-party name, or a symlinked/foreign-rooted directory."""
    sk = get_skill(workspace, name)
    if sk is None or sk.source not in WRITABLE_SOURCES:
        return None
    if sk.name in _PROTECTED_NAMES or slugify(name) in _PROTECTED_NAMES:
        return None
    if not _is_writable_dir(workspace, Path(sk.path).parent):
        return None
    return sk


def create_skill(workspace: Path, scope: str, name: str,
                 description: str, body: str,
                 extras: dict[str, str] | None = None) -> Skill:
    """Author a new skill under `scope`. Refuses if a skill of that
    slug already exists in that scope (edit it instead), or if the name
    collides with a read-only CE/pack skill of the same name."""
    if scope not in _SCOPES:
        raise SkillError(f"scope must be one of {_SCOPES}")
    if not (name or "").strip():
        raise SkillError("a skill needs a name")
    slug = slugify(name)
    if slug in _PROTECTED_NAMES:
        raise SkillError(f"'{slug}' is a built-in skill — pick another name")
    root = _scope_root(workspace, scope)
    skill_dir = root / slug
    # A symlink here = a bundled first-party skill linked in; never
    # write through it. A real dir with a SKILL.md = a real collision.
    if skill_dir.is_symlink():
        raise SkillError(f"'{slug}' is a built-in skill — pick another name")
    if (skill_dir / SKILL_FILE).exists():
        raise SkillError(f"a {scope} skill '{slug}' already exists — edit it instead")
    existing = get_skill(workspace, slug)
    if existing is not None and (
            existing.source not in WRITABLE_SOURCES
            or existing.name in _PROTECTED_NAMES):
        raise SkillError(
            f"'{slug}' is a built-in ({existing.source}) skill — pick another name")
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / SKILL_FILE).write_text(
        render_skill_md(slug, description, body, extras), encoding="utf-8")
    sk = _read_skill(skill_dir / SKILL_FILE, source=scope, fallback_name=slug)
    if sk is None:
        raise SkillError("wrote the skill but failed to read it back")
    return sk


def update_skill(workspace: Path, name: str, description: str, body: str,
                 extras: dict[str, str] | None = None) -> Skill:
    """Rewrite an existing writable skill's SKILL.md in place."""
    cur = find_writable(workspace, name)
    if cur is None:
        raise SkillError(f"no editable skill named '{name}' (built-ins are read-only)")
    md = Path(cur.path)
    merged = dict(cur.extras)
    if extras:
        merged.update(extras)
    md.write_text(
        render_skill_md(cur.name, description, body, merged), encoding="utf-8")
    sk = _read_skill(md, source=cur.source, fallback_name=cur.name)
    if sk is None:
        raise SkillError("wrote the skill but failed to read it back")
    return sk


def delete_skill(workspace: Path, name: str) -> bool:
    """Delete a writable skill's directory. Refuses read-only skills.
    Only removes the skill dir (its SKILL.md + any siblings it owns)."""
    import shutil

    cur = find_writable(workspace, name)
    if cur is None:
        raise SkillError(f"no editable skill named '{name}' (built-ins are read-only)")
    skill_dir = Path(cur.path).parent
    # Safety: the dir must sit directly under a known writable root.
    roots = {str(_scope_root(workspace, s).resolve()) for s in _SCOPES}
    if str(skill_dir.parent.resolve()) not in roots:
        raise SkillError("refusing to delete a skill outside the skills roots")
    shutil.rmtree(skill_dir, ignore_errors=True)
    return True


def promote_skill(workspace: Path, name: str) -> Skill:
    """Move a workspace-private skill up to the user-global scope
    (`~/.agents/skills/`), so it's available in every workspace. The
    deliberate 'ready to reuse everywhere' step below publishing."""
    import shutil

    cur = find_writable(workspace, name)
    if cur is None or cur.source != "workspace":
        raise SkillError("promote applies to a workspace-private skill")
    src_dir = Path(cur.path).parent
    dst_dir = _user_skills_root() / src_dir.name
    if (dst_dir / SKILL_FILE).exists():
        raise SkillError(f"a personal skill '{src_dir.name}' already exists")
    dst_dir.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src_dir), str(dst_dir))
    sk = _read_skill(dst_dir / SKILL_FILE, source="user", fallback_name=src_dir.name)
    if sk is None:
        raise SkillError("moved the skill but failed to read it back")
    return sk
