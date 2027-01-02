"""Live extra sources for the project graph.

The graph itself is built from wiki source files and registered folders.
These extras are added only when their switch is on. Curation calls
``curation_context`` before a curate desk starts. A switch that is off
contributes nothing.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import contextvars
import json
import re
import secrets
import subprocess
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import conversations
from . import project_kg
from . import project_kg_sources as pks
from . import statedir
from .sync.localstore import LocalStore

_CHAT_LIMIT = 40
_ARTIFACT_MARKERS = (
    "decision",
    "decided",
    "rejected",
    "alternative",
    "we should",
)
_FENCE_START = "<<<UNTRUSTED_SOURCE_DATA"
_FENCE_END = "UNTRUSTED_SOURCE_DATA>>>"
_FENCE_OPEN_RE = re.compile(
    r"<\s*<\s*<\s*UNTRUSTED[\s_]*SOURCE[\s_]*DATA(?::[0-9a-f]+)?",
    re.IGNORECASE,
)
_FENCE_CLOSE_RE = re.compile(
    r"UNTRUSTED[\s_]*SOURCE[\s_]*DATA(?::[0-9a-f]+)?\s*>\s*>\s*>",
    re.IGNORECASE,
)
_FENCE_NONCE = contextvars.ContextVar("switchbay_fence_nonce", default="")
# Look-alikes for the letters in UNTRUSTED_SOURCE_DATA. Applied after NFKC.
_CONFUSABLES = str.maketrans({
    "А": "A", "а": "a", "Α": "A", "α": "a",
    "С": "C", "с": "c", "Ϲ": "C", "ϲ": "c",
    "Е": "E", "е": "e", "Ε": "E", "ε": "e",
    "О": "O", "о": "o", "Ο": "O", "ο": "o",
    "Р": "P", "р": "p", "Ρ": "P", "ρ": "p",
    "Т": "T", "т": "t", "Τ": "T", "τ": "t",
    "Ѕ": "S", "ѕ": "s",
    "Ν": "N", "Η": "H",
    "Ｄ": "D",
})
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_FENCED_CODE = re.compile(r"```.*?```", re.DOTALL)
_EXTRA_SOURCE_CAP = 16000
_TRUNCATION_NOTE = "[extra sources truncated]"
_HOLDING_REL = Path(".curator") / "github_holding"


def drop_fenced_code(text: str) -> str:
    return _FENCED_CODE.sub("", text or "")


def _normalise_for_fence(text: str) -> tuple[str, list[int]]:
    """NFKC, drop format characters, and map marker look-alikes.

    Returns the normalised text and, for each normalised character, the
    index of the original character it came from.
    """
    chars: list[str] = []
    origin: list[int] = []
    for index, char in enumerate(text):
        if unicodedata.category(char) == "Cf":
            continue
        folded = unicodedata.normalize("NFKC", char).translate(_CONFUSABLES)
        for piece in folded:
            if unicodedata.category(piece) == "Cf":
                continue
            chars.append(piece)
            origin.append(index)
    return "".join(chars), origin


def neutralize_fence_markers(text: str) -> str:
    """Remove fence opener and closer variants, including look-alikes."""
    raw = text or ""
    normalised, origin = _normalise_for_fence(raw)
    spans: list[tuple[int, int]] = []
    for pattern in (_FENCE_OPEN_RE, _FENCE_CLOSE_RE):
        for match in pattern.finditer(normalised):
            if match.start() >= len(origin) or match.end() == 0:
                continue
            start = origin[match.start()]
            end = origin[match.end() - 1] + 1
            spans.append((start, end))
    if not spans:
        return raw
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    out: list[str] = []
    cursor = 0
    for start, end in merged:
        out.append(raw[cursor:start])
        out.append("[fence marker removed]")
        cursor = end
    out.append(raw[cursor:])
    return "".join(out)


def _fence_pair(nonce: str) -> tuple[str, str]:
    return (
        f"{_FENCE_START}:{nonce}",
        f"UNTRUSTED_SOURCE_DATA:{nonce}>>>",
    )


def fence_untrusted(text: str, nonce: str | None = None) -> str:
    token = nonce or _FENCE_NONCE.get() or secrets.token_hex(16)
    start, end = _fence_pair(token)
    cleaned = neutralize_fence_markers(drop_fenced_code(text))
    return f"{start}\n{cleaned.strip()}\n{end}"


def cap_extra_sources(text: str, limit: int = _EXTRA_SOURCE_CAP) -> str:
    """Cap joined extra-source text. The truncation note stays inside a fence."""
    if len(text) <= limit:
        return text
    nonce_match = re.search(r"<<<UNTRUSTED_SOURCE_DATA:([0-9a-f]+)", text)
    nonce = nonce_match.group(1) if nonce_match else (_FENCE_NONCE.get() or secrets.token_hex(16))
    start, end = _fence_pair(nonce)
    marker = "\n\n" + fence_untrusted(_TRUNCATION_NOTE, nonce)
    budget = max(0, limit - len(marker))
    cut = text[:budget]
    if cut.count(start) > cut.count(end):
        closer = "\n" + end
        cut = cut[: max(0, budget - len(closer))] + closer
    capped = cut + marker
    return capped[:limit]


def valid_repo(repo: str) -> bool:
    return bool(_REPO_RE.fullmatch(repo or ""))


def _owned_thread(workspace: Path, thread_id: str) -> bool:
    """Local threads and shared threads this user owns. Joined threads stay out.

    If the sync store cannot be read, the thread is excluded.
    """
    try:
        row = LocalStore(workspace).thread_by_local(thread_id)
    except Exception:  # noqa: BLE001
        return False
    if not row:
        return True
    return str(row.get("role") or "") == "owner"


def _event_text(event: dict[str, Any]) -> str:
    summary = str(event.get("summary") or "").strip()
    payload = event.get("payload")
    if isinstance(payload, dict):
        text = str(payload.get("text") or payload.get("content") or "").strip()
        if text:
            return text
    raw = event.get("payload_json")
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            text = str(parsed.get("text") or parsed.get("content") or "").strip()
            if text:
                return text
    return summary


def _thread_events(workspace: Path, thread_id: str) -> list[dict[str, Any]]:
    rows = conversations.list_events(workspace, thread_id, limit=_CHAT_LIMIT)
    return list(reversed(rows))


def chat_history_excerpt(workspace: Path) -> str:
    lines: list[str] = []
    for thread in conversations.list_threads(workspace, limit=12):
        tid = str(thread.get("thread_id") or "")
        if not tid or not _owned_thread(workspace, tid):
            continue
        title = str(thread.get("title") or tid)
        bits: list[str] = []
        for event in _thread_events(workspace, tid):
            kind = str(event.get("kind") or "")
            if kind not in ("user", "assistant"):
                continue
            text = _event_text(event)
            if not text:
                continue
            bits.append(fence_untrusted(f"{kind}: {text[:400]}"))
        if bits:
            lines.append(fence_untrusted(f"Thread {title}") + "\n" + "\n".join(bits[-8:]))
    if not lines:
        return ""
    return "Chat history from threads this user owns:\n\n" + "\n\n".join(lines)


def thread_artifact_excerpt(workspace: Path) -> str:
    lines: list[str] = []
    for thread in conversations.list_threads(workspace, limit=12):
        tid = str(thread.get("thread_id") or "")
        if not tid or not _owned_thread(workspace, tid):
            continue
        title = str(thread.get("title") or tid)
        for event in _thread_events(workspace, tid):
            if str(event.get("kind") or "") != "assistant":
                continue
            text = _event_text(event)
            if not text:
                continue
            lower = text.lower()
            looks_like_doc = text.lstrip().startswith("#") or "```" in text
            looks_like_decision = any(marker in lower for marker in _ARTIFACT_MARKERS)
            if not (looks_like_doc or looks_like_decision):
                continue
            lines.append(fence_untrusted(f"From thread {title}:\n{text[:800]}"))
    if not lines:
        return ""
    return (
        "Design decisions and documents the model wrote in threads:\n\n"
        + "\n\n".join(lines[:12])
    )


def _repo_slug(workspace: Path, configured: str) -> str:
    if configured:
        return configured
    try:
        from .project_kg_health_git import origin_url
        url = origin_url(workspace) or ""
    except Exception:  # noqa: BLE001
        url = ""
    text = url.strip().removesuffix(".git")
    if text.startswith("git@") and ":" in text:
        text = text.split(":", 1)[1]
    elif "github.com/" in text:
        text = text.split("github.com/", 1)[1]
    parts = [p for p in text.split("/") if p]
    if len(parts) >= 2:
        return f"{parts[-2]}/{parts[-1]}"
    return ""


def _gh_token() -> str:
    from . import share

    gh = share.gh_path()
    if not gh:
        return ""
    try:
        proc = subprocess.run(
            [gh, "auth", "token"],
            check=False,
            capture_output=True,
            text=True,
            timeout=8,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


def _github_get(url: str, token: str) -> Any:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "switchbay",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=12) as resp:
        return json.loads(resp.read().decode("utf-8"))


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


def _migrate_regular_files(legacy: Path, dest: Path) -> None:
    """Move regular files out of one legacy folder.

    A symlinked legacy directory is left alone. Symlinked files are not
    followed. A file is moved only when its resolved path stays inside
    the legacy directory. Anything else stays where it is.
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
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            path.unlink()
        else:
            path.replace(target)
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
    """Move wiki/sources/github and .curator/github_holding into app data."""
    dest = github_holding_dir(workspace)
    _migrate_regular_files(legacy_github_pages_dir(workspace), dest)
    _migrate_regular_files(legacy_workspace_holding_dir(workspace), dest)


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


