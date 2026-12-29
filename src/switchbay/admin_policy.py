"""Machine-level admin policy. The daemon never writes this file.

Default profile is ``open`` (today's product: every provider, HF
downloads on). ``SWITCHBAY_PROFILE=enterprise`` or an admin file with
``"profile": "enterprise"`` locks to Copilot + local models and turns
off EDR-noisy hooks. Admins can flip individual flags back on — in
particular ``hf_model_download`` — in the admin file at packaging
time or via MDM overlay.

Search order (first existing file wins):

  1. ``$SWITCHBAY_ADMIN_POLICY``
  2. ``%ProgramData%\\SwitchBay\\admin.json``  (Windows MDM)
  3. ``/Library/Application Support/SwitchBay/admin.json``  (macOS MDM)
  4. ``/etc/switchbay/admin.json``
  5. ``<repo>/admin.json``  (optional drop-in next to the checkout;
     ``service install --enterprise-user`` writes this without
     machine-admin rights)

``SWITCHBAY_PROFILE=open`` is the default. Enterprise payloads stamp
``SWITCHBAY_PROFILE=enterprise``.

The file is admin-owned. Do not put it in ``~/.config/switchbay`` —
that tree is user-writable and the daemon *does* write there.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

log = logging.getLogger("switchbay.admin_policy")

# Consumer / git-checkout default. Enterprise packages stamp
# SWITCHBAY_PROFILE=enterprise (or drop an admin.json).
DEFAULT_PROFILE = "open"

ENTERPRISE_PROVIDERS: frozenset[str] = frozenset({
    "github_copilot",
    "llamacpp",
    "mlx",
    "ollama",
})

# Feature flags. True = allowed. Enterprise defaults lock the ones
# that download, mutate the machine, or phone home outside Copilot.
FEATURE_DEFAULTS_OPEN: dict[str, bool] = {
    "in_app_update": True,
    "install_skills_npx": True,
    "ce_auto_setup": True,
    "ce_bundled_setup": True,
    "uv_python_install": True,
    "scan_other_app_caches": True,
    "hf_model_download": True,
    "comms_streams": True,
    "github_share": True,
    "media_generation": True,
    "user_mcp_servers": True,
    "watch_folders": True,
    "interactive_terminal": True,
    "agent_run_command": True,
    "demo_workspace": True,
    # Optional PATH harness for hired packages. Not a lockfile pin.
    "pi_harness": True,
    # Local Playwright CLI for agents. Installs with the product
    # unless the installer is passed --no-browser.
    "browser_use": True,
    # Workspace web search/fetch. Default on here means the *user*
    # may enable per-workspace policy (still default-off in the
    # workspace file). Not a blanket grant.
    "web_egress": True,
    # Workspace Browser use and Computer use switches. Default on
    # here means the user may enable them (still default-off in the
    # workspace file). Separate from browser_use (the Playwright CLI).
    "computer_use": True,
    # Shared threads. On means the user may configure a sync server.
    # Sharing stays off until a server URL or enterprise backend is set.
    "thread_sharing": True,
    # First-use download of on-device voice models. Off in enterprise
    # until IT opts in. Files already on disk still work when this is off.
    "local_voice_download": True,
}

FEATURE_DEFAULTS_ENTERPRISE: dict[str, bool] = {
    **FEATURE_DEFAULTS_OPEN,
    "in_app_update": False,
    # VS Code parity: users may `npx`/`uvx skills add` unless IT locks it.
    "install_skills_npx": True,
    "ce_auto_setup": False,
    # The vendored, install-root-pinned CE setup entry point is safe to run.
    # This is distinct from permitting arbitrary/global skill setup scripts.
    "ce_bundled_setup": True,
    "uv_python_install": False,
    "scan_other_app_caches": False,
    "hf_model_download": False,
    "comms_streams": False,
    "github_share": False,
    "media_generation": False,
    "user_mcp_servers": True,
    "watch_folders": True,
    "interactive_terminal": True,
    "agent_run_command": True,
    "demo_workspace": False,
    # Pi is a bash-capable Node CLI. Off until IT opts in.
    "pi_harness": False,
    # Local browser (Playwright CLI) reaches the network from the
    # endpoint. Off until IT opts in. Install skips the CLI, and
    # agents do not receive the skill or the tool.
    "browser_use": False,
    # Open-web search/fetch stays off until IT opts in. Model API
    # transport is a separate allowlist (egress_allowed).
    "web_egress": False,
    # Workspace Browser use and Computer use. Off until IT opts in.
    # Separate from browser_use. A baked false cannot be turned back on.
    "computer_use": False,
    # Shared threads leave the machine. Off until IT opts in and sets
    # thread_sync.server_url (or allows the user to).
    "thread_sharing": False,
    "local_voice_download": False,
}

_cache: dict[str, Any] | None = None
_cache_key: tuple[str, ...] | None = None


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def candidate_paths() -> list[Path]:
    out: list[Path] = []
    env = (os.environ.get("SWITCHBAY_ADMIN_POLICY") or "").strip()
    if env:
        out.append(Path(env).expanduser())
    if sys.platform == "win32":
        pd = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
        out.append(Path(pd) / "SwitchBay" / "admin.json")
    if sys.platform == "darwin":
        out.append(Path("/Library/Application Support/SwitchBay/admin.json"))
    out.append(Path("/etc/switchbay/admin.json"))
    out.append(_repo_root() / "admin.json")
    return out


def _existing_path() -> Path | None:
    for p in candidate_paths():
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return None


def _profile_override() -> str | None:
    raw = (os.environ.get("SWITCHBAY_PROFILE") or "").strip().lower()
    if raw in ("open", "enterprise"):
        return raw
    return None


def _read_file(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        log.warning("admin policy %s unreadable: %s", path, e)
        return {}
    return data if isinstance(data, dict) else {}


def install_root() -> Path | None:
    env = (os.environ.get("SWITCHBAY_INSTALL_ROOT") or "").strip()
    if env:
        return Path(env).expanduser()
    repo = _repo_root()
    if (repo / "admin.baked.json").is_file() or (repo / "SWITCHBAY_PROFILE").is_file():
        return repo
    return None


def baked_path() -> Path | None:
    root = install_root()
    if root is None:
        return None
    p = root / "admin.baked.json"
    return p if p.is_file() else None


def _mtime(path: Path | None) -> str:
    if path is None:
        return ""
    try:
        return str(path.stat().st_mtime_ns)
    except OSError:
        return "err"


def _merge_features(base: dict[str, bool], overlay: Any, *, tighten_only: bool) -> dict[str, bool]:
    out = dict(base)
    if not isinstance(overlay, dict):
        return out
    for k, v in overlay.items():
        if k not in out:
            continue
        flag = bool(v)
        out[k] = bool(out[k] and flag) if tighten_only else flag
    return out


def _merge_providers(base: dict[str, bool], overlay: Any, *, tighten_only: bool) -> dict[str, bool]:
    out = dict(base)
    if not isinstance(overlay, dict):
        return out
    for k, v in overlay.items():
        kid = str(k).strip()
        if not kid:
            continue
        flag = bool(v)
        if tighten_only and kid in out:
            out[kid] = bool(out[kid] and flag)
        elif tighten_only:
            out[kid] = flag and (kid in ENTERPRISE_PROVIDERS)
        else:
            out[kid] = flag
    return out


def _as_allowlist(raw: Any, default: str | list = "*") -> str | list[str]:
    if raw is None:
        return default
    if raw == "*" or raw is True:
        return "*"
    if raw is False or raw == []:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    return default


_SYNC_BACKENDS = ("e2ee", "teams", "slack")


def _parse_thread_sync(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {"backends": ["e2ee"], "server_url": "", "lock": False}
    listed = raw.get("backends")
    if isinstance(listed, list) and listed:
        backends = [str(item) for item in listed if str(item) in _SYNC_BACKENDS]
    else:
        backends = ["e2ee"]
    if not backends:
        backends = ["e2ee"]
    return {
        "backends": backends,
        "server_url": str(raw.get("server_url") or "").strip().rstrip("/"),
        "lock": bool(raw.get("lock")),
    }


def _resolve_product(
    baked_data: dict[str, Any], overlay: dict[str, Any], *, tighten: bool,
) -> dict[str, Any]:
    """Admin product pin. Overlay may only restrict a baked allow list."""
    baked = baked_data.get("product") if isinstance(baked_data.get("product"), dict) else {}
    over = overlay.get("product") if isinstance(overlay.get("product"), dict) else {}
    if not baked and not over:
        return {}
    lock = bool(baked.get("lock") or over.get("lock"))
    definition = str(over.get("definition") or baked.get("definition") or "").strip()
    if tighten and baked.get("lock"):
        lock = True
        definition = str(baked.get("definition") or definition).strip()
    baked_allow = _allow_ids(baked.get("allow"))
    over_allow = _allow_ids(over.get("allow"))
    allow: list[str] | None
    if baked_allow is None:
        allow = over_allow
    elif over_allow is None:
        allow = baked_allow
    elif tighten:
        allowed = set(baked_allow)
        allow = [ident for ident in over_allow if ident in allowed]
    else:
        allow = over_allow
    out: dict[str, Any] = {"lock": lock}
    if definition:
        out["definition"] = definition
    if allow is not None:
        out["allow"] = allow
    return out


def _allow_ids(raw: Any) -> list[str] | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        return None
    out: list[str] = []
    for item in raw:
        text = str(item or "").strip().lower()
        if text and text not in out:
            out.append(text)
    return out


def _preview_defaults() -> dict[str, Any]:
    return {
        "allow_user_approvals": True,
        "allowed_commands": [],
        "denied_commands": [],
    }


def _env_hash(env: dict[str, str]) -> str:
    blob = json.dumps(env, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _parse_env_files(raw: Any) -> list[dict[str, str]] | None:
    if raw is None:
        return []
    if not isinstance(raw, list):
        return None
    out: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        path = item.get("path")
        digest = item.get("sha256")
        if not isinstance(path, str) or not path.strip():
            return None
        if not isinstance(digest, str) or not digest.strip():
            return None
        out.append({"path": path.strip(), "sha256": digest.strip()})
    return out


def _parse_str_map(raw: Any) -> dict[str, str] | None:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        return None
    out: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            return None
        out[key] = value
    return dict(sorted(out.items()))


def _parse_preview_rule(raw: Any) -> dict[str, Any] | None:
    """Parse one preview command rule. Raw env values are hashed, then dropped."""
    if not isinstance(raw, dict):
        return None
    argv = raw.get("argv")
    if argv is None:
        argv = raw.get("command")
    if not isinstance(argv, list) or not all(isinstance(part, str) for part in argv):
        return None
    static_dir = raw.get("static_dir")
    static_text = static_dir.strip() if isinstance(static_dir, str) and static_dir.strip() else None
    if not argv and static_text is None:
        return None
    cwd = raw.get("cwd", ".")
    if not isinstance(cwd, str) or not cwd.strip():
        return None
    hashes: dict[str, str] | None
    if "script_hashes" not in raw or raw.get("script_hashes") is None:
        hashes = None
    else:
        raw_hashes = raw.get("script_hashes")
        if not isinstance(raw_hashes, dict):
            return None
        hashes = {}
        for key, value in raw_hashes.items():
            if not isinstance(key, str) or not isinstance(value, str):
                return None
            hashes[key] = value
    env_hash = raw.get("env_hash")
    if isinstance(env_hash, str) and env_hash.strip():
        pinned_env = env_hash.strip()
    elif "env" in raw:
        env_map = _parse_str_map(raw.get("env"))
        if env_map is None:
            return None
        pinned_env = _env_hash(env_map)
    else:
        pinned_env = _env_hash({})
    env_files = _parse_env_files(raw.get("env_files"))
    if env_files is None:
        return None
    permissions = _parse_str_map(raw.get("permissions_policy"))
    if permissions is None:
        return None
    return {
        "argv": list(argv),
        "cwd": cwd.strip(),
        "script_hashes": hashes,
        "static_dir": static_text,
        "env_hash": pinned_env,
        "env_files": env_files,
        "permissions_policy": permissions,
    }


def _parse_preview_rules(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        log.warning("admin policy preview commands must be a list")
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        parsed = _parse_preview_rule(item)
        if parsed is None:
            log.warning("admin policy preview command ignored")
            continue
        out.append(parsed)
    return out


def _parse_preview(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return _preview_defaults()
    allow = raw.get("allow_user_approvals", True)
    if not isinstance(allow, bool):
        log.warning("admin policy preview.allow_user_approvals must be a boolean")
        allow = False
    return {
        "allow_user_approvals": allow,
        "allowed_commands": _parse_preview_rules(raw.get("allowed_commands")),
        "denied_commands": _parse_preview_rules(raw.get("denied_commands")),
    }


def _rule_key(rule: dict[str, Any]) -> str:
    return json.dumps(
        {
            "argv": rule.get("argv"),
            "cwd": rule.get("cwd"),
            "script_hashes": rule.get("script_hashes"),
            "static_dir": rule.get("static_dir"),
            "env_hash": rule.get("env_hash"),
            "env_files": rule.get("env_files"),
            "permissions_policy": rule.get("permissions_policy"),
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def _union_rules(
    left: list[dict[str, Any]],
    right: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for rule in list(left) + list(right):
        key = _rule_key(rule)
        if key in seen:
            continue
        seen.add(key)
        out.append(rule)
    return out


def _intersect_rules(
    baked: list[dict[str, Any]],
    overlay: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    allowed = {_rule_key(rule) for rule in overlay}
    return [rule for rule in baked if _rule_key(rule) in allowed]


def _resolve_preview(
    baked_data: dict[str, Any],
    overlay: dict[str, Any],
    *,
    tighten: bool,
) -> dict[str, Any]:
    """Resolve org preview command rules.

    A missing section keeps the default: user approvals allowed, and
    empty allow and deny lists. When a baked file locks the install,
    an overlay may only tighten a baked ``preview`` block.
    """
    baked_has = isinstance(baked_data.get("preview"), dict)
    over_has = isinstance(overlay.get("preview"), dict)
    baked = _parse_preview(baked_data.get("preview")) if baked_has else None
    over = _parse_preview(overlay.get("preview")) if over_has else None
    if baked is None and over is None:
        return _preview_defaults()
    if baked is None:
        return over if over is not None else _preview_defaults()
    if over is None:
        return baked
    if not tighten:
        return over
    allow = bool(baked["allow_user_approvals"])
    raw_over = overlay.get("preview") if isinstance(overlay.get("preview"), dict) else {}
    if "allow_user_approvals" in raw_over:
        allow = bool(baked["allow_user_approvals"] and over["allow_user_approvals"])
    denied = _union_rules(baked["denied_commands"], over["denied_commands"])
    if "allowed_commands" in raw_over:
        allowed = _intersect_rules(baked["allowed_commands"], over["allowed_commands"])
    else:
        allowed = list(baked["allowed_commands"])
    return {
        "allow_user_approvals": allow,
        "allowed_commands": allowed,
        "denied_commands": denied,
    }


def _resolve_thread_sync(baked_data: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Locked policy wins. Otherwise the overlay replaces the baked block."""
    baked = baked_data.get("thread_sync") if isinstance(baked_data.get("thread_sync"), dict) else None
    over = overlay.get("thread_sync") if isinstance(overlay.get("thread_sync"), dict) else None
    baked_parsed = _parse_thread_sync(baked) if baked is not None else None
    over_parsed = _parse_thread_sync(over) if over is not None else None
    if baked_parsed and baked_parsed["lock"]:
        return baked_parsed
    if over_parsed and over_parsed["lock"]:
        return over_parsed
    if over_parsed:
        return over_parsed
    if baked_parsed:
        return baked_parsed
    return {"backends": ["e2ee"], "server_url": "", "lock": False}


