"""Browser use and computer use. Both default off.

A thread with its own record uses that. Otherwise the workspace file.

The switches record a choice and gate Act tools. Browser tools are
filled when the browser driver registers; they are offered only while
Browser use is on. Computer tools stay empty until a desktop driver
exists. Admin ``features.computer_use`` can force both off (open
profile: allowed; enterprise: denied).

An interactive chat turn reads that thread's switches once. Both modes
off, or a background turn, adds no prompt text and starts nothing.

Voice chat is not one of these switches. It is a live call. While the
call is up, the same warning names voice together with whichever of
these modes is on. The call does not add prompt text of its own.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from . import atomicio, orchestrator_fs

POLICY_FILE = "act-policy.json"

# Model ids the product treats as able to handle browser and computer
# use. A match is the id the picker stores, case-insensitive, after a
# vendor prefix (``xai/grok-4.7``). A suffix (``grok-4.7-build-fast``)
# still matches. Extend this tuple; do not scatter string compares.
APPROVED_COMPUTER_USE_MODELS: tuple[str, ...] = (
    "grok-4.7",
)

# The browser driver replaces this tuple at registration. Offered only
# while Browser use is on. Empty means the turn's tool list is unchanged.
_BROWSER_TOOLS: tuple[str, ...] = ()
_COMPUTER_TOOLS: tuple[str, ...] = ()


@dataclass(frozen=True)
class Unfit:
    """Why the selected model is unlikely to handle the modes.

    ``code`` is stable for tests. ``detail`` is the sentence appended
    to the warning the user sees.
    """

    code: str
    detail: str


def _path(workspace: Path) -> Path:
    return orchestrator_fs.root(workspace) / "state" / POLICY_FILE


def load(workspace: Path) -> dict[str, bool]:
    """Stored switches. A missing file is both off and creates nothing."""
    p = _path(workspace)
    if not p.is_file():
        return {"browser": False, "computer": False}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"browser": False, "computer": False}
    if not isinstance(raw, dict):
        return {"browser": False, "computer": False}
    return {
        "browser": bool(raw.get("browser")),
        "computer": bool(raw.get("computer")),
    }


def save(
    workspace: Path,
    *,
    browser: bool | None = None,
    computer: bool | None = None,
) -> dict[str, bool]:
    current = load(workspace)
    if browser is not None:
        current["browser"] = bool(browser)
    if computer is not None:
        current["computer"] = bool(computer)
    p = _path(workspace)
    p.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_json_atomic(p, current)
    return current


def admin_allows() -> bool:
    from . import admin_policy
    return admin_policy.feature_enabled("computer_use")


def effective_flags(workspace: Path) -> tuple[bool, bool]:
    """(browser, computer) after the admin flag. Both off skips admin.

    A missing policy file is one stat and returns ``(False, False)``.
    This reads the workspace file. A thread's own switches go through
    ``flags_for``.
    """
    return _flags_after_admin(load(workspace))


def flags_for(workspace: Path, thread_id: str | None) -> tuple[bool, bool]:
    """(browser, computer) for this thread, after the admin flag.

    A thread with no record uses the workspace file.
    """
    if thread_id:
        from . import thread_modes
        stored = thread_modes.get(workspace, thread_id)
        if stored is not None:
            return _flags_after_admin({
                "browser": bool(stored["browser"]),
                "computer": bool(stored["computer"]),
            })
    return effective_flags(workspace)


def _flags_after_admin(stored: dict[str, bool]) -> tuple[bool, bool]:
    if not stored["browser"] and not stored["computer"]:
        return False, False
    if not admin_allows():
        return False, False
    return bool(stored["browser"]), bool(stored["computer"])


def _model_key(model: str) -> str:
    key = (model or "").strip().lower()
    if "/" in key:
        key = key.rsplit("/", 1)[-1]
    return key


def is_approved_computer_use_model(model: str) -> bool:
    key = _model_key(model)
    if not key:
        return False
    for approved in APPROVED_COMPUTER_USE_MODELS:
        if key == approved or key.startswith(approved + "-"):
            return True
    return False


def _is_local(provider_id: str) -> bool:
    from . import llmgateway, localllm
    if localllm.is_local_provider(provider_id):
        return True
    mod = llmgateway.PROVIDERS.get(provider_id)
    if mod is None:
        return False
    return str(mod.PROVIDER.get("category") or "") == "local"


# Adapters whose chat path does not put Switch Bay's tool list on the
# request. This is read from the adapter, not from
# ``PROVIDER["capabilities"]["tools"]``: that flag is stale for Claude's
# API, which sends ``req.tools`` and parses ``tool_use``. Gemini's
# ``chat_stream`` never sends tools. Ollama's does not either; a local
# model is already limited by the rule above this one.
_ADAPTERS_WITHOUT_TOOLS = frozenset({"gemini", "ollama"})


def _has_tool_channel(provider_id: str) -> bool:
    """True when this app can hand the model a tool.

    A CLI seat (``shell``) calls MCP tools. Any other known adapter
    forwards the tool list, except ``_ADAPTERS_WITHOUT_TOOLS``.
    """
    from . import llmgateway
    caps = llmgateway.capabilities(provider_id)
    if caps.get("shell"):
        return True
    if provider_id in _ADAPTERS_WITHOUT_TOOLS:
        return False
    return provider_id in llmgateway.PROVIDERS


def _rule_approved(provider_id: str, model: str) -> Unfit | Literal["ok"] | None:
    del provider_id
    if is_approved_computer_use_model(model):
        return "ok"
    return None


def _rule_local(provider_id: str, model: str) -> Unfit | Literal["ok"] | None:
    del model
    if _is_local(provider_id):
        return Unfit(
            "local-observe-move",
            "Local models are limited to observe and move.",
        )
    return None


def _rule_no_tools(provider_id: str, model: str) -> Unfit | Literal["ok"] | None:
    del model
    if not _has_tool_channel(provider_id):
        return Unfit(
            "no-tool-calling",
            "This provider cannot call tools.",
        )
    return None


# First decisive rule wins. ``"ok"`` means capable (no warning).
# Append a function to extend the rule. An approved model id is first
# so grok-4.7 never warns, including a local weight with that id.
RULES = (_rule_approved, _rule_local, _rule_no_tools)


def unfit(provider_id: str, model: str) -> Unfit | None:
    """None when the app has no reason to call this selection unlikely."""
    for rule in RULES:
        result = rule(provider_id, model)
        if result == "ok":
            return None
        if isinstance(result, Unfit):
            return result
    return None


def _mode_phrase(browser: bool, computer: bool, *, voice: bool = False) -> str:
    parts: list[str] = []
    if voice:
        parts.append("voice")
    if browser:
        parts.append("browser use")
    if computer:
        parts.append("computer use")
    if len(parts) <= 1:
        return parts[0] if parts else ""
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"
    return f"{parts[0]}, {parts[1]}, and {parts[2]}"


def warning_text(
    provider_id: str,
    model: str,
    *,
    browser: bool,
    computer: bool,
    voice: bool = False,
) -> str | None:
    if not browser and not computer and not voice:
        return None
    why = unfit(provider_id, model)
    if why is None:
        return None
    return (
        "The model selection is unlikely to handle the selected modes "
        f"({_mode_phrase(browser, computer, voice=voice)}). {why.detail}"
    )


def routing_warning(
    workspace: Path,
    provider_id: str,
    model: str,
    *,
    thread_id: str | None = None,
) -> dict[str, Any] | None:
    """Picker warning, or None when both modes are off or the model fits.

    Same shape as the other routing warnings (kind, scope, provider,
    model, message). ``thread_id`` uses that thread's switches.
    """
    browser, computer = flags_for(workspace, thread_id)
    from . import voice_talk
    voice = voice_talk.is_active(workspace, thread_id)
    if not browser and not computer and not voice:
        return None
    text = warning_text(
        provider_id, model, browser=browser, computer=computer, voice=voice,
    )
    if not text:
        return None
    why = unfit(provider_id, model)
    if voice and browser and computer:
        scope = "voice-browser-and-computer-use"
    elif voice and browser:
        scope = "voice-and-browser-use"
    elif voice and computer:
        scope = "voice-and-computer-use"
    elif voice:
        scope = "voice"
    elif browser and computer:
        scope = "browser-and-computer-use"
    elif browser:
        scope = "browser-use"
    else:
        scope = "computer-use"
    return {
        "kind": "act-model",
        "scope": scope,
        "provider": provider_id,
        "model": model,
        "reason": why.code if why else "",
        "message": text,
    }


def _guidance(browser: bool, computer: bool, *, thread: bool) -> str:
    where = "this thread" if thread else "this workspace"
    if browser and computer:
        lead = f"Browser use and computer use are on for {where}."
        which = "Use them only when that is the best way to meet the query and the goal."
    elif browser:
        lead = f"Browser use is on for {where}."
        which = "Use it only when it is the best way to meet the query and the goal."
    else:
        lead = f"Computer use is on for {where}."
        which = "Use it only when it is the best way to meet the query and the goal."
    return (
        f"{lead} {which} "
        "Prefer structured access (an API or a CLI) over the GUI, and pixels last."
    )


def tool_names_for(browser: bool, computer: bool) -> tuple[str, ...]:
    """Act tool names for the modes that are on. Empty until a driver exists."""
    if not browser and not computer:
        return ()
    names: list[str] = []
    if browser:
        names.extend(_BROWSER_TOOLS)
    if computer:
        names.extend(_COMPUTER_TOOLS)
    return tuple(names)


def prepare_turn(
    base: str,
    workspace: Path,
    provider_id: str,
    model: str,
    *,
    interactive: bool,
    thread_id: str | None = None,
) -> tuple[str, str | None, tuple[str, ...]]:
    """(prompt, warning or None, act tool names).

    A background turn returns ``base`` itself and does not read the
    policy file. An interactive turn with both modes off and no voice
    call returns ``base`` itself after one local read: no prompt text,
    no warning, no tool names. A voice call with both modes off still
    returns ``base`` and may attach a warning. The returned prompt is
    ``base`` when nothing is added. ``thread_id`` uses that thread's
    switches.
    """
    if not interactive:
        return base, None, ()
    browser, computer = flags_for(workspace, thread_id)
    from . import voice_talk
    voice = voice_talk.is_active(workspace, thread_id)
    # Voice is a call, not a tool instruction. The prompt object stays
    # `base` when browser use and computer use are both off.
    if not browser and not computer:
        if not voice:
            return base, None, ()
        return base, warning_text(
            provider_id, model, browser=False, computer=False, voice=True,
        ), ()
    return (
        f"{base}\n\n{_guidance(browser, computer, thread=bool(thread_id))}",
        warning_text(
            provider_id, model, browser=browser, computer=computer, voice=voice,
        ),
        tool_names_for(browser, computer),
    )


def public_view(
    workspace: Path,
    *,
    provider_id: str | None = None,
    model: str | None = None,
    thread_id: str | None = None,
) -> dict[str, Any]:
    admin = admin_allows()
    if thread_id:
        from . import thread_modes
        owned = thread_modes.get(workspace, thread_id)
        stored = (
            {"browser": bool(owned["browser"]), "computer": bool(owned["computer"])}
            if owned is not None else load(workspace)
        )
    else:
        stored = load(workspace)
    browser = bool(admin and stored["browser"])
    computer = bool(admin and stored["computer"])
    from . import voice_talk
    voice = voice_talk.is_active(workspace, thread_id)
    warning = None
    if (browser or computer or voice) and provider_id:
        warning = warning_text(
            provider_id, model or "",
            browser=browser, computer=computer, voice=voice,
        )
    return {
        "browser": browser,
        "computer": computer,
        "admin_allows": admin,
        "requested_browser": stored["browser"],
        "requested_computer": stored["computer"],
        "workspace": str(workspace),
        "thread_id": thread_id,
        "model_warning": warning,
        "new_threads_start_off": _new_threads_start_off(workspace),
    }


def _new_threads_start_off(workspace: Path) -> bool:
    from . import thread_modes
    return thread_modes.start_off(workspace)


def view_for_ui(
    workspace: Path, *, thread_id: str | None = None,
) -> dict[str, Any]:
    """public_view plus the headline model warning when a mode is on.

    Browser use, computer use, and a live voice call all count. All
    three off does not resolve the provider (that walk can stat a
    model cache). The chat turn does not call this.
    """
    from . import voice_talk
    voice = voice_talk.is_active(workspace, thread_id)
    view = public_view(workspace, thread_id=thread_id)
    if not view["browser"] and not view["computer"] and not voice:
        return view
    from .httpapi.llm_http import _effective_model, _resolve_default_provider
    pid = _resolve_default_provider()
    return public_view(
        workspace, provider_id=pid, model=_effective_model(pid), thread_id=thread_id,
    )
