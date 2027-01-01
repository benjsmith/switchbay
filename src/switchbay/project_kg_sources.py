"""Per-workspace project-KG ingestion sources and enterprise policy.

The companion project-intelligence graph holds institutional context:
chat insights, local commercial documents, stakeholder networks, and
design decisions. It does not copy source code. Graph pages link to
code by path and commit through ``CodeEvidenceRef``.

Workspace settings live under ``wiki.sources`` in ``mode.json``.
Missing keys take the defaults below. Writes go through
``modestore.update`` so they land in the machine-local state dir
(or a legacy ``.workbench/mode.json``), never as a new file in a
plain code checkout.

Ingestion jobs call ``authorize_ingestion_job`` before they run.
The check fails closed under the enterprise profile when the model,
provider, residency, or an external GitHub PR fetch is not allowed.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import admin_policy
from . import modestore

SOURCE_CHAT_HISTORY = "chat_history"
SOURCE_THREAD_ARTIFACTS = "thread_artifacts"
SOURCE_GITHUB_PR_EVIDENCE = "github_pr_evidence"

SOURCE_KEYS: tuple[str, ...] = (
    SOURCE_CHAT_HISTORY,
    SOURCE_THREAD_ARTIFACTS,
    SOURCE_GITHUB_PR_EVIDENCE,
)

# Old keys were saved but never read by curation. A stored map that still
# uses them is migrated to extras off, so an upgrade does not start
# ingesting chat, documents, or pull requests the user never chose.
LEGACY_SOURCE_KEYS: frozenset[str] = frozenset({
    "chat_insights",
    "local_docs",
    "stakeholders",
    "design_decisions",
})

DEFAULT_WIKI_SOURCES: dict[str, bool] = {
    SOURCE_CHAT_HISTORY: False,
    SOURCE_THREAD_ARTIFACTS: False,
    SOURCE_GITHUB_PR_EVIDENCE: False,
}

CODER_WIKI_SOURCES: dict[str, bool] = {
    SOURCE_CHAT_HISTORY: True,
    SOURCE_THREAD_ARTIFACTS: True,
    # Coder workspaces are git checkouts. Pull requests and review
    # comments are the usual record of why a change landed, so GitHub
    # starts on for a new Coder workspace. Existing workspaces keep
    # whatever was saved, and a migrated legacy map stays off.
    SOURCE_GITHUB_PR_EVIDENCE: True,
}

SOURCE_LABELS: dict[str, str] = {
    SOURCE_CHAT_HISTORY: "Chat history",
    SOURCE_THREAD_ARTIFACTS: "Design decisions and documents the model writes in threads",
    SOURCE_GITHUB_PR_EVIDENCE: "GitHub pull requests and comments",
}

DEFAULT_GITHUB_CONFIG: dict[str, Any] = {
    "repo": "",
    "pulls": True,
    "comments": True,
}

CODE_CONTENT_NOTE = (
    "Source code is never copied into the graph. Pages link to code "
    "by file path and commit."
)

# Extensions that are source code. Content ingestion refuses these even
# when a caller names the path explicitly.
CODE_EXTENSIONS: frozenset[str] = frozenset({
    ".py", ".pyw",
    ".ts", ".tsx", ".mts", ".cts",
    ".js", ".jsx", ".mjs", ".cjs",
    ".go",
    ".rs",
    ".c", ".h",
    ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx",
    ".java", ".kt", ".kts",
    ".swift",
    ".rb",
    ".php",
    ".cs",
    ".sh", ".bash", ".zsh", ".ksh", ".fish",
    ".ps1", ".psm1", ".psd1",
    ".bat", ".cmd",
    ".tf", ".tfvars", ".hcl",
    ".pyx", ".pxd", ".pyi",
    ".r",
    ".m", ".mm",
    ".scala", ".sc",
    ".clj", ".cljs", ".cljc",
    ".ex", ".exs",
    ".erl", ".hrl",
    ".hs", ".lhs",
    ".lua",
    ".pl", ".pm",
    ".sql",
    ".vue", ".svelte",
    ".dart",
    ".zig",
    ".nim",
    ".v", ".sv",
    ".asm", ".s",
    ".fs", ".fsx", ".fsi",
    ".vb",
    ".groovy", ".gradle",
    ".cmake",
    ".jl",
    ".pas", ".pp",
    ".tcl",
    ".vim",
    ".el",
    ".lisp", ".lsp",
    ".ml", ".mli",
    ".coffee",
    ".wasm",
})

CODE_FILENAMES: frozenset[str] = frozenset({
    "makefile",
    "gnumakefile",
    "dockerfile",
    "containerfile",
    "jenkinsfile",
    "justfile",
    "pipfile",
    "rakefile",
    "gemfile",
    "vagrantfile",
    "cmakelists.txt",
})

CODE_FILENAME_PREFIXES: tuple[str, ...] = (
    "dockerfile.",
    "containerfile.",
    "jenkinsfile.",
)

CODE_FILENAME_SUFFIXES: tuple[str, ...] = (
    ".dockerfile",
    ".containerfile",
)

ON_DEVICE_PROVIDERS: frozenset[str] = frozenset({
    "llamacpp",
    "mlx",
    "ollama",
})

COPILOT_PROVIDER = "github_copilot"

RESIDENCY_ON_DEVICE = "on_device"
RESIDENCY_COPILOT = "copilot"
RESIDENCY_EXTERNAL = "external"
RESIDENCY_ANY_ALLOWED = "any_allowed"

GITHUB_PR_FETCH_URL = "https://api.github.com/repos"

_COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")


class WikiSourcesError(ValueError):
    """Invalid wiki.sources payload."""


class IngestionPolicyError(Exception):
    """Enterprise model, residency, or source policy refused the job."""

    def __init__(self, message: str, *, code: str = "policy"):
        self.message = message
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class CodeEvidenceRef:
    """Link from a graph page to source, without copying the file."""

    path: str
    commit: str
    line_start: int | None = None
    line_end: int | None = None

    def __post_init__(self) -> None:
        path = _normalize_code_path(self.path)
        commit = str(self.commit or "").strip()
        if not _COMMIT_RE.fullmatch(commit):
            raise WikiSourcesError(
                "commit must be a 7-64 character hexadecimal git SHA"
            )
        start = _optional_line(self.line_start, "line_start")
        end = _optional_line(self.line_end, "line_end")
        if start is not None and end is not None and start > end:
            raise WikiSourcesError("line_start must be <= line_end")
        object.__setattr__(self, "path", path)
        object.__setattr__(self, "commit", commit.lower())
        object.__setattr__(self, "line_start", start)
        object.__setattr__(self, "line_end", end)

    def to_dict(self) -> dict[str, Any]:
        row: dict[str, Any] = {"path": self.path, "commit": self.commit}
        if self.line_start is not None:
            row["line_start"] = self.line_start
        if self.line_end is not None:
            row["line_end"] = self.line_end
        return row

    def as_markdown(self) -> str:
        loc = self.path
        if self.line_start is not None and self.line_end is not None:
            loc = f"{self.path}:{self.line_start}-{self.line_end}"
        elif self.line_start is not None:
            loc = f"{self.path}:{self.line_start}"
        return f"[`{loc}` @ `{self.commit}`]({self.path})"


def _optional_line(value: Any, field: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise WikiSourcesError(f"{field} must be a positive integer")
    if value < 1:
        raise WikiSourcesError(f"{field} must be a positive integer")
    return value


def _normalize_code_path(raw: Any) -> str:
    text = str(raw or "").strip().replace("\\", "/")
    if not text:
        raise WikiSourcesError("path is required")
    if "\x00" in text:
        raise WikiSourcesError("path contains a NUL byte")
    path = Path(text)
    if path.is_absolute() or text.startswith("/"):
        raise WikiSourcesError("path must be workspace-relative")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise WikiSourcesError("path must not contain '..'")
    if not parts:
        raise WikiSourcesError("path is required")
    return "/".join(parts)


def _clean_filename(name: str) -> str:
    """Windows-normalized basename: drop ADS suffix, trailing dots and spaces."""
    text = str(name or "").replace("\\", "/").split("/")[-1]
    if "::" in text:
        text = text.split("::", 1)[0]
    return text.rstrip(" .")


def _filename_is_code(name: str) -> bool:
    cleaned = _clean_filename(name)
    if not cleaned or cleaned in (".", ".."):
        return False
    lower = cleaned.lower()
    if lower in CODE_FILENAMES:
        return True
    if any(lower.startswith(prefix) for prefix in CODE_FILENAME_PREFIXES):
        return True
    if any(lower.endswith(suffix) for suffix in CODE_FILENAME_SUFFIXES):
        return True
    suffix = Path(lower).suffix
    return bool(suffix) and suffix in CODE_EXTENSIONS


def _resolve_candidate(path: str | Path, base: Path | None) -> Path | None:
    raw = Path(str(path))
    try:
        if raw.is_absolute():
            return raw
        if base is not None:
            return Path(base) / raw
        if raw.exists() or raw.is_symlink():
            return raw
    except OSError:
        return None
    return None


def _has_shebang(path: Path) -> bool:
    try:
        if not path.is_file():
            return False
        with path.open("rb") as handle:
            head = handle.read(128)
    except OSError:
        return False
    if head.startswith(b"\xef\xbb\xbf"):
        head = head[3:]
    return head.lstrip().startswith(b"#!")


def is_code_file(
    path: str | Path | None,
    *,
    base: Path | None = None,
) -> bool:
    """True when ``path`` is source code and must not be ingested as content.

    Checks the given name, a resolved symlink target when the path exists,
    and a ``#!`` shebang on extensionless files.
    """
    if path is None:
        return False
    text = str(path).strip().replace("\\", "/")
    if not text or text.endswith("/"):
        return False
    name = Path(text).name
    if _filename_is_code(name):
        return True

    resolved = _resolve_candidate(text, base)
    if resolved is None:
        return False
    try:
        is_link = resolved.is_symlink()
    except OSError:
        is_link = False
    if is_link:
        try:
            target = resolved.resolve()
        except OSError:
            target = None
        if target is not None and _filename_is_code(target.name):
            return True
        if target is not None and not Path(_clean_filename(target.name)).suffix:
            if _has_shebang(target):
                return True
    cleaned = _clean_filename(name)
    if cleaned and not Path(cleaned).suffix:
        probe = resolved
        try:
            if resolved.is_symlink():
                probe = resolved.resolve()
        except OSError:
            probe = resolved
        if _has_shebang(probe):
            return True
    return False


def classify_ingestion_candidate(
    path: str | Path | None,
    *,
    source: str | None = None,
    base: Path | None = None,
) -> dict[str, Any]:
    """Decide whether a path may be ingested as content.

    Code files are always refused, including when ``source`` is set and
    when the caller passed the path explicitly.
    """
    text = "" if path is None else str(path).strip()
    if not text:
        return {
            "ok": False,
            "ingest_as_content": False,
            "kind": "rejected",
            "reason": "path is required",
            "code_file": False,
            "source": source,
        }
    if is_code_file(text, base=base):
        return {
            "ok": False,
            "ingest_as_content": False,
            "kind": "code_ref",
            "reason": CODE_CONTENT_NOTE,
            "code_file": True,
            "source": source,
            "path": text.replace("\\", "/"),
        }
    return {
        "ok": True,
        "ingest_as_content": True,
        "kind": "content",
        "reason": "",
        "code_file": False,
        "source": source,
        "path": text.replace("\\", "/"),
    }


def default_wiki_sources(workspace: Path | None = None) -> dict[str, bool]:
    """Extras off, except a workspace whose product profile is Coder."""
    if workspace is not None:
        try:
            from . import product_resolve
            if str(product_resolve.resolve(workspace).get("id") or "") == "coding":
                return dict(CODER_WIKI_SOURCES)
        except Exception:  # noqa: BLE001
            pass
    return dict(DEFAULT_WIKI_SOURCES)


def sanitize_wiki_sources(
    raw: Any,
    *,
    base: dict[str, bool] | None = None,
    partial: bool = False,
) -> dict[str, bool]:
    """Return a complete sources map. Unknown keys and non-booleans fail."""
    current = dict(base) if base is not None else default_wiki_sources()
    if raw is None:
        return current
    if not isinstance(raw, dict):
        raise WikiSourcesError("wiki.sources must be an object")
    unknown = [
        str(k) for k in raw
        if str(k) not in SOURCE_KEYS and str(k) not in LEGACY_SOURCE_KEYS
    ]
    if unknown:
        raise WikiSourcesError(
            "unknown wiki.sources keys: " + ", ".join(sorted(unknown))
        )
    out = dict(current)
    for key in SOURCE_KEYS:
        if key not in raw:
            if partial:
                continue
            out[key] = bool(current.get(key, DEFAULT_WIKI_SOURCES[key]))
            continue
        value = raw[key]
        if not isinstance(value, bool):
            raise WikiSourcesError(f"{key} must be a JSON boolean")
        out[key] = value
    return out


def _legacy_sources(raw: dict[str, Any]) -> bool:
    return any(key in raw for key in LEGACY_SOURCE_KEYS) and not any(
        key in raw for key in (SOURCE_CHAT_HISTORY, SOURCE_THREAD_ARTIFACTS)
    )


def parse_stored_wiki_sources(
    raw: Any,
    *,
    workspace: Path | None = None,
) -> dict[str, bool]:
    """Load-time parse: keep valid booleans, default only invalid keys.

    A legacy map is migrated to extras off. Those old switches never
    fed curation, so an old ``true`` must not start ingestion.
    """
    if isinstance(raw, dict) and _legacy_sources(raw):
        return dict(DEFAULT_WIKI_SOURCES)
    out = default_wiki_sources(workspace)
    if not isinstance(raw, dict):
        return out
    for key in SOURCE_KEYS:
        if key not in raw:
            continue
        value = raw[key]
        if isinstance(value, bool):
            out[key] = value
            continue
        out[key] = False
    return out


def _wiki_obj(data: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    wiki = data.get("wiki")
    return dict(wiki) if isinstance(wiki, dict) else {}


def load_wiki_sources(workspace: Path) -> dict[str, bool]:
    """Resolved sources for this workspace. Missing file → defaults. No write."""
    data = modestore.load(workspace)
    raw = _wiki_obj(data).get("sources")
    if raw is None:
        return default_wiki_sources(workspace)
    return parse_stored_wiki_sources(raw, workspace=workspace)


def save_wiki_sources(
    workspace: Path,
    patch: Any,
    *,
    partial: bool = True,
) -> dict[str, bool]:
    """Persist wiki.sources. Creates mode.json in the state dir if needed."""
    def mutate(current: dict[str, Any]) -> dict[str, bool]:
        wiki = _wiki_obj(current)
        existing = parse_stored_wiki_sources(wiki.get("sources"), workspace=workspace)
        merged = sanitize_wiki_sources(patch, base=existing, partial=partial)
        wiki["sources"] = merged
        wiki["sources_migrated"] = True
        if "enabled" not in wiki:
            wiki["enabled"] = modestore.wiki_enabled(workspace)
        current["wiki"] = wiki
        return merged

    return modestore.update(workspace, mutate)


def load_github_config(workspace: Path) -> dict[str, Any]:
    data = modestore.load(workspace)
    raw = _wiki_obj(data).get("github")
    out = dict(DEFAULT_GITHUB_CONFIG)
    if not isinstance(raw, dict):
        return out
    repo = str(raw.get("repo") or "").strip()
    if repo and "/" in repo and " " not in repo and ".." not in repo:
        out["repo"] = repo
    if isinstance(raw.get("pulls"), bool):
        out["pulls"] = raw["pulls"]
    if isinstance(raw.get("comments"), bool):
        out["comments"] = raw["comments"]
    return out


def save_github_config(workspace: Path, patch: Any) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise WikiSourcesError("wiki.github must be an object")

    def mutate(current: dict[str, Any]) -> dict[str, Any]:
        wiki = _wiki_obj(current)
        merged = load_github_config(workspace)
        if "repo" in patch:
            repo = str(patch.get("repo") or "").strip()
            if repo and ("/" not in repo or " " in repo or ".." in repo):
                raise WikiSourcesError("repo must look like owner/name")
            merged["repo"] = repo
        for key in ("pulls", "comments"):
            if key in patch:
                if not isinstance(patch[key], bool):
                    raise WikiSourcesError(f"{key} must be a JSON boolean")
                merged[key] = patch[key]
        wiki["github"] = merged
        current["wiki"] = wiki
        return merged

    return modestore.update(workspace, mutate)


def graph_locations(workspace: Path) -> dict[str, Any]:
    from . import project_kg
    from . import watchfolders

    wiki = project_kg.wiki_root(workspace)
    sources = wiki / "sources"
    raw = project_kg.vault_root(workspace) / "raw"
    folders = []
    try:
        for row in watchfolders.list_folders(workspace):
            path = str(row.get("path") or "")
            if path:
                folders.append(path)
    except Exception:  # noqa: BLE001
        folders = []
    return {
        "sources": str(sources),
        "raw": str(raw),
        "registered_folders": folders,
    }


def sources_public_view(workspace: Path) -> dict[str, Any]:
    sources = load_wiki_sources(workspace)
    github_ok, github_reason = github_pr_fetch_allowed()
    effective = dict(sources)
    if not github_ok:
        effective[SOURCE_GITHUB_PR_EVIDENCE] = False
    profile = admin_policy.profile()
    return {
        "sources": sources,
        "effective_sources": effective,
        "defaults": default_wiki_sources(workspace),
        "github": load_github_config(workspace),
        "locations": graph_locations(workspace),
        "labels": dict(SOURCE_LABELS),
        "code_ingestion": {
            "allowed": False,
            "note": CODE_CONTENT_NOTE,
        },
        "policy": {
            "profile": profile,
            "github_pr_fetch_allowed": github_ok,
            "github_pr_fetch_reason": github_reason,
            "residency": enterprise_residency_constraint(),
        },
    }


def _read_json_file(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    try:
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _admin_project_kg_blocks() -> tuple[dict[str, Any], dict[str, Any], bool]:
    overlay_path = None
    for candidate in admin_policy.candidate_paths():
        try:
            if candidate.is_file():
                overlay_path = candidate
                break
        except OSError:
            continue
    baked_path = admin_policy.baked_path()
    overlay = _read_json_file(overlay_path)
    baked = _read_json_file(baked_path)
    overlay_kg = overlay.get("project_kg")
    baked_kg = baked.get("project_kg")
    return (
        dict(baked_kg) if isinstance(baked_kg, dict) else {},
        dict(overlay_kg) if isinstance(overlay_kg, dict) else {},
        bool(baked),
    )


def _tighten_bool(baked_val: Any, overlay_val: Any, default: bool, *, baked: bool) -> bool:
    if baked:
        base = bool(baked_val) if isinstance(baked_val, bool) else default
        if isinstance(overlay_val, bool):
            return bool(base and overlay_val)
        return base
    if isinstance(overlay_val, bool):
        return overlay_val
    if isinstance(baked_val, bool):
        return baked_val
    return default


def github_pr_fetch_allowed() -> tuple[bool, str]:
    """Whether this machine may fetch GitHub PRs as graph evidence."""
    if admin_policy.profile() != "enterprise":
        return True, ""
    baked_kg, overlay_kg, has_baked = _admin_project_kg_blocks()
    allowed = _tighten_bool(
        baked_kg.get("github_pr_evidence"),
        overlay_kg.get("github_pr_evidence"),
        False,
        baked=has_baked,
    )
    if not allowed:
        return False, "external GitHub PR fetch is disabled by enterprise policy"
    host = admin_policy.copilot_host().strip() or "github.com"
    url = (
        GITHUB_PR_FETCH_URL
        if host == "github.com"
        else f"https://{host}/api/v3/repos"
    )
    if not admin_policy.egress_allowed(url) and not admin_policy.egress_allowed(
        "https://api.github.com/repos"
    ):
        return False, "GitHub PR fetch is blocked by enterprise egress policy"
    return True, ""


def enterprise_residency_constraint() -> str:
    """Residency rule for project-KG ingestion jobs."""
    if admin_policy.profile() != "enterprise":
        return RESIDENCY_ANY_ALLOWED
    baked_kg, overlay_kg, has_baked = _admin_project_kg_blocks()
    raw = overlay_kg.get("residency")
    if has_baked and baked_kg.get("residency"):
        raw = baked_kg.get("residency")
        overlay_res = overlay_kg.get("residency")
        # Overlay may only tighten toward on-device.
        if overlay_res == RESIDENCY_ON_DEVICE:
            raw = RESIDENCY_ON_DEVICE
    value = str(raw or "").strip().lower()
    if value in (RESIDENCY_ON_DEVICE, RESIDENCY_COPILOT, RESIDENCY_ANY_ALLOWED):
        return value
    return RESIDENCY_COPILOT


def provider_residency(provider_id: str) -> str:
    pid = (provider_id or "").strip()
    if pid in ON_DEVICE_PROVIDERS:
        return RESIDENCY_ON_DEVICE
    if pid == COPILOT_PROVIDER:
        return RESIDENCY_COPILOT
    return RESIDENCY_EXTERNAL


def _model_allowed(provider: str, model: str | None, workspace: Path | None) -> bool:
    from .agents import orchestration_policy as orch_pol

    denied = orch_pol.get_denied_models(workspace)
    return orch_pol.model_allowed(provider, model, denied)


def check_model_and_residency(
    provider: str | None,
    model: str | None,
    *,
    workspace: Path | None = None,
) -> dict[str, str]:
    """Fail closed when the job's model or residency violates policy."""
    profile = admin_policy.profile()
    pid = (provider or "").strip()
    mid = (model or "").strip() or None
    if not pid:
        if profile == "enterprise":
            raise IngestionPolicyError(
                "project-KG ingestion requires an approved model under enterprise policy",
                code="model",
            )
        return {"provider": "", "model": mid or "", "residency": RESIDENCY_ANY_ALLOWED}
    if not admin_policy.provider_allowed(pid):
        raise IngestionPolicyError(
            f"provider {pid!r} is not allowed by enterprise model policy",
            code="model",
        )
    if mid and not _model_allowed(pid, mid, workspace):
        raise IngestionPolicyError(
            f"model {pid}/{mid} is not allowed by model policy",
            code="model",
        )
    residency = provider_residency(pid)
    constraint = enterprise_residency_constraint()
    if constraint == RESIDENCY_ANY_ALLOWED:
        return {"provider": pid, "model": mid or "", "residency": residency}
    if constraint == RESIDENCY_ON_DEVICE and residency != RESIDENCY_ON_DEVICE:
        raise IngestionPolicyError(
            f"provider {pid!r} violates enterprise residency policy "
            f"(on-device models only)",
            code="residency",
        )
    if constraint == RESIDENCY_COPILOT and residency not in (
        RESIDENCY_ON_DEVICE,
        RESIDENCY_COPILOT,
    ):
        raise IngestionPolicyError(
            f"provider {pid!r} violates enterprise residency policy "
            f"(Copilot or on-device models only)",
            code="residency",
        )
    return {"provider": pid, "model": mid or "", "residency": residency}