def load(*, force: bool = False) -> dict[str, Any]:
    """Resolved policy. Cached per (path, mtime, env profile)."""
    global _cache, _cache_key
    overlay_path = _existing_path()
    baked = baked_path()
    key = (
        str(overlay_path) if overlay_path else "",
        _mtime(overlay_path),
        str(baked) if baked else "",
        _mtime(baked),
        os.environ.get("SWITCHBAY_PROFILE") or "",
        os.environ.get("SWITCHBAY_ADMIN_POLICY") or "",
        os.environ.get("SWITCHBAY_INSTALL_ROOT") or "",
    )
    if not force and _cache is not None and _cache_key == key:
        return _cache
    overlay = _read_file(overlay_path) if overlay_path is not None else {}
    baked_data = _read_file(baked) if baked is not None else {}
    tighten = bool(baked_data)
    allow_override = bool(baked_data.get("allow_profile_override")) if baked_data else True
    env_profile = _profile_override()
    file_profile = str(
        (baked_data.get("profile") if baked_data else None)
        or overlay.get("profile") or ""
    ).strip().lower()
    if tighten and not allow_override:
        profile = str(baked_data.get("profile") or "enterprise").strip().lower()
    else:
        profile = env_profile or file_profile or DEFAULT_PROFILE
    if profile not in ("open", "enterprise"):
        profile = DEFAULT_PROFILE

    features = dict(
        FEATURE_DEFAULTS_ENTERPRISE if profile == "enterprise"
        else FEATURE_DEFAULTS_OPEN
    )
    features = _merge_features(features, baked_data.get("features"), tighten_only=False)
    features = _merge_features(features, overlay.get("features"), tighten_only=tighten)

    providers: dict[str, bool] = {}
    providers = _merge_providers(providers, baked_data.get("providers"), tighten_only=False)
    providers = _merge_providers(providers, overlay.get("providers"), tighten_only=tighten)

    copilot = {}
    for src in (baked_data, overlay):
        raw = src.get("copilot")
        if isinstance(raw, dict):
            copilot.update(raw)
    network = {}
    for src in (baked_data, overlay):
        raw = src.get("network")
        if isinstance(raw, dict):
            network.update(raw)
    mcp = {}
    for src in (baked_data, overlay):
        raw = src.get("mcp")
        if isinstance(raw, dict):
            mcp.update(raw)
    skills = {}
    for src in (baked_data, overlay):
        raw = src.get("skills")
        if isinstance(raw, dict):
            skills.update(raw)
    paths = {}
    for src in (baked_data, overlay):
        raw = src.get("paths")
        if isinstance(raw, dict):
            paths.update(raw)
    updates = {}
    for src in (baked_data, overlay):
        raw = src.get("updates")
        if isinstance(raw, dict):
            updates.update(raw)
    comms: dict[str, Any] = {}
    for src in (baked_data, overlay):
        raw = src.get("comms")
        if isinstance(raw, dict):
            comms.update(raw)
    orchestration_admin: dict[str, Any] = {}
    for src in (baked_data, overlay):
        raw = src.get("orchestration")
        if isinstance(raw, dict):
            orchestration_admin.update(raw)
    baked_orch = baked_data.get("orchestration") if isinstance(baked_data.get("orchestration"), dict) else {}
    overlay_orch = overlay.get("orchestration") if isinstance(overlay.get("orchestration"), dict) else {}
    baked_cap = _positive_int_cap(baked_orch.get("max_live_workers"))
    overlay_cap = _positive_int_cap(overlay_orch.get("max_live_workers"))
    if baked_cap is not None and overlay_cap is not None:
        # Overlay may only tighten (lower) a baked ceiling.
        orchestration_admin["max_live_workers"] = min(baked_cap, overlay_cap)
    elif baked_cap is not None:
        orchestration_admin["max_live_workers"] = baked_cap
    elif overlay_cap is not None:
        orchestration_admin["max_live_workers"] = overlay_cap
    else:
        orchestration_admin.pop("max_live_workers", None)

    # Federation sections. Absent from both files means "use the profile
    # default" — the key is omitted so federation.policy can tell.
    federation: dict[str, Any] = {}
    for name in ("graph_mounts", "sources", "public_writes", "classification_review", "exports"):
        merged: dict[str, Any] = {}
        found = False
        for src in (baked_data, overlay):
            raw = src.get(name)
            if isinstance(raw, dict):
                merged.update(raw)
                found = True
        if found:
            federation[name] = merged

    resolved = {
        "profile": profile,
        "source": str(overlay_path) if overlay_path else (str(baked) if baked else None),
        "baked": str(baked) if baked else None,
        "features": features,
        "providers": providers,
        "copilot": copilot,
        "network": network,
        "mcp": mcp,
        "skills": skills,
        "paths": paths,
        "updates": updates,
        "comms": comms,
        "orchestration": orchestration_admin,
        "allow_profile_override": allow_override,
        "tighten": tighten,
        "thread_sync": _resolve_thread_sync(baked_data, overlay),
        "preview": _resolve_preview(baked_data, overlay, tighten=tighten),
        "product": _resolve_product(baked_data, overlay, tighten=tighten),
        **federation,
    }
    _cache, _cache_key = resolved, key
    return resolved


