"""Per-workspace product selection and last_definition."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

from . import product_files, product_load, product_schema, workspaces

log = logging.getLogger(__name__)
_LOCK = threading.RLock()


def last_definition() -> str:
    raw = product_files.read_json(product_files.last_definition_path())
    ident = product_schema.valid_id((raw or {}).get("last_definition"))
    if ident and ident in product_load.list_available_ids():
        return ident
    return product_schema.DEFAULT_ID


def write_last_definition(ident: str) -> None:
    with _LOCK:
        product_files.write_json(
            product_files.last_definition_path(),
            {"last_definition": ident},
        )


def workspace_record(workspace: Path) -> dict[str, Any] | None:
    return product_files.read_json(product_files.workspace_product_path(workspace))


def selected_id(workspace: Path) -> str:
    locked = product_load.admin_locked_id()
    if locked:
        return locked
    record = workspace_record(workspace)
    ident = product_schema.valid_id((record or {}).get("definition"))
    available = product_load.list_available_ids()
    if ident and ident in available:
        return ident
    return product_schema.DEFAULT_ID


def selected_scope(workspace: Path) -> str:
    record = workspace_record(workspace) or {}
    scope = str(record.get("scope") or "global").strip().lower()
    return scope if scope in product_schema.SCOPES else "global"


def workspace_overrides(workspace: Path) -> dict[str, Any]:
    if selected_scope(workspace) != "workspace":
        return {}
    record = workspace_record(workspace) or {}
    raw = record.get("overrides")
    if not isinstance(raw, dict):
        return {}
    try:
        parsed = product_schema.parse_definition(
            {**raw, "id": selected_id(workspace)},
            source=str(product_files.workspace_product_path(workspace)),
        )
    except ValueError:
        return {}
    parsed.pop("id", None)
    return parsed


def write_workspace_selection(
    workspace: Path,
    ident: str,
    *,
    scope: str = "global",
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    chosen_scope = scope if scope in product_schema.SCOPES else "global"
    payload: dict[str, Any] = {
        "definition": ident,
        "scope": chosen_scope,
    }
    if chosen_scope == "workspace" and overrides:
        payload["overrides"] = overrides
    product_files.write_json(
        product_files.workspace_product_path(workspace), payload,
    )
    return payload


def select_for_workspace(workspace: Path, ident: str) -> str:
    with _LOCK:
        if product_load.admin_lock():
            raise PermissionError("the organisation set the product profile")
        available = product_load.list_available_ids()
        if ident not in available:
            raise ValueError(f"unknown product profile: {ident}")
        write_workspace_selection(workspace, ident, scope="global")
        write_last_definition(ident)
        log.info("workspace %s product definition %s", workspace, ident)
        return ident


def apply_new_workspace(workspace: Path) -> str:
    """Give a newly created workspace last_definition. Existing files stay."""
    with _LOCK:
        if workspace_record(workspace) is not None:
            return selected_id(workspace)
        ident = product_load.admin_locked_id() or last_definition()
        write_workspace_selection(workspace, ident, scope="global")
        if ident == "coding":
            from . import modestore
            from . import project_kg_sources
            saved = (modestore.load(workspace) or {}).get("wiki")
            sources = saved.get("sources") if isinstance(saved, dict) else None
            if sources is None:
                project_kg_sources.save_wiki_sources(
                    workspace, project_kg_sources.coder_wiki_sources(), partial=False,
                )
        log.info("new workspace %s product definition %s", workspace, ident)
        return ident


def workspace_scoped_peers(ident: str) -> list[str]:
    """Registered workspaces on this profile whose scope is workspace."""
    data = workspaces.load()
    out: list[str] = []
    for raw in data.get("paths") or []:
        path = Path(str(raw))
        record = workspace_record(path)
        if not record:
            continue
        if product_schema.valid_id(record.get("definition")) != ident:
            continue
        if str(record.get("scope") or "") == "workspace":
            out.append(str(path))
    return out


def move_peers_to_global(ident: str) -> list[str]:
    moved: list[str] = []
    for raw in workspace_scoped_peers(ident):
        path = Path(raw)
        write_workspace_selection(path, ident, scope="global")
        moved.append(raw)
    return moved
