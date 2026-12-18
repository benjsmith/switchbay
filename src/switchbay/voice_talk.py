"""Spoken conversation, separate from the dictation microphone.

Dictation types into the composer. Voice chat listens and speaks.
The selected model still runs any turn that needs the workspace, so
browser use and computer use stay on that turn.

Native speech is Grok Voice on the xAI provider. It opens only when
that provider is the one selected and a key is saved in Settings.
Grok Build stays on the ``grok`` command. ``XAI_API_KEY`` is never
read here, and a key is never put in a plan, a log line, or a
message to the browser.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

# Chat models that pair with Grok Voice. The voice model listens and
# speaks. The selected model does the work. A suffix
# (``grok-4.7-build-fast``) still matches. ``grok-voice*`` is the
# voice model itself.
FRONTIER_VOICE_MODELS: tuple[str, ...] = ("grok-4.7",)

REALTIME_MODEL = "grok-voice-latest"

_lock = threading.Lock()
_active: set[tuple[str, str]] = set()


def _key(workspace: Path, thread_id: str | None) -> tuple[str, str]:
    try:
        folder = str(Path(workspace).resolve())
    except OSError:
        folder = str(workspace)
    return folder, (thread_id or "").strip()


def set_active(workspace: Path, thread_id: str | None, active: bool) -> None:
    key = _key(workspace, thread_id)
    with _lock:
        if active:
            _active.add(key)
        else:
            _active.discard(key)


def is_active(workspace: Path, thread_id: str | None) -> bool:
    key = _key(workspace, thread_id)
    with _lock:
        return key in _active


def clear() -> None:
    """Drop every live call. Tests use this between cases."""
    with _lock:
        _active.clear()


def accepted_thread(workspace: Path, raw: object) -> str | None:
    """A chat thread id this workspace actually has.

    A missing id and a shell thread are not accepted, so a spoken
    line cannot be aimed at a thread that is not this call's.
    """
    if not isinstance(raw, str):
        return None
    tid = raw.strip()
    if not tid:
        return None
    from . import conversations
    kind = conversations.thread_kind(workspace, tid)
    if not kind or kind == "interactive-pty":
        return None
    return tid


def settings_key() -> str | None:
    """The xAI key saved in Settings, or None.

    Does not read ``XAI_API_KEY``. A missing keychain is None.
    """
    try:
        from . import secrets
        value = secrets.get("xai")
    except Exception:  # noqa: BLE001 — keychain failures are "no key"
        return None
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def is_native_voice_model(model: str) -> bool:
    from . import act_policy
    key = act_policy._model_key(model)
    if not key:
        return False
    if key == "grok-voice" or key.startswith("grok-voice-"):
        return True
    for approved in FRONTIER_VOICE_MODELS:
        if key == approved or key.startswith(approved + "-"):
            return True
    return False


@dataclass(frozen=True)
class Plan:
    path: Literal["native", "browser"]
    bill: Literal["none", "settings-key"]
    status: str
    provider: str
    model: str
    realtime_model: str | None
    warning: str | None

    def public(self) -> dict[str, object]:
        return {
            "path": self.path,
            "bill": self.bill,
            "status": self.status,
            "provider": self.provider,
            "model": self.model,
            "realtime_model": self.realtime_model,
            "warning": self.warning,
        }


def plan(
    provider_id: str,
    model: str,
    *,
    key_in_settings: bool,
    warning: str | None,
) -> Plan:
    """How this selection speaks. Pure: no keyring, no environment."""
    provider_id = (provider_id or "").strip()
    model = model or ""
    native = (
        provider_id == "xai"
        and is_native_voice_model(model)
        and key_in_settings
    )
    if native:
        shown = model or REALTIME_MODEL
        return Plan(
            path="native",
            bill="settings-key",
            status=(
                f"Native voice. Grok Voice listens and speaks, and {shown} "
                "does the work. This uses the xAI key saved in Settings and "
                "bills that key. An API key in the environment is not read."
            ),
            provider=provider_id,
            model=model,
            realtime_model=REALTIME_MODEL,
            warning=warning,
        )
    if provider_id == "grok-build" and is_native_voice_model(model):
        status = (
            "Speaking through the browser. The grok command has no voice "
            "channel, so this stays on the subscription and does not call "
            "the Voice API."
        )
    elif provider_id == "xai" and is_native_voice_model(model):
        status = (
            "Speaking through the browser. Native voice needs an xAI key "
            "saved in Settings. An API key in the environment is not used."
        )
    else:
        status = (
            "Speaking through the browser. This model has no native voice "
            "channel."
        )
    return Plan(
        path="browser",
        bill="none",
        status=status,
        provider=provider_id,
        model=model,
        realtime_model=None,
        warning=warning,
    )


def assemble(workspace: Path, thread_id: str | None) -> Plan:
    """Plan for the headline model, including the mode warning."""
    from . import act_policy
    from .httpapi.llm_http import _effective_model, _resolve_default_provider
    provider_id = _resolve_default_provider()
    model = _effective_model(provider_id)
    browser, computer = act_policy.flags_for(workspace, thread_id)
    voice = is_active(workspace, thread_id)
    warning = act_policy.warning_text(
        provider_id, model,
        browser=browser, computer=computer, voice=voice,
    )
    # Look up the saved key only when native voice is even possible.
    # Grok Build never consults it.
    key = False
    if provider_id == "xai" and is_native_voice_model(model):
        key = settings_key() is not None
    return plan(
        provider_id, model, key_in_settings=key, warning=warning,
    )