def reset_cache() -> None:
    """Tests only."""
    global _cache, _cache_key
    _cache, _cache_key = None, None


def profile() -> str:
    return str(load()["profile"])


def preview_commands() -> dict[str, Any]:
    """Org preview command rules. Applied only under the enterprise profile."""
    data = load().get("preview")
    if not isinstance(data, dict):
        return _preview_defaults()
    return {
        "allow_user_approvals": bool(data.get("allow_user_approvals", True)),
        "allowed_commands": list(data.get("allowed_commands") or []),
        "denied_commands": list(data.get("denied_commands") or []),
    }


def feature_enabled(name: str) -> bool:
    feats = load()["features"]
    if name not in feats:
        return profile() != "enterprise"
    return bool(feats[name])


def feature_error(name: str) -> str:
    return f"disabled by admin policy ({name})"


def provider_allowed(provider_id: str) -> bool:
    pid = (provider_id or "").strip()
    if not pid:
        return False
    if pid == "mlx" and sys.platform != "darwin":
        return False
    data = load()
    explicit = data["providers"]
    if pid in explicit:
        return bool(explicit[pid])
    if data["profile"] == "enterprise":
        return pid in ENTERPRISE_PROVIDERS
    return True


def preferred_provider_order() -> tuple[str, ...]:
    """First allowed provider id, Copilot then local, then the rest."""
    preferred = ("github_copilot", "llamacpp", "mlx", "ollama")
    return tuple(p for p in preferred if provider_allowed(p))


