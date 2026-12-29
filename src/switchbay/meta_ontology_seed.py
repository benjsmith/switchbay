"""Write a workspace meta-ontology file when it is absent.

Never overwrites an existing file. Existing workspaces stay unchanged
until an explicit action asks for the default file.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from . import meta_ontology, product_files, product_resolve

log = logging.getLogger(__name__)


def default_text(kind: str = "default") -> str:
    name = "meta-ontology-rich.yaml" if kind == "rich" else "meta-ontology-default.yaml"
    path = product_files.shipped_dir() / name
    text = product_files.read_text(path)
    if text:
        return text
    fallback = product_files.shipped_dir() / "meta-ontology-default.yaml"
    return product_files.read_text(fallback) or "version: 1\nnodes: []\n"


def write_if_absent(workspace: Path, *, kind: str | None = None) -> bool:
    """Write the seed file. Returns True when a new file was written."""
    path = meta_ontology.config_path(workspace)
    seed_kind = kind
    if seed_kind is None:
        try:
            seed_kind = str(product_resolve.resolve(workspace).get("ontology") or "default")
        except Exception:  # noqa: BLE001
            seed_kind = "default"
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    try:
        fd = os.open(path, flags, 0o644)
    except FileExistsError:
        return False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(default_text(seed_kind))
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        try:
            path.unlink()
        except OSError:
            pass
        raise
    log.info("wrote %s", path)
    return True


def offer_after_explicit_action(workspace: Path) -> bool:
    """Explicit actions (profile choice, wiki on) may add the default file."""
    return write_if_absent(workspace)