def authorize_ingestion_job(
    workspace: Path,
    *,
    provider: str | None = None,
    model: str | None = None,
    sources: dict[str, bool] | None = None,
    paths: list[str] | None = None,
    fetch_github_pr: bool = False,
) -> dict[str, Any]:
    """Gate a project-KG ingestion job. Raises IngestionPolicyError on refusal.

    Code paths in ``paths`` are refused as content. Callers that need a
    code link should build a ``CodeEvidenceRef`` instead.
    """
    resolved = (
        sanitize_wiki_sources(sources, partial=True)
        if sources is not None
        else load_wiki_sources(workspace)
    )
    model_info = check_model_and_residency(provider, model, workspace=workspace)
    wants_github = bool(fetch_github_pr or resolved.get(SOURCE_GITHUB_PR_EVIDENCE))
    github_ok, github_reason = github_pr_fetch_allowed()
    if wants_github and not github_ok:
        raise IngestionPolicyError(github_reason, code="github_pr")
    refused: list[dict[str, Any]] = []
    accepted: list[str] = []
    for raw in paths or []:
        verdict = classify_ingestion_candidate(raw, base=workspace)
        if verdict["ingest_as_content"]:
            accepted.append(str(verdict.get("path") or raw))
        else:
            refused.append(verdict)
    enabled = [key for key in SOURCE_KEYS if resolved.get(key)]
    return {
        "ok": True,
        "sources": resolved,
        "enabled": enabled,
        "accepted_paths": accepted,
        "refused_paths": refused,
        "model": model_info,
        "github_pr_fetch_allowed": github_ok,
        "profile": admin_policy.profile(),
    }


def assert_content_path(path: str | Path, *, base: Path | None = None) -> None:
    """Raise WikiSourcesError when ``path`` is a code file."""
    verdict = classify_ingestion_candidate(path, base=base)
    if not verdict["ingest_as_content"]:
        raise WikiSourcesError(str(verdict.get("reason") or CODE_CONTENT_NOTE))
