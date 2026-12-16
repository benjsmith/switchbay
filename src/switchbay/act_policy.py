"""Per-workspace browser use and computer use. Both default off.

The switches record a choice and gate Act tools. Browser tools are
filled when the browser driver registers; they are offered only while
Browser use is on. Computer tools stay empty until a desktop driver
exists. Admin ``features.computer_use`` can force both off (open
profile: allowed; enterprise: denied).

An interactive chat turn reads this file once. Both modes off, or a
background turn, adds no prompt text and starts nothing.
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
    """
    stored = load(workspace)
    if not stored["browser"] and not stored["computer"]:
        return False, False
    if not admin_allows():
        return False, False
    return stored["browser"], stored["computer"]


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


def _mode_phrase(browser: bool, computer: bool) -> str:
    if browser and computer:
        return "browser use and computer use"
    if browser:
        return "browser use"
    return "computer use"


def warning_text(
    provider_id: str,
    model: str,
    *,
    browser: bool,
    computer: bool,
) -> str | None:
    if not browser and not computer:
        return None
    why = unfit(provider_id, model)
    if why is None:
        return None
    return (
        "The model selection is unlikely to handle the selected modes "
        f"({_mode_phrase(browser, computer)}). {why.detail}"
    )


def routing_warning(
    workspace: Path,
    provider_id: str,
    model: str,
) -> dict[str, Any] | None:
    """Picker warning, or None when both modes are off or the model fits.

    Same shape as the other routing warnings (kind, scope, provider,
    model, message).
    """
    browser, computer = effective_flags(workspace)
    if not browser and not computer:
        return None
    text = warning_text(
        provider_id, model, browser=browser, computer=computer,
    )
    if not text:
        return None
    why = unfit(provider_id, model)
    if browser and computer:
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


def _guidance(browser: bool, computer: bool) -> str:
    if browser and computer:
        lead = "Browser use and computer use are on for this workspace."
        which = "Use them only when that is the best way to meet the query and the goal."
    elif browser:
        lead = "Browser use is on for this workspace."
        which = "Use it only when it is the best way to meet the query and the goal."
    else:
        lead = "Computer use is on for this workspace."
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
) -> tuple[str, str | None, tuple[str, ...]]:
    """(prompt, warning or None, act tool names).

    A background turn returns ``base`` itself and does not read the
    policy file. An interactive turn with both modes off returns
    ``base`` itself after one local read: no prompt text, no warning,
    no tool names. The returned prompt is ``base`` when nothing is added.
    """
    if not interactive:
        return base, None, ()
    browser, computer = effective_flags(workspace)
    if not browser and not computer:
        return base, None, ()
    return (
        f"{base}\n\n{_guidance(browser, computer)}",
        warning_text(
            provider_id, model, browser=browser, computer=computer,
        ),
        tool_names_for(browser, computer),
    )


def public_view(
    workspace: Path,
    *,
    provider_id: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    admin = admin_allows()
    stored = load(workspace)
    browser = bool(admin and stored["browser"])
    computer = bool(admin and stored["computer"])
    warning = None
    if (browser or computer) and provider_id:
        warning = warning_text(
            provider_id, model or "", browser=browser, computer=computer,
        )
    return {
        "browser": browser,
        "computer": computer,
        "admin_allows": admin,
        "requested_browser": stored["browser"],
        "requested_computer": stored["computer"],
        "workspace": str(workspace),
        "model_warning": warning,
    }


def view_for_ui(workspace: Path) -> dict[str, Any]:
    """public_view plus the headline model warning when a mode is on.

    Both off does not resolve the provider (that walk can stat a model
    cache). The chat turn does not call this.
    """
    view = public_view(workspace)
    if not view["browser"] and not view["computer"]:
        return view
    from .httpapi.llm_http import _effective_model, _resolve_default_provider
    pid = _resolve_default_provider()
    return public_view(workspace, provider_id=pid, model=_effective_model(pid))
