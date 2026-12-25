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
from collections.abc import Callable
from typing import Any

from . import workspaces
from . import atomicio

_SETTINGS_LOCK = threading.RLock()


class SettingsFileUnreadable(Exception):
    """Raised when settings.json exists but cannot be parsed as an object."""

    def __init__(self, path):
        self.path = path
        super().__init__(f"settings.json unreadable: {self.path}")


def _path():
    return workspaces.config_dir() / "settings.json"


def load() -> dict[str, Any]:
    """Best-effort read for getters. Writes must use ``update()``."""
    p = _path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def load_strict() -> dict[str, Any]:
    """Load settings.json for a write.

    A missing file is ``{}``. Unreadable or non-object JSON raises
    ``SettingsFileUnreadable`` and must not be overwritten.
    """
    p = _path()
    if not p.is_file():
        return {}
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise SettingsFileUnreadable(p) from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SettingsFileUnreadable(p) from exc
    if not isinstance(data, dict):
        raise SettingsFileUnreadable(p)
    return data


def save(data: dict[str, Any]) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_json_atomic(p, data)


def update(mutator: Callable[[dict[str, Any]], Any]) -> Any:
    """Locked read-modify-write of settings.json.

    Refuses to overwrite a corrupt file. The mutator receives the
    current dict and may edit it in place. Its return value is passed
    back to the caller.
    """
    with _SETTINGS_LOCK:
        data = load_strict()
        result = mutator(data)
        save(data)
        return result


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
    def mutate(data: dict[str, Any]) -> None:
        data["rail_history_local"] = bool(value)
    update(mutate)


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
    def mutate(data: dict[str, Any]) -> None:
        data["embedding_backend"] = v
    update(mutate)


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
    def mutate(data: dict[str, Any]) -> None:
        data["workspaces_home"] = str(value).strip() or _WORKSPACES_HOME_DEFAULT
    update(mutate)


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
    def mutate(data: dict[str, Any]) -> None:
        data["desk_max_live_workers"] = n
    update(mutate)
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
    def mutate(data: dict[str, Any]) -> None:
        data["proxied_skill_embeds"] = bool(value)
    update(mutate)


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
    def mutate(data: dict[str, Any]) -> None:
        data["wiki_health_checks"] = bool(value)
    update(mutate)


def get_wiki_health_model_check() -> bool:
    return bool(load().get("wiki_health_model_check", True))


def set_wiki_health_model_check(value: bool) -> None:
    def mutate(data: dict[str, Any]) -> None:
        data["wiki_health_model_check"] = bool(value)
    update(mutate)


def get_wiki_health_auto_fix() -> bool:
    return bool(load().get("wiki_health_auto_fix", False))


def set_wiki_health_auto_fix(value: bool) -> None:
    def mutate(data: dict[str, Any]) -> None:
        data["wiki_health_auto_fix"] = bool(value)
    update(mutate)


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
    def mutate(data: dict[str, Any]) -> None:
        data["voice_engine"] = engine
    update(mutate)
    return engine


def get_voice_stt_model() -> str:
    raw = str(load().get("voice_stt_model") or "large-v3-turbo-q5_0").strip()
    return raw if raw in _VOICE_STT_MODELS else "large-v3-turbo-q5_0"


def set_voice_stt_model(value: str) -> str:
    model = str(value or "").strip()
    if model not in _VOICE_STT_MODELS:
        raise ValueError("unknown voice STT model")
    def mutate(data: dict[str, Any]) -> None:
        data["voice_stt_model"] = model
    update(mutate)
    return model


def set_voice_silence_complete_ms(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("voice_silence_complete_ms must be a whole number")
    n = min(5000, max(400, value))
    def mutate(data: dict[str, Any]) -> None:
        data["voice_silence_complete_ms"] = n
    update(mutate)
    return n


def set_voice_silence_incomplete_ms(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("voice_silence_incomplete_ms must be a whole number")
    n = min(8000, max(800, value))
    def mutate(data: dict[str, Any]) -> None:
        data["voice_silence_incomplete_ms"] = n
    update(mutate)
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
    if value is None:
        def clear(data: dict[str, Any]) -> None:
            data.pop("curate_usage_cap", None)
        update(clear)
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("curate_usage_cap must be a whole number or null")
    n = value
    if n < 0:
        raise ValueError("curate_usage_cap cannot be negative")
    def mutate(data: dict[str, Any]) -> None:
        data["curate_usage_cap"] = n
    update(mutate)
    return n


def get_sync_server_url() -> str:
    return str(load().get("sync_server_url") or "").strip()


def get_sync_server_url_origin() -> str:
    """Where the saved sharing URL came from: ``settings`` or ``invite``."""
    value = str(load().get("sync_server_url_origin") or "").strip()
    if value in {"settings", "invite"}:
        return value
    url = get_sync_server_url()
    if not url:
        return ""
    # An earlier build saved an invite URL without recording the source.
    # A loopback address does not say who hosts the server, so a missing
    # origin stays unpublished. A tailnet URL still names the host.
    from urllib.parse import urlsplit
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if host in {"127.0.0.1", "localhost", "::1"}:
        return "unknown"
    return "settings"


def set_sync_server_url(url: str, *, origin: str = "settings") -> None:
    source = origin if origin in {"settings", "invite"} else "settings"

    def mutate(data: dict[str, Any]) -> None:
        cleaned = str(url or "").strip()
        data["sync_server_url"] = cleaned
        if cleaned:
            data["sync_server_url_origin"] = source
        else:
            data.pop("sync_server_url_origin", None)
    update(mutate)


def get_sync_backend() -> str:
    value = str(load().get("sync_backend") or "e2ee").strip()
    return value or "e2ee"


def set_sync_backend(name: str) -> None:
    def mutate(data: dict[str, Any]) -> None:
        data["sync_backend"] = str(name or "e2ee").strip() or "e2ee"
    update(mutate)


def read_editor_external() -> tuple[dict[str, Any], str | None]:
    """Return ``(config, error)``. Invalid saved values keep the error."""
    from . import external_editor

    try:
        raw = load_strict().get("editor")
    except SettingsFileUnreadable as exc:
        return external_editor.empty_config(), str(exc)
    if raw is None:
        return external_editor.empty_config(), None
    if not isinstance(raw, dict):
        return external_editor.empty_config(), "saved editor setting is invalid"
    try:
        return external_editor.normalize_config(raw.get("external")), None
    except external_editor.EditorError as exc:
        return external_editor.empty_config(), (
            f"saved editor.external is invalid: {exc.message}"
        )


def get_editor_external() -> dict[str, Any]:
    """Return the per-user external IDE setting.

    Raises ``external_editor.EditorError`` when the saved value is invalid.
    """
    from . import external_editor

    cfg, error = read_editor_external()
    if error:
        raise external_editor.EditorError(error, 409)
    return cfg


def set_editor_external(value: Any) -> dict[str, Any]:
    """Persist ``editor.external`` under the settings lock.

    Invalid payloads raise ``external_editor.EditorError``. ``None``
    clears the setting. A corrupt settings.json is left untouched.
    """
    from . import external_editor

    cfg = external_editor.normalize_config(value)

    def mutate(data: dict[str, Any]) -> dict[str, Any]:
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
        return cfg

    return update(mutate)