def public_view() -> dict[str, Any]:
    """Safe JSON for the Settings UI (no filesystem internals beyond path)."""
    data = load()
    return {
        "profile": data["profile"],
        "source": data["source"],
        "features": dict(data["features"]),
        "providers": dict(data["providers"]),
        "copilot": {
            "host": copilot_host(),
            "lock_host": copilot_lock_host(),
        },
        "mcp_allowlist": mcp_allowlist(),
        "skills_allowlist": skills_allowlist(),
        "pty_available": True,
        "thread_sync": dict(data.get("thread_sync") or {}),
        "product": dict(data.get("product") or {}),
    }


def copilot_host() -> str:
    raw = str((load().get("copilot") or {}).get("host") or "").strip()
    return raw or "github.com"


def copilot_sso_slug() -> str:
    return str((load().get("copilot") or {}).get("sso_slug") or "").strip()


def copilot_lock_host() -> bool:
    data = load()
    if "lock_host" in (data.get("copilot") or {}):
        return bool(data["copilot"]["lock_host"])
    return data["profile"] == "enterprise"


def bind_host() -> str:
    raw = str((load().get("network") or {}).get("bind_host") or "").strip()
    return raw or "127.0.0.1"


def bind_port() -> int | None:
    raw = (load().get("network") or {}).get("bind_port")
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return None
    return n if 1 <= n <= 65535 else None