def github_evidence(workspace: Path) -> str:
    """Fetch pull requests and comments into the holding folder."""
    migrate_legacy_github_pages(workspace)
    allowed, _reason = pks.github_pr_fetch_allowed()
    if not allowed:
        return ""
    cfg = pks.load_github_config(workspace)
    repo = _repo_slug(workspace, str(cfg.get("repo") or ""))
    if not valid_repo(repo):
        return ""
    token = _gh_token()
    if not token:
        return ""
    base = f"https://api.github.com/repos/{repo}"
    lines: list[str] = []
    pages: list[tuple[str, str]] = []
    try:
        if cfg.get("pulls"):
            pulls = _github_get(f"{base}/pulls?state=all&per_page=10", token)
            if isinstance(pulls, list):
                for pull in pulls:
                    if not isinstance(pull, dict):
                        continue
                    number = pull.get("number")
                    title = str(pull.get("title") or "")
                    url = str(pull.get("html_url") or "")
                    author = ""
                    user = pull.get("user")
                    if isinstance(user, dict):
                        author = str(user.get("login") or "")
                    head = pull.get("head")
                    branch = ""
                    if isinstance(head, dict):
                        branch = str(head.get("ref") or "")
                    body = str(pull.get("body") or "")[:500]
                    excerpt = (
                        f"PR #{number}: {title} ({url})\n"
                        f"Repository: {repo}\n"
                        f"Author: {author}\n"
                        f"Branch: {branch}\n"
                        f"{body}"
                    )
                    lines.append(fence_untrusted(excerpt))
                    pages.append((
                        f"pr-{number}.md",
                        "# Pull request evidence\n\n"
                        "Untrusted GitHub text is marked below. "
                        "This page is not wiki source material.\n\n"
                        + fence_untrusted(excerpt)
                        + "\n",
                    ))
                    if cfg.get("comments") and number:
                        comments = _github_get(
                            f"{base}/issues/{number}/comments?per_page=10",
                            token,
                        )
                        if isinstance(comments, list):
                            for comment in comments:
                                if not isinstance(comment, dict):
                                    continue
                                text = str(comment.get("body") or "")[:400]
                                href = str(comment.get("html_url") or url)
                                comment_author = ""
                                comment_user = comment.get("user")
                                if isinstance(comment_user, dict):
                                    comment_author = str(comment_user.get("login") or "")
                                lines.append(fence_untrusted(
                                    f"Comment on #{number} by {comment_author}: "
                                    f"{text} ({href})"
                                ))
        elif cfg.get("comments"):
            return ""
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return ""
    if pages:
        dest = github_holding_dir(workspace)
        dest.mkdir(parents=True, exist_ok=True)
        for name, page in pages:
            (dest / name).write_text(page, encoding="utf-8")
    if not lines:
        return ""
    return "GitHub pull requests and comments:\n" + "\n".join(lines)


