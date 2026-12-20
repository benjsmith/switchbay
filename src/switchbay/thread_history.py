"""Parse `/thread-history` arguments.

The rail command lists archived threads or revives one of them.
"""

from __future__ import annotations


def parse_thread_history_args(args: str) -> dict[str, str]:
    """Return ``{action, target}``.

    Empty args and ``list`` open the History tab. ``revive <target>``
    restores one archived thread. Anything else is an error.
    """
    raw = (args or "").strip()
    if not raw or raw.lower() == "list":
        return {"action": "list", "target": ""}
    parts = raw.split(None, 1)
    verb = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""
    if verb == "list":
        return {"action": "list", "target": ""}
    if verb == "revive":
        return {"action": "revive", "target": rest}
    return {"action": "error", "target": raw}
