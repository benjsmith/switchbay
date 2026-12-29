"""Paths and JSON IO for product selection and overlays."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from . import atomicio, statedir, workspaces

log = logging.getLogger(__name__)

LAST_FILE = "product.json"
PRODUCTS_DIR = "products"


def shipped_dir() -> Path:
    return Path(__file__).resolve().parent / "products"


def last_definition_path() -> Path:
    return workspaces.config_dir() / LAST_FILE


def user_products_dir() -> Path:
    return workspaces.config_dir() / PRODUCTS_DIR


def workspace_product_path(workspace: Path) -> Path:
    return statedir.workspace_state_dir(workspace) / "config" / LAST_FILE


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("product file %s unreadable: %s", path, exc)
        return None
    return data if isinstance(data, dict) else None


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_json_atomic(path, data)


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_text_atomic(path, text)