def workspaces_home_policy() -> str | None:
    raw = str((load().get("paths") or {}).get("workspaces_home") or "").strip()
    return raw or None


def allow_synced_workspaces() -> bool:
    paths = load().get("paths") or {}
    if "allow_synced_workspaces" in paths:
        return bool(paths["allow_synced_workspaces"])
    return profile() != "enterprise"


def mcp_allowlist() -> str | list[str]:
    return _as_allowlist((load().get("mcp") or {}).get("allowlist"), "*")


def skills_allowlist() -> str | list[str]:
    return _as_allowlist((load().get("skills") or {}).get("allowlist"), "*")


def _ref_allowed(ref: str, allow: str | list[str]) -> bool:
    import fnmatch
    r = (ref or "").strip()
    if not r:
        return False
    if allow == "*":
        return True
    if not allow:
        return False
    for pat in allow:
        if fnmatch.fnmatch(r, pat) or r.startswith(pat.rstrip("*")):
            return True
    return False


def mcp_entry_allowed(name: str, command: str = "", url: str = "") -> bool:
    blob = " ".join(x for x in (name, command, url) if x)
    return _ref_allowed(blob, mcp_allowlist()) or _ref_allowed(name, mcp_allowlist())


def skills_ref_allowed(ref: str) -> bool:
    return _ref_allowed(ref, skills_allowlist())


