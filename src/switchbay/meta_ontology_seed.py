"""Write a workspace meta-ontology file when it is absent.

Never overwrites an existing file. Existing workspaces stay unchanged
until an explicit action asks for the default file.
"""

from __future__ import annotations

import logging
from pathlib import Path

from . import atomicio, meta_ontology, product_files, product_resolve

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
    if path.exists():
        return False
    seed_kind = kind
    if seed_kind is None:
        try:
            seed_kind = str(product_resolve.resolve(workspace).get("ontology") or "default")
        except Exception:  # noqa: BLE001
            seed_kind = "default"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_text_atomic(path, default_text(seed_kind))
    log.info("wrote %s", path)
    return True


def offer_after_explicit_action(workspace: Path) -> bool:
    """Explicit actions (profile choice, wiki on) may add the default file."""
    return write_if_absent(workspace)
