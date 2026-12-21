"""General user-level application preferences.

Distinct from `llm_config` (LLM provider/model prefs) and `workspaces`
(the workspace registry): this is the catch-all for small global toggles
that aren't tied to a single subsystem. Stored next to the other config
at `$XDG_CONFIG_HOME/switchbay/settings.json` (default
`~/.config/switchbay/settings.json`).

Shape (all keys optional; absent → documented default):

  {
    "rail_history_local": true,   # see below
    "workspaces_home": "~/Workspaces",   # see below
    "orchestration_preference": 0.5,  # 0 Economy … 1 Maximum
    "orchestration_denied_models": []  # global Auto-mode allowlist; workspaces inherit unless they set a local override
    "proxied_skill_embeds": false  # Phase 4a: Graph/Agents via /embed/*
    "wiki_health_checks": true,   # background link + asset checks
    "wiki_health_model_check": true,   # cheap model call for unclear findings
    "wiki_health_model_check_allow_api": false,   # paid API key allowed for it
    "wiki_health_auto_fix": false,   # start health fixes without asking first
    "curate_usage_cap": 3   # all curate runs a day; absent = no cap
  }

The wiki-health keys are described in docs/wiki-health.md.
`curate_usage_cap` counts every curate run in a day, manual ones
included. Unset, there is no limit and a health fix starts on its own.
Set, each health fix asks on the rail first, a curate you start asks once
80% of the cap is used, and no curate starts past the cap unless you
raise it.

`rail_history_local` — where the per-workspace rail-history DB
(`conversations.db`) lives:
  * true (default) — in the machine-local state root (see `statedir`),
    off any sync service: fast + corruption-safe, but does not roam.
    This is the default because a live WAL-mode SQLite file on a sync
    service corrupts when the db and its -wal/-shm sidecars upload out
    of step (the charter forbids sqlite on synced paths).
  * false — inside `<workspace>/.workbench/state/`, so it ROAMS across
    machines with whatever sync service backs the workspace folder.
    Opt-in for users who want chat history to follow them, accepting the
    corruption risk; the robust long-term form is to roam an export
    rather than the live DB.
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any

from . import workspaces
from . import atomicio

_SETTINGS_LOCK = threading.RLock()


def _path():
    return workspaces.config_dir() / "settings.json"


def load() -> dict[str, Any]:
    p = _path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save(data: dict[str, Any]) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_json_atomic(p, data)


def settings_lock() -> threading.RLock:
    """Process-wide lock for settings.json read-modify-write."""
    return _SETTINGS_LOCK


def get_rail_history_local() -> bool:
    # Default TRUE: a live WAL-mode SQLite file on a cloud-sync service
    # (iCloud/Dropbox/OneDrive) corrupts when the db and its -wal/-shm
    # sidecars upload out of step — the charter forbids sqlite on synced
    # paths. Machine-local is the safe default; users who want history to
    # roam opt in via the Settings toggle (stored `false`, preserved by
    # the explicit default here). On the next boot after this change,
    # `_ensure_rail_history_location` migrates an existing in-workspace DB
    # (+ sidecars) into the state root.
    return bool(load().get("rail_history_local", True))


def set_rail_history_local(value: bool) -> None:
    data = load()
    data["rail_history_local"] = bool(value)
    save(data)


# `embedding_backend` — which backend powers Tier-3 semantic recall:
#   * "auto" (default) — LOCAL only: fastembed (ONNX) if installed, else
#     sentence-transformers, else FTS-only. Nothing leaves the machine.
#   * "openai" / "gemini" — VENDOR API: rail text is sent to that
#     provider's embeddings endpoint (reuses its configured key). Opt-in
#     ONLY — it trades the local-privacy guarantee for zero local ML.
# A vendor backend requesting a wrong/absent key fails soft to FTS-only.
_EMBED_BACKENDS = ("auto", "openai", "gemini")


def get_embedding_backend() -> str:
    v = str(load().get("embedding_backend") or "auto").strip().lower()
    return v if v in _EMBED_BACKENDS else "auto"


def set_embedding_backend(value: str) -> None:
    v = str(value or "auto").strip().lower()
    if v not in _EMBED_BACKENDS:
        raise ValueError(f"embedding_backend must be one of {_EMBED_BACKENDS}")
    data = load()
    data["embedding_backend"] = v
    save(data)


# `workspaces_home` — the fixed home directory where NEW workspaces
# born inside switchbay (merge results, split-offs, wizard-created)
# land, and where the migrate-into-home affordance moves existing
# ones (stage-5 design pass, 2026-07-05). Default `~/Workspaces`.
# The ONE user decision is cloud tracking: pointing it at
# `~/Documents/Workspaces` (or a Dropbox/Drive path) makes every
# workspace roam via that service — supported (the daemon is robust
# to synced workspaces) at the usual sync-eviction latency cost.

_WORKSPACES_HOME_DEFAULT = "~/Workspaces"


def get_workspaces_home() -> str:
    """The configured home as stored (may contain `~`)."""
    raw = str(load().get("workspaces_home") or "").strip()
    return raw or _WORKSPACES_HOME_DEFAULT


def workspaces_home_path():
    """The expanded home path. NOT created here — callers mkdir on
    first real use so a mere Settings read never litters $HOME."""
    from pathlib import Path
    import os
    return Path(os.path.expanduser(get_workspaces_home()))


def set_workspaces_home(value: str) -> None:
    data = load()
    data["workspaces_home"] = str(value).strip() or _WORKSPACES_HOME_DEFAULT
    save(data)


# Live seats per desk (chief counted). Floor 4, default 8. Admin may
# only tighten the ceiling — see agents.desk_admission.
_DESK_LIVE_DEFAULT = 8
_DESK_LIVE_MIN = 4


def get_desk_max_live_workers() -> int:
    raw = load().get("desk_max_live_workers")
    try:
        n = int(raw) if raw is not None else _DESK_LIVE_DEFAULT
    except (TypeError, ValueError):
        n = _DESK_LIVE_DEFAULT
    return max(_DESK_LIVE_MIN, n)


def set_desk_max_live_workers(value: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError) as e:
        raise ValueError("desk_max_live_workers must be an integer") from e
    n = max(_DESK_LIVE_MIN, n)
    data = load()
    data["desk_max_live_workers"] = n
    save(data)
    return n


# `proxied_skill_embeds` — Phase 4a feature flag. When true, the Graph and
# Agents tabs use same-origin proxied panels under `/embed/ce/` and
# `/embed/okstratr/` instead of the built-in implementations. Default
# false so existing UX is unchanged. Env SWITCHBAY_PROXIED_SKILL_EMBEDS=1
# overrides settings.json to true (useful for local E2E).
def get_proxied_skill_embeds() -> bool:
    env = (os.environ.get("SWITCHBAY_PROXIED_SKILL_EMBEDS") or "").strip().lower()
    if env in ("1", "true", "yes", "on"):
        return True
    if env in ("0", "false", "no", "off"):
        return False
    return bool(load().get("proxied_skill_embeds", False))


def set_proxied_skill_embeds(value: bool) -> None:
    data = load()
    data["proxied_skill_embeds"] = bool(value)
    save(data)


# Wiki health checks (see wiki_health_watch):
#   * "wiki_health_checks" (default true) — watch the active workspace's
#     wiki, vault and app folders and check links, figure images and
#     extracted tables when something changes on disk.
#   * "wiki_health_model_check" (default true) — send the findings the
#     checker cannot settle to one short model call. It uses the curate
#     model on a subscription or local provider; it never uses a paid
#     API key unless "wiki_health_model_check_allow_api" is true.
#   * "wiki_health_auto_fix" (default false) - with no curate usage cap,
#     start a health fix in the background without asking. Off, every
#     fix waits for approval on a rail card.
def get_wiki_health_checks() -> bool:
    return bool(load().get("wiki_health_checks", True))


def set_wiki_health_checks(value: bool) -> None:
    data = load()
    data["wiki_health_checks"] = bool(value)
    save(data)


def get_wiki_health_model_check() -> bool:
    return bool(load().get("wiki_health_model_check", True))


def set_wiki_health_model_check(value: bool) -> None:
    data = load()
    data["wiki_health_model_check"] = bool(value)
    save(data)


def get_wiki_health_auto_fix() -> bool:
    return bool(load().get("wiki_health_auto_fix", False))


def set_wiki_health_auto_fix(value: bool) -> None:
    data = load()
    data["wiki_health_auto_fix"] = bool(value)
    save(data)


def get_wiki_health_model_check_allow_api() -> bool:
    return bool(load().get("wiki_health_model_check_allow_api", False))


# "curate_usage_cap" — the most curate runs Switch Bay starts in one
# local day, counting every curate: manual, scheduled and wiki health
# fixes. Unset (the default) means no cap. A health fix waits for
# approval on a rail card whenever a cap is set, and also with no cap
# unless "wiki_health_auto_fix" is on. When a cap is set, a manual curate asks once today's usage
# reaches 80% of the cap, and nothing starts past the cap unless the
# user raises it.
def get_curate_usage_cap() -> int | None:
    raw = load().get("curate_usage_cap")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return None
    return max(0, n)


_VOICE_ENGINES = ("auto", "local", "browser", "native")
_VOICE_STT_MODELS = (
    "large-v3-turbo-q5_0",
    "small-q5_1",
    "base-q5_1",
)


def get_voice_engine() -> str:
    raw = str(load().get("voice_engine") or "auto").strip().lower()
    return raw if raw in _VOICE_ENGINES else "auto"


def set_voice_engine(value: str) -> str:
    engine = str(value or "").strip().lower()
    if engine not in _VOICE_ENGINES:
        raise ValueError("voice_engine must be auto, local, browser, or native")
    data = load()
    data["voice_engine"] = engine
    save(data)
    return engine


def get_voice_stt_model() -> str:
    raw = str(load().get("voice_stt_model") or "large-v3-turbo-q5_0").strip()
    return raw if raw in _VOICE_STT_MODELS else "large-v3-turbo-q5_0"


def set_voice_stt_model(value: str) -> str:
    model = str(value or "").strip()
    if model not in _VOICE_STT_MODELS:
        raise ValueError("unknown voice STT model")
    data = load()
    data["voice_stt_model"] = model
    save(data)
    return model


def set_voice_silence_complete_ms(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("voice_silence_complete_ms must be a whole number")
    n = min(5000, max(400, value))
    data = load()
    data["voice_silence_complete_ms"] = n
    save(data)
    return n


def set_voice_silence_incomplete_ms(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("voice_silence_incomplete_ms must be a whole number")
    n = min(8000, max(800, value))
    data = load()
    data["voice_silence_incomplete_ms"] = n
    save(data)
    return n


def get_voice_silence_complete_ms() -> int:
    raw = load().get("voice_silence_complete_ms", 1100)
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return 1100
    return min(5000, max(400, n))


def get_voice_silence_incomplete_ms() -> int:
    raw = load().get("voice_silence_incomplete_ms", 2300)
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return 2300
    return min(8000, max(800, n))


def set_curate_usage_cap(value: int | None) -> int | None:
    data = load()
    if value is None:
        data.pop("curate_usage_cap", None)
        save(data)
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("curate_usage_cap must be a whole number or null")
    n = value
    if n < 0:
        raise ValueError("curate_usage_cap cannot be negative")
    data["curate_usage_cap"] = n
    save(data)
    return n


def get_sync_server_url() -> str:
    return str(load().get("sync_server_url") or "").strip()


def set_sync_server_url(url: str) -> None:
    data = load()
    data["sync_server_url"] = str(url or "").strip()
    save(data)


def get_sync_backend() -> str:
    value = str(load().get("sync_backend") or "e2ee").strip()
    return value or "e2ee"


def set_sync_backend(name: str) -> None:
    data = load()
    data["sync_backend"] = str(name or "e2ee").strip() or "e2ee"
    save(data)


def get_editor_external() -> dict[str, Any]:
    """Return the per-user external IDE setting, or an empty config."""
    from . import external_editor

    with _SETTINGS_LOCK:
        raw = load().get("editor")
    if not isinstance(raw, dict):
        return external_editor.empty_config()
    try:
        return external_editor.normalize_config(raw.get("external"))
    except external_editor.EditorError:
        return external_editor.empty_config()


def set_editor_external(value: Any) -> dict[str, Any]:
    """Persist ``editor.external`` under the settings lock.

    Invalid payloads raise ``external_editor.EditorError``. ``None``
    clears the setting.
    """
    from . import external_editor

    cfg = external_editor.normalize_config(value)
    with _SETTINGS_LOCK:
        data = load()
        editor = data.get("editor")
        editor_obj = dict(editor) if isinstance(editor, dict) else {}
        if cfg.get("preset") is None:
            editor_obj.pop("external", None)
            if editor_obj:
                data["editor"] = editor_obj
            else:
                data.pop("editor", None)
        else:
            editor_obj["external"] = {
                "preset": cfg["preset"],
                "command": cfg.get("command"),
                "url": cfg.get("url"),
            }
            data["editor"] = editor_obj
        save(data)
    return cfg

