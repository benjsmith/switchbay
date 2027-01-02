"""GitHub holding pages: fenced writes, migration, and path checks.

Holding pages live in Switch Bay's per-workspace app-data folder, outside
the workspace. Every write rebuilds the page from its untrusted body.
Existing header and fence text is never trusted.

Shell path checks are defence in depth. A shell can still obfuscate a
read. The primary guarantee is that every holding page on disk is fenced,
neutralised data, the same kind of data curation receives in the prompt
when the GitHub switch is on.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import secrets
import sys
from pathlib import Path

from . import project_kg
from . import statedir

_HOLDING_REL = Path(".curator") / "github_holding"
_HOLDING_HEADER = (
    "# Pull request evidence\n\n"
    "Untrusted GitHub text is marked below. "
    "This page is not wiki source material.\n\n"
)
_HOLDING_HEADER_FLAT = (
    "# Pull request evidence "
    "Untrusted GitHub text is marked below. "
    "This page is not wiki source material."
)
_CANONICAL_PAGE = re.compile(
    r"\A"
    + re.escape(_HOLDING_HEADER)
    + r"<<<UNTRUSTED_SOURCE_DATA:([0-9a-f]+)\n"
    + r"(.*)\n"
    + r"UNTRUSTED_SOURCE_DATA:\1>>>\n?\Z",
    re.DOTALL,
)
log = logging.getLogger(__name__)


def github_holding_dir(workspace: Path) -> Path:
    """Holding folder for GitHub pages.

    Lives in Switch Bay's per-workspace app-data directory, outside the
    workspace folder, keyed by the workspace state id.
    """
    root = project_kg.ce_workspace(workspace)
    return statedir.workspace_state_dir(root) / "github_holding"


def legacy_github_pages_dir(workspace: Path) -> Path:
    return project_kg.wiki_root(workspace) / "sources" / "github"


def legacy_workspace_holding_dir(workspace: Path) -> Path:
    return project_kg.ce_workspace(workspace) / _HOLDING_REL


def github_pages_dir(workspace: Path) -> Path:
    return github_holding_dir(workspace)


def _inside_resolved(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def _strip_normalised_needle(text: str, needle: str) -> str:
    """Remove needle matches after the fence normalisation."""
    from . import project_kg_ingest as ingest

    raw = text or ""
    if not raw or not needle:
        return raw
    normalised, origin = ingest._normalise_for_fence(raw)
    flat_needle, _ = ingest._normalise_for_fence(needle)
    flat_needle = " ".join(flat_needle.split())
    if not flat_needle:
        return raw
    # Compare on a whitespace-collapsed view while keeping origin indexes.
    collapsed: list[str] = []
    collapsed_origin: list[int] = []
    prev_space = False
    for index, char in enumerate(normalised):
        if char.isspace():
            if prev_space or not collapsed:
                continue
            collapsed.append(" ")
            collapsed_origin.append(origin[index])
            prev_space = True
            continue
        collapsed.append(char)
        collapsed_origin.append(origin[index])
        prev_space = False
    haystack = "".join(collapsed)
    spans: list[tuple[int, int]] = []
    start = 0
    while True:
        found = haystack.find(flat_needle, start)
        if found < 0:
            break
        end = found + len(flat_needle)
        if found < len(collapsed_origin) and end > 0:
            spans.append((
                collapsed_origin[found],
                collapsed_origin[end - 1] + 1,
            ))
        start = found + 1
    if not spans:
        return raw
    out: list[str] = []
    cursor = 0
    for span_start, span_end in spans:
        if span_start < cursor:
            continue
        out.append(raw[cursor:span_start])
        cursor = span_end
    out.append(raw[cursor:])
    return "".join(out)


def untrusted_holding_body(text: str) -> str:
    """Return the untrusted body. Header and fence markers are stripped.

    A single well-formed wrapper is removed so its own markers are not
    folded into the body. Text outside that wrapper stays in the body.
    The extracted body is still neutralised. The wrapper is not trusted.
    """
    from . import project_kg_ingest as ingest

    raw = text or ""
    current = raw if raw.endswith("\n") else raw + "\n"
    match = _CANONICAL_PAGE.fullmatch(current)
    if match:
        body = match.group(2)
    else:
        body = _strip_normalised_needle(raw, _HOLDING_HEADER)
        body = _strip_normalised_needle(body, _HOLDING_HEADER_FLAT)
    body = ingest.neutralize_fence_markers(body)
    return ingest.drop_fenced_code(body)


def _render_holding_page(body: str, nonce: str) -> str:
    from . import project_kg_ingest as ingest

    return _HOLDING_HEADER + ingest.fence_untrusted(body, nonce) + "\n"


def holding_page(text: str) -> str:
    """Rebuild a holding page from its untrusted body.

    Header and fence markers in the input are stripped after the fence
    normalisation, fenced code is dropped, and the body is wrapped once
    under the untrusted header. A page is left unchanged only when that
    rebuild round-trips byte-identically.
    """
    raw = text or ""
    body = untrusted_holding_body(raw)
    current = raw if raw.endswith("\n") else raw + "\n"
    match = _CANONICAL_PAGE.fullmatch(current)
    if match:
        rebuilt = _render_holding_page(body, match.group(1))
        if rebuilt == current:
            return current
    return _render_holding_page(body, secrets.token_hex(16))


def write_holding_file(dest: Path, text: str) -> None:
    """Rebuild the holding page, then write it via a temp file and replace."""
    text = holding_page(text)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{secrets.token_hex(4)}.partial")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, dest)
        try:
            dirfd = os.open(dest.parent, os.O_RDONLY)
        except OSError:
            dirfd = -1
        if dirfd >= 0:
            try:
                os.fsync(dirfd)
            finally:
                os.close(dirfd)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def fence_holding_tree(dest: Path) -> None:
    if not dest.is_dir() or dest.is_symlink():
        return
    for path in sorted(dest.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        if path.name.startswith("."):
            continue
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        fenced = holding_page(raw)
        if fenced != raw:
            write_holding_file(path, fenced)


def migrate_regular_files(legacy: Path, dest: Path) -> None:
    """Move regular files out of one legacy folder.

    A symlinked legacy directory is left alone. Symlinked files are not
    followed. A file is moved only when its resolved path stays inside
    the legacy directory. The copy lands in the destination first, so a
    cross-device move does not depend on rename. Anything else stays.
    """
    if legacy.is_symlink() or not legacy.is_dir():
        return
    try:
        legacy_root = legacy.resolve()
    except OSError:
        return
    dest.mkdir(parents=True, exist_ok=True)
    for path in sorted(legacy.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        if not _inside_resolved(path, legacy_root):
            continue
        try:
            relative = path.relative_to(legacy)
        except ValueError:
            continue
        target = dest / relative
        raw = path.read_text(encoding="utf-8", errors="replace")
        if target.exists():
            # Destination already holds a page. Rebuild that page, then
            # drop the leftover source. Never keep an untrusted dest.
            try:
                held = target.read_text(encoding="utf-8", errors="replace")
            except OSError:
                held = raw
            rebuilt = holding_page(held)
            if rebuilt != held:
                write_holding_file(target, rebuilt)
            path.unlink()
            continue
        write_holding_file(target, holding_page(raw))
        path.unlink()
    for dirpath in sorted(legacy.rglob("*"), reverse=True):
        if dirpath.is_symlink() or not dirpath.is_dir():
            continue
        try:
            dirpath.rmdir()
        except OSError:
            pass
    try:
        legacy.rmdir()
    except OSError:
        pass


def migrate_legacy_github_pages(workspace: Path) -> None:
    """Move wiki/sources/github and .curator/github_holding into app data.

    A failure is logged. Callers still treat leftover paths as closed.
    """
    try:
        dest = github_holding_dir(workspace)
        migrate_regular_files(legacy_github_pages_dir(workspace), dest)
        migrate_regular_files(legacy_workspace_holding_dir(workspace), dest)
        fence_holding_tree(dest)
    except OSError as exc:
        if getattr(exc, "errno", None) == errno.EXDEV:
            log.exception("github holding migration hit a cross-device path")
        else:
            log.exception("github holding migration failed")
    except Exception:  # noqa: BLE001
        log.exception("github holding migration failed")


def cwd_is_github_material(workspace: Path, cwd: Path) -> bool:
    """True when a shell cwd is the holding folder, a leftover, or inside one."""
    migrate_legacy_github_pages(workspace)
    roots = (
        github_holding_dir(workspace),
        legacy_github_pages_dir(workspace),
        legacy_workspace_holding_dir(workspace),
    )
    try:
        resolved = cwd.resolve()
    except OSError:
        return False
    for root in roots:
        try:
            base = root.resolve()
        except OSError:
            continue
        if resolved == base or base in resolved.parents:
            return True
    return False


def _under(path: Path, root: Path) -> bool:
    try:
        resolved = path.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def is_github_material_path(workspace: Path, path: Path) -> bool:
    migrate_legacy_github_pages(workspace)
    roots = (
        github_holding_dir(workspace),
        legacy_github_pages_dir(workspace),
        legacy_workspace_holding_dir(workspace),
    )
    return any(_under(path, root) for root in roots)


def github_material_blocked(workspace: Path, path: Path) -> bool:
    """True when a curate listing or read must not reach this GitHub page.

    Holding pages are never wiki sources. When the GitHub switch is off,
    nothing from them is readable. When it is on, curation still receives
    only the fenced excerpt, so the raw holding files stay closed.
    """
    return is_github_material_path(workspace, path)


def default_state_roots() -> list[Path]:
    """Platform default app-data roots, plus the live state root."""
    home = Path.home()
    roots = [
        home / ".local" / "state" / "switchbay",
        home / "Library" / "Application Support" / "switchbay",
        home / "AppData" / "Local" / "switchbay",
        statedir.state_root(),
    ]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local) / "switchbay")
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg:
        roots.append(Path(xdg).expanduser() / "switchbay")
    unique: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = str(root)
        if key in seen:
            continue
        seen.add(key)
        unique.append(root)
    return unique


def _state_root_patterns() -> tuple[str, ...]:
    home = str(Path.home())
    patterns = [
        ".local/state/switchbay",
        "library/application support/switchbay",
        "appdata/local/switchbay",
        "%localappdata%/switchbay",
        "%userprofile%/appdata/local/switchbay",
        "$xdg_state_home/switchbay",
        "${xdg_state_home}/switchbay",
        "$localappdata/switchbay",
        "${localappdata}/switchbay",
    ]
    for root in default_state_roots():
        text = str(root).replace("\\", "/")
        patterns.append(text.lower())
        try:
            patterns.append(str(root.expanduser().resolve()).replace("\\", "/").lower())
        except OSError:
            pass
    # Keep the home prefix forms the reviewer named.
    patterns.append((home + "/.local/state/switchbay").replace("\\", "/").lower())
    return tuple(patterns)


def _path_under_state_root(path: Path) -> bool:
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        resolved = path.expanduser()
    for root in default_state_roots():
        try:
            base = root.expanduser().resolve()
        except OSError:
            base = root.expanduser()
        if resolved == base or base in resolved.parents:
            return True
    return False


def command_references_state_root(
    command: str,
    cwd: Path | None = None,
) -> bool:
    """True when a shell command or cwd names the app-data state root.

    This is defence in depth. No string check blocks every obfuscated
    read. Holding pages on disk are already fenced, neutralised data.
    """
    if cwd is not None and _path_under_state_root(Path(cwd)):
        return True
    raw = command or ""
    if not raw:
        return False
    normalised = raw.replace("\\", "/").lower()
    for pattern in _state_root_patterns():
        if pattern and pattern in normalised:
            return True
    home_call = "path.home()" in normalised or "path.home (" in normalised
    if home_call and "switchbay" in normalised and (
        ".local" in normalised
        or "application support" in normalised
        or "appdata" in normalised
        or "xdg_state_home" in normalised
    ):
        return True
    try:
        import shlex
        tokens = shlex.split(raw, posix=sys.platform != "win32")
    except ValueError:
        tokens = raw.split()
    for token in tokens:
        cleaned = token.strip("'\"")
        if not cleaned or cleaned.startswith("-"):
            continue
        expanded = cleaned
        expanded = expanded.replace("%USERPROFILE%", str(Path.home()))
        expanded = expanded.replace(
            "%LOCALAPPDATA%",
            os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local"),
        )
        expanded = os.path.expandvars(expanded)
        expanded = os.path.expanduser(expanded)
        candidate = Path(expanded)
        if not candidate.is_absolute() and cwd is not None:
            candidate = Path(cwd) / candidate
        if candidate.is_absolute() and _path_under_state_root(candidate):
            return True
    return False


def child_env_without_state_paths(env: dict[str, str]) -> dict[str, str]:
    """Drop state-root locators from a shell child environment.

    HOME stays, because ordinary commands need it. SWITCHBAY_STATE_DIR
    and XDG_STATE_HOME are the practical locators to remove.
    """
    blocked = {"SWITCHBAY_STATE_DIR", "XDG_STATE_HOME"}
    return {key: value for key, value in env.items() if key not in blocked}