DEFAULT_UPDATE_REPO = "benjsmith/switchbay"


def update_repo() -> str:
    """GitHub owner/name used by Settings → Update for Switch Bay itself."""
    raw = str((load().get("updates") or {}).get("repo") or "").strip()
    if raw.count("/") == 1 and ".." not in raw and " " not in raw:
        return raw
    return DEFAULT_UPDATE_REPO


def _positive_int_cap(raw: Any) -> int | None:
    """Valid positive live-seat cap, or None if unset/malformed.

    Rejects bools (a subclass of int) and non-integral numbers so
    ``True`` / ``4.9`` never become 1 / 4. Decimal digit strings such
    as ``"5"`` are accepted. Zero and negatives are not caps.
    """
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith("+"):
            s = s[1:]
        if s.isdigit():
            try:
                n = int(s, 10)
            except ValueError:
                # isdigit also accepts characters int cannot parse; very
                # long digit strings can exceed Python's conversion limit.
                return None
            return n if n > 0 else None
        return None
    return None


def max_live_workers_ceiling() -> int | None:
    """Admin live-seat ceiling, or None if unset. May only tighten."""
    raw = (load().get("orchestration") or {}).get("max_live_workers")
    return _positive_int_cap(raw)


def update_include_skills() -> bool:
    """Whether Settings → Update may touch curiosity-engine / merge.

    Enterprise defaults to Switch Bay only (skills come from the
    bake / vendor tree). Open profile still updates bundled skills.
    """
    data = load().get("updates") or {}
    if "include_skills" in data:
        return bool(data["include_skills"])
    return profile() != "enterprise"


