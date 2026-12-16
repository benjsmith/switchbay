"""Risk tier for one Act step.

Three inputs, and the highest tier wins: rules on the element and the
step, the model's stated intent, and a site policy that can only raise
the tier. An unclear click is a reversible change on a host the task
may use, and a commit on any other host.

Tiers: 0 observe, 1 move, 2 reversible change, 3 commit, 4 never.
"""

from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

TIER_OBSERVE = 0
TIER_MOVE = 1
TIER_CHANGE = 2
TIER_COMMIT = 3
TIER_NEVER = 4

# Accessible-name and intent words that make a step a commit.
# Matched as whole words. Equivalents stay in this one tuple.
COMMIT_WORDS = frozenset({
    "send", "post", "publish", "submit", "pay", "buy", "purchase",
    "order", "delete", "remove", "confirm", "share", "invite",
    "accept", "agree", "checkout", "subscribe", "transfer",
    "withdraw", "donate",
    "envoyer", "senden", "supprimer", "löschen", "loeschen",
    "acheter", "kaufen", "pagar", "bezahlen", "publier", "publizieren",
    "accepter", "akzeptieren", "partager", "teilen",
})

# Paths that are commits even when the control has a bland name.
COMMIT_PATH_MARKS = (
    "/checkout", "/payment", "/payments", "/billing", "/pay",
    "/account/settings", "/account-settings", "/settings/account",
)

PAYMENT_FRAME_MARKS = (
    "js.stripe.com", "checkout.stripe.com", "paypal.com",
    "braintree", "checkout.com",
)

_WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?", re.IGNORECASE)

# The page or frame the step would open. Words in typed text, a search
# query, or the model's intent do not match: "leather keychain" and
# `?q=sudo` are ordinary.
_SECRET_URL = re.compile(
    r"^(?:chrome|edge|brave|arc|vivaldi)://"
    r"(?:settings|password-manager|passwords?)\b"
    r"|^(?:about:preferences|about:logins)\b",
    re.IGNORECASE,
)
_CAPTCHA_FRAME = re.compile(
    r"recaptcha|hcaptcha|challenges\.cloudflare\.com",
    re.IGNORECASE,
)

OBSERVE_VERBS = frozenset({"scroll", "hover", "wait_for", "wait"})
MOVE_VERBS = frozenset({"navigate", "focus", "type", "select", "press"})


@dataclass(frozen=True)
class Tier:
    level: int
    unclear: bool
    host: str
    new_host: bool
    reasons: tuple[str, ...]


