"""Path-prefixed routes for one remote Live Preview origin.

``<label>.localhost`` is a different origin per workspace. A tailnet
MagicDNS name has no wildcard for those labels, so the remote preview
origin carries the workspace in the path:

- ``/<workspace>/`` — that workspace's default preview server
- ``/<workspace>/_sb/<id>/`` — companion server ``<id>``

The label is the same DNS label as ``<label>.localhost``.
"""

from __future__ import annotations

from .preview_labels import DNS_LABEL_RE


def split_remote_preview_path(path: str) -> tuple[str, str] | None:
    """Return ``(label, inner_path)`` or ``None`` when *path* is not prefixed.

    ``inner_path`` is empty when *path* is ``/<label>`` with no trailing
    slash (the caller redirects HTTP to ``/<label>/``). A trailing slash
    on the label alone yields inner path ``/``.
    """
    raw = path or "/"
    if not raw.startswith("/"):
        raw = "/" + raw
    if raw.startswith("//") or "\\" in raw or ".." in raw.split("/"):
        return None
    body = raw[1:]
    if not body:
        return None
    if "/" in body:
        label, rest = body.split("/", 1)
        inner = "/" + rest if rest else "/"
    else:
        label, inner = body, ""
    label = label.lower()
    if not DNS_LABEL_RE.fullmatch(label):
        return None
    return label, inner