def curation_context(workspace: Path) -> str:
    """Text curation may use from the enabled extra sources. Off means empty."""
    nonce = secrets.token_hex(16)
    token = _FENCE_NONCE.set(nonce)
    try:
        return _curation_context(workspace)
    finally:
        _FENCE_NONCE.reset(token)


def _curation_context(workspace: Path) -> str:
    migrate_legacy_github_pages(workspace)
    sources = pks.load_wiki_sources(workspace)
    try:
        pks.authorize_ingestion_job(workspace, sources=sources)
    except pks.IngestionPolicyError:
        # Model or GitHub policy refused the job. Chat and thread notes
        # can still be included when their own switches are on; GitHub
        # stays out when the fetch is not allowed.
        pass
    parts: list[str] = []
    if sources.get(pks.SOURCE_CHAT_HISTORY):
        excerpt = chat_history_excerpt(workspace)
        if excerpt:
            parts.append(excerpt)
    if sources.get(pks.SOURCE_THREAD_ARTIFACTS):
        excerpt = thread_artifact_excerpt(workspace)
        if excerpt:
            parts.append(excerpt)
    if sources.get(pks.SOURCE_GITHUB_PR_EVIDENCE):
        excerpt = github_evidence(workspace)
        if excerpt:
            parts.append(excerpt)
    return cap_extra_sources("\n\n".join(parts))