def host_of(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parsed = urlparse(raw)
    except ValueError:
        return ""
    return (parsed.hostname or "").lower()


def _path_of(url: str) -> str:
    raw = (url or "").strip()
    if "://" not in raw and raw:
        raw = "https://" + raw
    try:
        return urlparse(raw).path or "/"
    except ValueError:
        return "/"


def _words(text: str) -> set[str]:
    return {m.group(0).lower() for m in _WORD.finditer(text or "")}


def _commit_text(text: str) -> bool:
    return bool(_words(text) & COMMIT_WORDS)


def _secret_url(url: str) -> bool:
    return bool(url and _SECRET_URL.search(url.strip()))


OWN_UI = "Blocked: opening Switch Bay itself is not allowed from an agent."


def _part_value(text: str) -> int | None:
    """One inet_aton piece: decimal, 0x hex, or a leading-zero octal."""
    raw = text.strip().lower()
    if not raw:
        return None
    try:
        if raw.startswith("0x"):
            return int(raw, 16)
        if len(raw) > 1 and raw.startswith("0") and all(c in "01234567" for c in raw):
            return int(raw, 8)
        if raw.isdigit():
            return int(raw, 10)
    except ValueError:
        return None
    return None


def _inet_aton(host: str) -> int | None:
    """The integer a browser makes from 127.1, 2130706433, or 0x7f000001."""
    bits = host[:-1] if host.endswith(".") else host
    parts = bits.split(".")
    if not 1 <= len(parts) <= 4:
        return None
    nums: list[int] = []
    for part in parts:
        value = _part_value(part)
        if value is None or value < 0:
            return None
        nums.append(value)
    caps = {1: (0xFFFFFFFF,), 2: (0xFF, 0xFFFFFF), 3: (0xFF, 0xFF, 0xFFFF), 4: (0xFF,) * 4}
    if any(num > caps[len(nums)][i] for i, num in enumerate(nums)):
        return None
    if len(nums) == 1:
        return nums[0]
    if len(nums) == 2:
        return (nums[0] << 24) | nums[1]
    if len(nums) == 3:
        return (nums[0] << 24) | (nums[1] << 16) | nums[2]
    return (nums[0] << 24) | (nums[1] << 16) | (nums[2] << 8) | nums[3]


def _loopback_host(host: str) -> bool:
    """127.0.0.0/8, ::1, and the mapped or oddly spelled forms of those."""
    name = (host or "").strip().lower().strip("[]")
    if not name:
        return False
    if name == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(name)
    except ValueError:
        addr = None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if isinstance(addr, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
        return bool(addr.is_loopback)
    number = _inet_aton(name)
    if number is None:
        return False
    return ipaddress.IPv4Address(number).is_loopback


def _own_daemon(url: str) -> bool:
    """The daemon's own origin. An agent there could approve its own cards.

    Every loopback spelling counts, not only localhost and 127.0.0.1.
    A browser treats 127.1, 2130706433 and 0x7f000001 as the same host.
    """
    port = (os.environ.get("CSWY_DAEMON_PORT") or "").strip()
    if not port or not url:
        return False
    try:
        parsed = urlparse(url.strip())
        shown = str(parsed.port or "")
    except ValueError:
        return False
    if shown != port:
        return False
    return _loopback_host(parsed.hostname or "")


def bad_port(url: str) -> bool:
    """True when the URL's port is one Python, and the browser, reject."""
    raw = (url or "").strip()
    if "://" not in raw:
        return False
    try:
        urlparse(raw).port
    except ValueError:
        return True
    return False


def bad_navigation(url: str) -> str | None:
    """A navigation that must be refused before any approval card.

    Password settings and this daemon's own origin are tier 4 and are
    not rejected here. ``javascript:`` and ``file:`` are.
    """
    raw = (url or "").strip()
    if bad_port(raw):
        return "navigation must be an http or https URL"
    if _secret_url(raw) or _own_daemon(raw):
        return None
    if re.match(r"https?://", raw, re.IGNORECASE):
        return None
    return "navigation must be an http or https URL"


def step_never_reason(step: dict[str, Any] | None) -> str | None:
    """Hard-deny reason for an Act step, or None.

    The decision is the action: where it goes and what it operates on.
    Text the user asked to type, and words in a query, are not an action.
    """
    data = step or {}
    target = data.get("target") if isinstance(data.get("target"), dict) else {}
    verb = str(data.get("verb") or "").strip().lower()
    for raw in (data.get("url"), target.get("href"), target.get("frame")):
        text = str(raw or "")
        if bad_port(text):
            return "navigation must be an http or https URL"
        if _own_daemon(text):
            return OWN_UI
        if _secret_url(text):
            return (
                "Blocked: opening password or browser settings "
                "is not allowed from an agent."
            )
    frame = str(target.get("frame") or "")
    if target.get("captcha") or _CAPTCHA_FRAME.search(frame):
        return "Blocked: solving a captcha is not allowed from an agent."
    if target.get("password") and verb in {"read", "copy"}:
        return "Blocked: an agent cannot read a password field."
    return None


def _commit_path(url: str) -> bool:
    path = _path_of(url).lower()
    return any(mark in path for mark in COMMIT_PATH_MARKS)


def _payment_frame(target: dict[str, Any]) -> bool:
    frame = str(target.get("frame") or "").lower()
    return any(mark in frame for mark in PAYMENT_FRAME_MARKS)


def _rule_tier(step: dict[str, Any], target: dict[str, Any], page_url: str) -> tuple[int, bool, list[str]]:
    """(tier, unclear, reasons) from the element and the verb.

    ``unclear`` is a click or key whose effect the rules cannot name.
    """
    verb = str(step.get("verb") or "").strip().lower()
    reasons: list[str] = []
    name = str(target.get("name") or "")
    # A click's destination is the link, not the page it is already on.
    # An empty href is not a known move.
    url = str(step.get("url") or "")
    if verb == "navigate" and not url:
        url = str(page_url or "")
    if verb == "click":
        url = str(target.get("href") or "")
    if verb in OBSERVE_VERBS:
        return TIER_OBSERVE, False, [f"verb:{verb}"]
    if target.get("unresolved") and verb == "click":
        return TIER_COMMIT, False, ["rule:unresolved-pixel"]
    if step.get("files") or verb == "upload":
        return TIER_COMMIT, False, ["rule:upload"]
    if _payment_frame(target):
        return TIER_COMMIT, False, ["rule:payment-frame"]
    if target.get("password") and verb in {"type", "fill"}:
        return TIER_COMMIT, False, ["rule:password-field"]
    if target.get("submit") or (verb == "press" and str(step.get("key") or "").lower() in {"enter", "return"} and target.get("form_focused", True)):
        return TIER_COMMIT, False, ["rule:submit"]
    if _commit_text(name):
        return TIER_COMMIT, False, ["rule:name"]
    if _commit_path(url) and verb in {"navigate", "click"}:
        return TIER_COMMIT, False, ["rule:path"]
    if verb == "navigate":
        return TIER_MOVE, False, ["verb:navigate"]
    if verb == "press" and str(step.get("key") or "").lower() in {"enter", "return"} and target.get("form_focused") is False:
        return TIER_MOVE, False, ["verb:press"]
    if verb in {"type", "select", "focus"}:
        return TIER_MOVE, False, [f"verb:{verb}"]
    if verb == "press":
        return TIER_MOVE, False, ["verb:press"]
    if target.get("popup"):
        return TIER_MOVE, False, ["rule:menu"]
    role = str(target.get("role") or "").lower()
    if verb == "click" and role == "link":
        if not str(target.get("href") or ""):
            return TIER_CHANGE, True, ["rule:link-unknown"]
        return TIER_MOVE, False, ["rule:link"]
    if verb == "click":
        return TIER_CHANGE, True, ["rule:unclear-click"]
    reasons.append(f"verb:{verb or 'unknown'}")
    return TIER_CHANGE, True, reasons


def _intent_tier(intent: str) -> int:
    """Intent can raise a step to a commit. It cannot mark one never."""
    if _commit_text(intent):
        return TIER_COMMIT
    return TIER_OBSERVE


def _policy_floor(host: str, policy: dict[str, Any] | None) -> int:
    """A user site policy may raise the tier. It cannot lower one."""
    if not policy or not host:
        return TIER_OBSERVE
    raise_map = policy.get("raise") if isinstance(policy, dict) else None
    if not isinstance(raise_map, dict):
        return TIER_OBSERVE
    raw = raise_map.get(host)
    try:
        level = int(raw)
    except (TypeError, ValueError):
        return TIER_OBSERVE
    if level < TIER_OBSERVE:
        return TIER_OBSERVE
    if level > TIER_NEVER:
        return TIER_NEVER
    return level


def classify(
    step: dict[str, Any],
    *,
    target: dict[str, Any] | None = None,
    page_url: str = "",
    allowed_hosts: set[str] | None = None,
    policy: dict[str, Any] | None = None,
) -> Tier:
    """The tier to enforce before this step runs."""
    node = dict(target or {})
    verb = str(step.get("verb") or "").strip().lower()
    dest = str(step.get("url") or node.get("href") or "")
    dest_host = host_of(dest) if verb in {"navigate", "click"} and dest else ""
    page_host = host_of(page_url)
    host = dest_host or page_host
    allowed = {h.lower() for h in (allowed_hosts or set()) if h}
    new_host = bool(dest_host and dest_host not in allowed and dest_host != page_host)

    if step_never_reason({**step, "target": node}):
        return Tier(TIER_NEVER, False, host, new_host, ("rule:never",))

    level, unclear, reasons = _rule_tier(step, node, page_url)
    intent_level = _intent_tier(str(step.get("intent") or ""))
    if intent_level > level:
        level = intent_level
        reasons.append("intent")
    floor = _policy_floor(host, policy)
    if floor > level:
        level = floor
        reasons.append("policy")

    # Unclear, or a reversible change, becomes a commit off the task's hosts.
    # No host at all is off the list: the step does not get the benefit
    # of a domain the user has allowed.
    if level == TIER_CHANGE and host not in allowed:
        level = TIER_COMMIT
        reasons.append("off-domain")
    if level < TIER_COMMIT and new_host and verb == "navigate":
        # The new host itself is gated by the once-card. The tier stays
        # move unless a commit rule already raised it.
        reasons.append("new-host")
    if level > TIER_NEVER:
        level = TIER_NEVER
    return Tier(level, unclear, host, new_host, tuple(reasons))