def stamp_enterprise_user_policy(repo: Path | None = None) -> Path:
    """Write ``<repo>/admin.json`` from the enterprise template.

    No ``/Library`` or ProgramData write — testers and ``service
    install --enterprise-user`` use this instead of machine admin.
    Overlay-only (no ``admin.baked.json``), so a tester can still
    flip ``features.in_app_update`` in the file.
    """
    dest_root = repo if repo is not None else _repo_root()
    dest = dest_root / "admin.json"
    template = _repo_root() / "config" / "admin.enterprise.json"
    data = _read_file(template) if template.is_file() else {}
    if not data:
        data = {
            "profile": "enterprise",
            "features": dict(FEATURE_DEFAULTS_ENTERPRISE),
        }
    data["profile"] = "enterprise"
    data["allow_profile_override"] = True
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    reset_cache()
    return dest


def derived_copilot_hosts() -> list[str]:
    host = copilot_host().lower()
    out = {host}
    if host == "github.com":
        out.update({
            "api.github.com", "api.githubcopilot.com",
            "github.com", "copilot-proxy.githubusercontent.com",
        })
    else:
        out.update({host, f"api.{host}"})
    return sorted(out)


def egress_allowed(url: str) -> bool:
    from urllib.parse import urlparse
    if profile() != "enterprise":
        return True
    raw = (url or "").strip()
    if not raw:
        return False
    host = (urlparse(raw).hostname or "").lower()
    if host in ("127.0.0.1", "localhost", "::1"):
        return True
    extra = (load().get("network") or {}).get("egress_allowlist")
    allow = set(derived_copilot_hosts())
    if feature_enabled("hf_model_download"):
        allow.update({
            "huggingface.co", "hf.co", "cdn-lfs.huggingface.co",
            "cas-bridge.xethub.hf.co",
        })
    if feature_enabled("local_voice_download"):
        allow.update({
            "huggingface.co", "hf.co", "cdn-lfs.huggingface.co",
            "cas-bridge.xethub.hf.co",
            "download.moonshine.ai",
            "github.com",
            "raw.githubusercontent.com",
            "objects.githubusercontent.com",
        })
    if feature_enabled("in_app_update"):
        allow.update({
            "github.com", "api.github.com",
            "codeload.github.com", "raw.githubusercontent.com",
            "objects.githubusercontent.com",
        })
    if isinstance(extra, list) and extra:
        allow.update({str(x).strip().lower() for x in extra if str(x).strip()})
    if host in allow:
        return True
    return any(host.endswith("." + h) for h in allow if h)
