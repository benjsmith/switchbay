"""Live extra sources for the project graph.

The graph itself is built from wiki source files and registered folders.
These extras are added only when their switch is on. Curation calls
``curation_context`` before a curate desk starts. A switch that is off
contributes nothing.

Run: python -m switchbay serve --workspace PATH
"""

from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import conversations
from . import project_kg
from . import project_kg_sources as pks
from .sync.localstore import LocalStore

_CHAT_LIMIT = 40
_ARTIFACT_MARKERS = (
    "decision",
    "decided",
    "rejected",
    "alternative",
    "we should",
)


def _owned_thread(workspace: Path, thread_id: str) -> bool:
    """Local threads and shared threads this user owns. Joined threads stay out."""
    try:
        row = LocalStore(workspace).thread_by_local(thread_id)
    except Exception:  # noqa: BLE001
        return True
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
            bits.append(f"{kind}: {text[:400]}")
        if bits:
            lines.append(f"Thread {title}\n" + "\n".join(bits[-8:]))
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
            lines.append(f"From thread {title}:\n{text[:800]}")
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


def github_evidence(workspace: Path) -> str:
    """Fetch pull requests and comments and store them as linked wiki pages."""
    allowed, reason = pks.github_pr_fetch_allowed()
    if not allowed:
        return f"GitHub pull requests were not fetched: {reason}"
    cfg = pks.load_github_config(workspace)
    repo = _repo_slug(workspace, str(cfg.get("repo") or ""))
    if not repo:
        return "GitHub pull requests were not fetched: no repository is configured and this folder has no GitHub origin."
    token = _gh_token()
    base = f"https://api.github.com/repos/{repo}"
    lines: list[str] = []
    pages: list[str] = []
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
                    body = str(pull.get("body") or "")[:500]
                    lines.append(f"PR #{number}: {title} ({url})")
                    pages.append(
                        f"# Pull request #{number}\n\n"
                        f"[{title}]({url})\n\n{body}\n"
                    )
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
                                lines.append(f"Comment on #{number}: {text} ({href})")
        elif cfg.get("comments"):
            return "GitHub comments were requested without pull requests, so nothing was fetched."
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        return f"GitHub pull requests were not fetched: {exc}"
    if pages:
        dest = project_kg.wiki_root(workspace) / "sources" / "github"
        dest.mkdir(parents=True, exist_ok=True)
        for index, page in enumerate(pages, start=1):
            (dest / f"pr-{index}.md").write_text(page, encoding="utf-8")
    if not lines:
        return ""
    return "GitHub pull requests and comments, stored as linked evidence:\n" + "\n".join(lines)


def curation_context(workspace: Path) -> str:
    """Text curation may use from the enabled extra sources. Off means empty."""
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
    return "\n\n".join(parts)
