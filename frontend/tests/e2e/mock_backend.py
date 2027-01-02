"""Isolated mock HTTP+WS backend for Playwright UI tests.

Labeled E2E_MOCK. Does not call switchbay.daemon.run, does not touch
the live vault, does not read workspaces.json. Serves frontend/dist
and a deterministic /api + /ws surface.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import errno
import json
import os
import pathlib
import shutil
import time
from typing import Any

from aiohttp import WSMsgType, web

WS_A = "/tmp/switchbay-e2e-mock-ws"
WS_B = "/tmp/switchbay-e2e-mock-ws-b"
WS_LARGE = "/tmp/switchbay-e2e-biocure"
GALLERY_WS = pathlib.Path("/tmp/switchbay-e2e-plots-ws")

STATE: dict[str, Any] = {
    "workspace": WS_A,
    "policies": {WS_A: False, WS_B: True, WS_LARGE: False},
    "switch_seq": 0,
    "hydrating": False,
    "hydrate_delay": {},
    "graph_delay": {},
    "fail_switch": set(),
    "rail_events_by_ws": {},
    "rail_events_override": None,
    "emit_stale_hello": False,
    "act": {
        WS_A: {"browser": False, "computer": False},
        WS_B: {"browser": False, "computer": False},
    },
    "admin_allows": True,
    "fail_save": False,
    "clients": set(),
    "thrusters": False,
    "desk_max_live_workers": 8,
    # Curiosity Engine embed fixture: "absent" (no CE install) or "stub"
    # (a tiny fake CEEmbed under /embed/ce). graph_tab adds a Graph tab
    # to the mode so the shell's hide-without-CE rule can be observed.
    "ce": "absent",
    "graph_tab": False,
    "css_json_left": 0,
    "css_poison_after_ok": False,
    "permission_pending": [],
    "pending_hold": False,
    "show_reviews": False,
    "product_id": "full",
    "product_scope": {WS_A: "global", WS_B: "workspace"},
    "product_defs": {},
    "product_created": {},
    "product_locked": False,
    "session_label": "public",
    "exclusion_rules": [],
    "class_items": [],
    "public_rules": [],
    "presidio_enabled": True,
    "comms": [
        {
            "key": "gmail:acct:thread-e2e",
            "provider": "gmail",
            "account_id": "acct",
            "stable_id": "thread-e2e",
            "kind": "email_thread",
            "status": "pending",
            "subject": "Fixture thread",
            "sender": "fixture@example.invalid",
            "deep_link": "https://example.invalid/mail",
            "approved_workspaces": [],
            "suggested_workspaces": [WS_A],
            "content_capability": "ok",
        },
        {
            "key": "gmail:acct:thread-e2e-b",
            "provider": "gmail",
            "account_id": "acct",
            "stable_id": "thread-e2e-b",
            "kind": "email_thread",
            "status": "pending",
            "subject": "Other workspace thread",
            "sender": "other@example.invalid",
            "deep_link": "https://example.invalid/mail-b",
            "approved_workspaces": [],
            "suggested_workspaces": [WS_B],
            "content_capability": "ok",
        },
        {
            "key": "msgraph:acct:team-channel",
            "provider": "msgraph",
            "account_id": "acct",
            "stable_id": "team/t1/channel/c1",
            "kind": "channel",
            "status": "pending",
            "subject": "Fixture Teams channel",
            "sender": "",
            "deep_link": "https://example.invalid/teams",
            "approved_workspaces": [],
            "suggested_workspaces": [WS_A],
            "content_capability": "fail_closed",
            "content_capability_reason": (
                "Teams channel messages have no documented metadata-only "
                "projection; listing is supported, content fetch is refuse-closed. "
                "Approval does not retrieve Teams message bodies."
            ),
        },
    ],
}


def _custom(payload: dict[str, Any]) -> dict[str, Any]:
    return {"type": "CUSTOM", "name": payload.get("type"), "value": payload}


def _policy(workspace: str | None = None) -> dict[str, Any]:
    ws = workspace or STATE["workspace"]
    requested = bool(STATE["policies"].get(ws, False))
    admin = bool(STATE["admin_allows"])
    return {
        "enabled": bool(requested and admin),
        "admin_allows": admin,
        "requested": requested,
        "workspace": ws,
    }


def _act(workspace: str | None = None) -> dict[str, Any]:
    ws = workspace or STATE["workspace"]
    stored = STATE["act"].get(ws) or {"browser": False, "computer": False}
    admin = bool(STATE["admin_allows"])
    browser = bool(stored.get("browser"))
    computer = bool(stored.get("computer"))
    return {
        "browser": bool(browser and admin),
        "computer": bool(computer and admin),
        "admin_allows": admin,
        "requested_browser": browser,
        "requested_computer": computer,
        "workspace": ws,
        "model_warning": None,
    }


def _tabs() -> list[dict[str, Any]]:
    if STATE.get("gallery"):
        return [
            {"id": "plot", "title": "Plot", "kind": "vega", "source": "core"},
            {"id": "library", "title": "Library", "kind": "library", "source": "core"},
        ]
    tabs = [
        {"id": "wiki", "title": "Wiki", "kind": "wiki", "source": "core"},
        {"id": "editor", "title": "Editor", "kind": "markdown", "source": "core"},
        {"id": "agents", "title": "Agents", "kind": "agents", "source": "system"},
        {"id": "comms", "title": "Comms", "kind": "comms", "source": "user"},
    ]
    if STATE["graph_tab"]:
        tabs.append({"id": "graph", "title": "Graph", "kind": "graph", "source": "core"})
    if STATE.get("show_reviews"):
        tabs.append({"id": "reviews", "title": "Reviews", "kind": "report", "source": "core"})
    if STATE.get("show_slideshow"):
        tabs.append({"id": "slideshow", "title": "Slideshow", "kind": "html-deck", "source": "core"})
    tabs.append({"id": "table", "title": "Table", "kind": "duckdb", "source": "core"})
    tabs.append({"id": "overview", "title": "Overview", "kind": "overview", "source": "core"})
    tabs.append({"id": "live-preview", "title": "Live Preview", "kind": "live-preview", "source": "core"})
    if STATE.get("thrusters"):
        tabs.append({"id": "thrusters", "title": "Hopper", "kind": "thrusters", "source": "user"})
    return tabs


_GLYPH_DIR = pathlib.Path(__file__).resolve().parents[3] / "src" / "switchbay" / "products"


def _shipped_glyph(ident: str) -> str:
    return (_GLYPH_DIR / f"{ident}.svg").read_text(encoding="utf-8")


_PRODUCTS = {
    "full": {
        "id": "full", "display_name": "Workbench",
        "color": {"light": "#2f9874", "dark": "#6be8b3"},
        "glyph_svg": _shipped_glyph("full"),
        "defaults": {"ui_mode": "power", "ui_mode_lock": False, "graph": True, "landing_tab": None},
        "tabs": {"show": ["graph", "overview", "agents"], "hide": []},
        "desks": {"emphasize": [], "hide": []},
        "settings": {"hide": []},
    },
    "coding": {
        "id": "coding", "display_name": "Coder",
        "color": {"light": "#2b6f9e", "dark": "#7eb6dc"},
        "glyph_svg": _shipped_glyph("coding"),
        "defaults": {
            "ui_mode": "power", "ui_mode_lock": False, "wiki": False,
            "graph": False, "landing_tab": "live-preview", "sharing_emphasis": True,
        },
        "tabs": {
            "show": ["overview", "live-preview", "projects", "agents", "editor"],
            "hide": ["graph", "table", "spreadsheet", "plot", "sketch", "library"],
        },
        "desks": {"emphasize": ["code", "auto", "research"], "hide": []},
        "settings": {"hide": []},
        "curator_guidance": "This workspace is a coding session. A companion project wiki, when enabled, holds the institutional why rather than commit metrics.",
    },
    "science": {
        "id": "science", "display_name": "Scientist",
        "color": {"light": "#1f7a72", "dark": "#5ec4bc"},
        "glyph_svg": _shipped_glyph("science"),
        "defaults": {"ui_mode": "power", "graph": True},
        "tabs": {"hide": ["table", "live-preview"]}, "desks": {"hide": ["code"]}, "settings": {"hide": []},
    },
    "engineering": {
        "id": "engineering", "display_name": "Engineer",
        "color": {"light": "#9a6a1f", "dark": "#e0b15a"},
        "glyph_svg": _shipped_glyph("engineering"),
        "defaults": {"ui_mode": "power", "graph": True},
        "tabs": {"hide": []}, "desks": {"emphasize": ["rca", "curate", "research", "auto"], "hide": []}, "settings": {"hide": []},
    },
    "helper": {
        "id": "helper", "display_name": "Assistant",
        "color": {"light": "#c4652a", "dark": "#f0a060"},
        "glyph_svg": _shipped_glyph("helper"),
        "defaults": {"ui_mode": "zen", "ui_mode_lock": True, "graph": True},
        "tabs": {"show": ["graph", "agents"], "hide": ["table", "spreadsheet", "plot", "sketch", "library", "overview", "live-preview", "projects", "editor"]},
        "desks": {"emphasize": ["projects", "auto", "curate", "deck"], "hide": ["code", "research"]},
        "settings": {"hide": ["packs", "mcp", "pi", "wiki-health", "comms"]},
        "zen_surfaces": ["agents", "chat"],
    },
}


_PRESET_IDS = ("full", "coding", "science", "engineering", "helper")
_SHIPPED_PRODUCTS = {key: dict(value) for key, value in _PRODUCTS.items()}


def _restore_defaults(ident: str) -> dict[str, Any]:
    if ident in _PRESET_IDS:
        return dict(_SHIPPED_PRODUCTS[ident])
    created = (STATE.get("product_created") or {}).get(ident)
    if created:
        return dict(created)
    return dict(_PRODUCTS.get(ident) or _SHIPPED_PRODUCTS["full"])


def _at_defaults(base: dict[str, Any], ident: str) -> bool:
    baseline = _restore_defaults(ident)
    def norm(row: dict[str, Any]) -> dict[str, Any]:
        defaults = dict(row.get("defaults") or {})
        return {
            "display_name": row.get("display_name"),
            "color": row.get("color"),
            "tabs_hide": sorted((row.get("tabs") or {}).get("hide") or []),
            "desks_hide": sorted((row.get("desks") or {}).get("hide") or []),
            "settings_hide": sorted((row.get("settings") or {}).get("hide") or []),
            "ui_mode": defaults.get("ui_mode") or "power",
            "graph": defaults.get("graph", True) is not False,
            "landing_tab": defaults.get("landing_tab") or None,
            "wiki": defaults.get("wiki"),
            "ui_mode_lock": bool(defaults.get("ui_mode_lock")),
            "sharing_emphasis": bool(defaults.get("sharing_emphasis")),
            "curator_guidance": row.get("curator_guidance") or "",
        }
    return norm(base) == norm(baseline)


def _apply_overlay(ident: str, definition: dict[str, Any]) -> None:
    current = dict(_PRODUCTS.get(ident) or _SHIPPED_PRODUCTS["full"])
    if isinstance(definition, dict):
        for key in ("display_name", "color", "tabs", "desks", "settings", "defaults", "curator_guidance"):
            if key in definition:
                current[key] = definition[key]
    _PRODUCTS[ident] = current
    STATE.setdefault("product_defs", {})[ident] = definition


def _product_payload() -> dict[str, Any]:
    ident = str(STATE.get("product_id") or "full")
    base = dict(_PRODUCTS.get(ident) or _PRODUCTS["full"])
    overlay = (STATE.get("product_defs") or {}).get(ident) or {}
    if overlay:
        base.update(overlay)
    ws = STATE["workspace"]
    catalog = []
    for row in _PRODUCTS.values():
        catalog.append({
            "id": row["id"],
            "display_name": row["display_name"],
            "color": row["color"],
            "glyph_svg": row["glyph_svg"],
            "preset": row["id"] in _PRESET_IDS,
        })
    scoped = [
        path for path, scope in (STATE.get("product_scope") or {}).items()
        if scope == "workspace"
    ]
    defaults = dict(base.get("defaults") or {})
    hide = list((base.get("tabs") or {}).get("hide") or [])
    graph_on = defaults.get("graph", True) is not False and "graph" not in hide
    return {
        **base,
        "scope": (STATE.get("product_scope") or {}).get(ws, "global"),
        "locked": bool(STATE.get("product_locked")),
        "catalog": catalog,
        "workspace_scoped": scoped if ident == "coding" else [],
        "graph": graph_on,
        "landing_tab": defaults.get("landing_tab"),
        "ui_mode_lock": bool(defaults.get("ui_mode_lock")),
        "settings_hide": list((base.get("settings") or {}).get("hide") or []),
        "definition": base,
        "last_definition": ident,
        "preset": ident in _PRESET_IDS,
        "restore_defaults": _restore_defaults(ident),
        "at_defaults": _at_defaults(base, ident),
        "curator_guidance": base.get("curator_guidance") or "",
    }


def _hello() -> dict[str, Any]:
    ws = STATE["workspace"]
    product = _product_payload()
    tabs = _tabs()
    if product.get("graph") is False:
        tabs = [t for t in tabs if t.get("id") != "graph"]
    hidden = set((product.get("tabs") or {}).get("hide") or [])
    if hidden:
        tabs = [t for t in tabs if t.get("id") not in hidden]
    return {
        "type": "hello",
        "workspace": ws,
        "default_file": None,
        "mode": {
            "name": "default",
            "tabs": tabs,
            "product": product,
        },
        "product": product,
        "selection": None,
        "workspaces": {
            "paths": [WS_A, WS_B, WS_LARGE],
            "active": ws,
        },
        "thread_id": "th-e2e",
        "hydrating": bool(STATE.get("hydrating")),
        "switch_seq": int(STATE.get("switch_seq") or 0),
        "web_policy": _policy(ws),
        "act_policy": _act(ws),
    }


async def _broadcast(payload: dict[str, Any]) -> None:
    dead = []
    inner = payload if isinstance(payload, dict) else {}
    raw = json.dumps(_custom(inner) if inner.get("type") != "CUSTOM" else inner)
    for ws in list(STATE["clients"]):
        try:
            await ws.send_str(raw)
        except Exception:  # noqa: BLE001
            dead.append(ws)
    for ws in dead:
        STATE["clients"].discard(ws)


async def handle_health(_request: web.Request) -> web.Response:
    return web.json_response({
        "ok": True,
        "boot_id": "e2e-mock",
        "pid": 0,
        "started_at": 0,
        "frontend_mtime": 0,
        "workspace": STATE["workspace"],
        "service_managed": False,
        "repo_root": "",
        "policy": {"profile": "open", "source": "mock"},
        "e2e_mock": True,
        "gallery": bool(STATE.get("gallery")),
    })


def _requested_workspace(request: web.Request, body: dict[str, Any] | None = None) -> str:
    if isinstance(body, dict):
        raw = str(body.get("workspace") or "").strip()
        if raw:
            return raw
    q = str(request.rel_url.query.get("workspace") or "").strip()
    if q:
        return q
    hdr = (
        request.headers.get("X-Switchbay-Workspace")
        or request.headers.get("X-Workspace")
        or ""
    ).strip()
    if hdr:
        return hdr
    return str(STATE["workspace"])


async def handle_web_policy_get(request: web.Request) -> web.Response:
    ws = _requested_workspace(request)
    return web.json_response(_policy(ws))


async def handle_web_policy_post(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    ws = _requested_workspace(request, body if isinstance(body, dict) else None)
    if STATE["fail_save"] or request.headers.get("X-E2E-Fail") == "1":
        return web.json_response(
            {"error": "save failed", **_policy(ws)},
            status=500,
        )
    if not isinstance(body, dict) or "enabled" not in body:
        return web.json_response({"error": "enabled required"}, status=400)
    STATE["policies"][ws] = bool(body.get("enabled"))
    view = _policy(ws)
    await _broadcast({"type": "web_policy", **view})
    return web.json_response({"ok": True, **view})


async def handle_act_policy_get(request: web.Request) -> web.Response:
    ws = _requested_workspace(request)
    return web.json_response(_act(ws))


async def handle_act_policy_post(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    ws = _requested_workspace(request, body if isinstance(body, dict) else None)
    if STATE["fail_save"] or request.headers.get("X-E2E-Fail") == "1":
        return web.json_response(
            {"error": "save failed", **_act(ws)},
            status=500,
        )
    if not isinstance(body, dict) or ("browser" not in body and "computer" not in body):
        return web.json_response({"error": "browser or computer required"}, status=400)
    stored = dict(STATE["act"].get(ws) or {"browser": False, "computer": False})
    if "browser" in body:
        stored["browser"] = bool(body.get("browser"))
    if "computer" in body:
        stored["computer"] = bool(body.get("computer"))
    STATE["act"][ws] = stored
    view = _act(ws)
    await _broadcast({"type": "act_policy", **view})
    return web.json_response({"ok": True, **view})


def _comms_visible(item: dict[str, Any], ws: str) -> bool:
    if not ws:
        return True
    suggested = list(item.get("suggested_workspaces") or [])
    approved = list(item.get("approved_workspaces") or [])
    if ws in suggested or ws in approved:
        return True
    status = str(item.get("status") or "")
    if status in ("pending", "blocked", "revoked") and not suggested and not approved:
        return True
    return False


async def handle_comms_get(request: web.Request) -> web.Response:
    ws = _requested_workspace(request)
    items = [i for i in STATE["comms"] if _comms_visible(i, ws)]
    return web.json_response({
        "items": items,
        "pending": sum(1 for i in items if i.get("status") == "pending"),
        "workspace": ws,
        "workspaces": [
            {"path": WS_A, "name": "ws-a"},
            {"path": WS_B, "name": "ws-b"},
        ],
    })


async def handle_comms_post(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    key = str((body or {}).get("key") or "")
    action = str((body or {}).get("action") or "")
    for item in STATE["comms"]:
        if item.get("key") == key:
            if action == "approve":
                item["status"] = "approved"
                ws = str((body or {}).get("workspace") or STATE["workspace"])
                item["approved_workspaces"] = [ws]
                if item.get("content_capability") == "fail_closed":
                    item["ingest_state"] = "unsupported"
                    item["ingest_error"] = (
                        "This source can be listed, but message content cannot be retrieved."
                    )
                else:
                    item["ingest_state"] = "ingested"
                    item["ingest_error"] = ""
            elif action == "reject":
                item["status"] = "rejected"
            elif action == "revoke":
                item["status"] = "revoked"
            await _broadcast({"type": "comms.review", "key": key, "action": action})
            return web.json_response({
                "ok": True,
                "item": item,
                "ingest_state": item.get("ingest_state") or "",
                "ingest_error": item.get("ingest_error") or "",
            })
    return web.json_response({"error": "unknown"}, status=404)


async def handle_comms_open(_request: web.Request) -> web.Response:
    await _broadcast({"type": "open_comms"})
    return web.json_response({"ok": True})


async def handle_settings_get(_request: web.Request) -> web.Response:
    return web.json_response({
        "rail_history_local": True,
        "rail_history_path": "/tmp",
        "workspace_synced": None,
        "desk_max_live_workers": STATE["desk_max_live_workers"],
        "voice_engine": "auto",
        "voice_stt_model": STATE.get("voice_stt_model", "large-v3-turbo-q5_0"),
        "voice_silence_complete_ms": 1100,
        "voice_silence_incomplete_ms": 2300,
        "requested": STATE["desk_max_live_workers"],
        "min": 4,
        "default": 8,
        "hard_max": 8,
        "admin_ceiling": None,
        "chief_counted": True,
        "note": "Total live seats per desk, including the chief-of-staff.",
        "proxied_skill_embeds": False,
        "ce_graph": {
            "installed": STATE["ce"] == "stub",
            "has_wiki": STATE["ce"] == "stub",
        },
    })


async def handle_settings_post(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    if "desk_max_live_workers" in (body or {}):
        try:
            n = int(body["desk_max_live_workers"])
        except (TypeError, ValueError):
            n = 8
        STATE["desk_max_live_workers"] = max(4, min(8, n))
    if "voice_stt_model" in (body or {}):
        STATE["voice_stt_model"] = str(body["voice_stt_model"])
    if "voice_engine" in (body or {}):
        STATE["voice_engine"] = str(body["voice_engine"])
    return await handle_settings_get(request)


async def handle_workspaces(_request: web.Request) -> web.Response:
    return web.json_response({
        "paths": [WS_A, WS_B, WS_LARGE],
        "active": STATE["workspace"],
    })


async def _finish_hydrate(seq: int, path: str) -> None:
    delay = float((STATE.get("hydrate_delay") or {}).get(path) or 0)
    if delay > 0:
        await asyncio.sleep(delay)
    stale = int(STATE.get("switch_seq") or 0) != seq or STATE["workspace"] != path
    if stale and not STATE.get("emit_stale_hello"):
        return
    if not stale:
        STATE["hydrating"] = False
        await _broadcast(_hello())
        return
    hello = _hello()
    hello["workspace"] = path
    hello["workspaces"] = {**hello["workspaces"], "active": path}
    hello["hydrating"] = False
    hello["switch_seq"] = seq
    await _broadcast(hello)


async def handle_workspaces_switch(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    path = str((body or {}).get("path") or WS_A)
    if path in (STATE.get("fail_switch") or set()):
        # A refetch after a rejected switch must not look like the
        # restored snapshot. The previous workspace keeps its own events
        # unless the client asks again.
        STATE["rail_events_override"] = [{
            "event_id": 99,
            "thread_id": "th-e2e",
            "created_at": 0,
            "kind": "user",
            "source": "user",
            "actor": None,
            "summary": "refetch decoy transcript",
            "payload": None,
            "ref_id": None,
            "run_id": None,
        }]
        return web.json_response({"error": "switch refused"}, status=400)
    STATE["switch_seq"] = int(STATE.get("switch_seq") or 0) + 1
    seq = int(STATE["switch_seq"])
    STATE["workspace"] = path
    STATE["policies"].setdefault(path, path == WS_B)
    # First stylesheet fetch after a switch can race the viewer restart.
    STATE["css_json_left"] = 1
    STATE["css_poison_after_ok"] = True
    delay = float((STATE.get("hydrate_delay") or {}).get(path) or 0)
    STATE["hydrating"] = delay > 0
    await _broadcast(_hello())
    if delay > 0:
        asyncio.create_task(_finish_hydrate(seq, path))
    return web.json_response({"ok": True, "active": path, "hydrating": STATE["hydrating"]})


async def handle_mode(_request: web.Request) -> web.Response:
    return web.json_response(_hello()["mode"])


async def handle_product_get(_request: web.Request) -> web.Response:
    return web.json_response(_product_payload())


async def handle_product_select(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    if STATE.get("product_locked"):
        return web.json_response({"error": "the organisation set the product profile"}, status=403)
    ident = str((body or {}).get("id") or "full")
    if ident not in _PRODUCTS:
        return web.json_response({"error": "unknown"}, status=400)
    STATE["product_id"] = ident
    await _broadcast(_hello())
    return web.json_response(_product_payload())


async def handle_product_save(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    if STATE.get("product_locked"):
        return web.json_response({"error": "the organisation set the product profile"}, status=403)
    ident = str(STATE.get("product_id") or "full")
    scope = str((body or {}).get("scope") or "workspace")
    definition = (body or {}).get("definition") or {}
    if scope == "global":
        peers = [
            path for path, sc in (STATE.get("product_scope") or {}).items()
            if sc == "workspace"
        ] if ident == "coding" else []
        if peers and "move_workspace_scoped" not in (body or {}):
            return web.json_response({
                "warning": "workspace_scoped",
                "workspaces": peers,
            })
        if (body or {}).get("move_workspace_scoped") is True:
            for path in peers:
                STATE["product_scope"][path] = "global"
        STATE["product_scope"][STATE["workspace"]] = "global"
    else:
        STATE["product_scope"][STATE["workspace"]] = "workspace"
    _apply_overlay(ident, definition if isinstance(definition, dict) else {})
    await _broadcast(_hello())
    return web.json_response(_product_payload())


async def handle_product_create(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    if STATE.get("product_locked"):
        return web.json_response({"error": "the organisation set the product profile"}, status=403)
    name = str((body or {}).get("name") or "Custom").strip() or "Custom"
    ident = "custom"
    created = {
        **_SHIPPED_PRODUCTS["full"],
        "id": ident,
        "display_name": name,
        "curator_guidance": "",
    }
    _PRODUCTS[ident] = dict(created)
    STATE.setdefault("product_created", {})[ident] = dict(created)
    STATE["product_id"] = ident
    await _broadcast(_hello())
    return web.json_response(_product_payload())


async def handle_product_restore(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    if STATE.get("product_locked"):
        return web.json_response({"error": "the organisation set the product profile"}, status=403)
    ident = str(STATE.get("product_id") or "full")
    scope = str((body or {}).get("scope") or "workspace")
    if scope == "global":
        peers = [
            path for path, sc in (STATE.get("product_scope") or {}).items()
            if sc == "workspace"
        ] if ident == "coding" else []
        if peers and "move_workspace_scoped" not in (body or {}):
            return web.json_response({
                "warning": "workspace_scoped",
                "workspaces": peers,
            })
        if (body or {}).get("move_workspace_scoped") is True:
            for path in peers:
                STATE["product_scope"][path] = "global"
        STATE["product_scope"][STATE["workspace"]] = "global"
    else:
        STATE["product_scope"][STATE["workspace"]] = "workspace"
    baseline = _restore_defaults(ident)
    _PRODUCTS[ident] = copy.deepcopy(baseline)
    STATE.setdefault("product_defs", {}).pop(ident, None)
    await _broadcast(_hello())
    return web.json_response(_product_payload())


async def handle_product_delete(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    if STATE.get("product_locked"):
        return web.json_response({"error": "the organisation set the product profile"}, status=403)
    ident = str((body or {}).get("id") or "")
    if ident in _PRESET_IDS:
        return web.json_response({"error": "preset profiles cannot be deleted"}, status=400)
    _PRODUCTS.pop(ident, None)
    STATE.setdefault("product_defs", {}).pop(ident, None)
    STATE.setdefault("product_created", {}).pop(ident, None)
    if STATE.get("product_id") == ident:
        STATE["product_id"] = "full"
    await _broadcast(_hello())
    return web.json_response(_product_payload())


async def handle_product_glyph(_request: web.Request) -> web.Response:
    return web.json_response({
        "svg": _PRODUCTS["full"]["glyph_svg"],
    })


async def handle_threads(_request: web.Request) -> web.Response:
    return web.json_response({
        "threads": [{
            "thread_id": "th-e2e",
            "title": "Chat",
            "kind": "structured-agent",
            "project": None,
            "created_at": 0,
            "updated_at": 0,
            "chat_count": 0,
            "last_summary": "",
            "running": 0,
        }],
        "focused": "th-e2e",
    })


def _empty_graph() -> dict[str, Any]:
    return {
        "workspace": STATE["workspace"],
        "generated_at": "0",
        "palette": {},
        "nodes": [],
        "edges": [],
        "pages": {},
    }


async def handle_graph(request: web.Request) -> web.Response:
    ws = str(request.rel_url.query.get("workspace") or STATE["workspace"])
    delay = float((STATE.get("graph_delay") or {}).get(ws) or 0)
    if delay > 0:
        await asyncio.sleep(delay)
    if ws != STATE["workspace"] and request.rel_url.query.get("workspace"):
        # Still return the requested workspace's empty bundle so a
        # stale in-flight load can complete without rewriting active.
        payload = _empty_graph()
        payload["workspace"] = ws
        return web.json_response(payload)
    return web.json_response(_empty_graph())


async def handle_json(request: web.Request) -> web.Response:
    path = request.path
    if path.startswith("/api/graph"):
        return web.json_response(_empty_graph())
    if path == "/api/easter/thrusters" and request.method == "GET":
        return web.json_response({"armed": bool(STATE.get("thrusters"))})
    if path == "/api/easter/thrusters" and request.method == "POST":
        body = await request.json()
        STATE["thrusters"] = bool((body or {}).get("armed"))
        await _broadcast(_hello())
        if STATE["thrusters"]:
            await _broadcast({"type": "open_thrusters"})
        return web.json_response({"ok": True, "armed": bool(STATE["thrusters"])})
    if path == "/api/easter/thrusters/close" and request.method == "POST":
        STATE["thrusters"] = False
        await _broadcast(_hello())
        return web.json_response({"ok": True, "removed": True})
    if path.startswith("/api/llm/reasoning"):
        return web.json_response({
            "provider": "",
            "model": None,
            "options": [],
            "selected": None,
        })
    if path == "/api/workspaces/wiki/sources":
        sources = STATE.setdefault("wiki_sources", {
            "chat_history": False,
            "thread_artifacts": False,
            "github_pr_evidence": False,
        })
        github = STATE.setdefault("wiki_github", {"repo": "", "pulls": True, "comments": True})
        if request.method in ("POST", "PATCH"):
            body = await request.json()
            patch = body.get("sources", body) if isinstance(body, dict) else {}
            if isinstance(patch, dict):
                for key, value in patch.items():
                    if key in sources and isinstance(value, bool):
                        sources[key] = value
            if isinstance(body, dict) and isinstance(body.get("github"), dict):
                github.update(body["github"])
        return web.json_response({
            "sources": dict(sources),
            "effective_sources": dict(sources),
            "github": dict(github),
            "locations": {
                "sources": "/tmp/switchbay-e2e-mock-ws/wiki/sources",
                "raw": "/tmp/switchbay-e2e-mock-ws/vault/raw",
                "registered_folders": [],
            },
            "code_ingestion": {
                "allowed": False,
                "note": "Source code is never copied into the graph. Pages link to code by file path and commit.",
            },
            "policy": {"profile": "open", "github_pr_fetch_allowed": True},
        })
    if path.startswith("/api/workspaces"):
        return web.json_response({
            "home": STATE["workspace"],
            "expanded": STATE["workspace"],
            "exists": True,
            "candidates": [],
            "active": STATE["workspace"],
            "ok": True,
        })
    if path.startswith("/api/wiki-health/pending"):
        return web.json_response({"pending": []})
    if path.startswith("/api/wiki-health"):
        return web.json_response({
            "enabled": True, "model_check": True, "curate_usage_cap": None,
            "status": {"state": "healthy", "findings": 0},
            "findings": [], "total": 0, "pending": None,
        })
    if path.startswith("/api/curator-profile"):
        return web.json_response({"profile": "", "text": ""})
    if path.startswith("/api/walkthrough"):
        return web.json_response({"done": True})
    if path.startswith("/api/localllm/harness"):
        return web.json_response({
            "text": "", "lines": 0, "refine_lines": 0, "path": "",
        })
    if path.startswith("/api/localllm"):
        return web.json_response({
            "plan": {"ok": False, "ram_gb": 0},
            "config": {}, "install": None,
            "candidates": [], "installed": [], "servers": [],
            "backends": {},
        })
    if path.startswith("/api/voice/models"):
        return web.json_response({
            "extra": False,
            "stt_ready": False,
            "tts_ready": False,
            "download_allowed": False,
            "stt_model": STATE.get("voice_stt_model", "large-v3-turbo-q5_0"),
            "models": [
                {"id": "large-v3-turbo-q5_0", "installed": False, "size": 574041195, "default": True},
                {"id": "small-q5_1", "installed": False, "size": 190085487, "default": False},
                {"id": "base-q5_1", "installed": False, "size": 59707625, "default": False},
            ],
            "download": {
                "state": "idle", "file": "", "received": 0, "total": 0, "error": None,
            },
        })
    if path.startswith("/api/settings"):
        return web.json_response({"orchestration_preference": 0.5})
    if path.startswith("/api/pasteboard"):
        return web.json_response({"slots": []})
    if path.startswith("/api/action-buttons"):
        return web.json_response({"buttons": []})
    if path.startswith("/api/permission/pending"):
        return await handle_permission_pending(request)
    if path.startswith("/api/permission"):
        return web.json_response({
            "pending": [], "muted_origins": [], "patterns": [],
        })
    if path.startswith("/api/packs"):
        return web.json_response({"packs": [], "registry": []})
    if path.startswith("/api/mcp-servers"):
        return web.json_response({"servers": []})
    if path.startswith("/api/user-tabs"):
        return web.json_response({"tabs": []})
    if path.startswith("/api/watch-folders"):
        return web.json_response({"folders": [], "pending": []})
    if path.startswith("/api/streams"):
        return web.json_response({
            "accounts": [],
            "providers": {
                "imap": {
                    "label": "IMAP",
                    "needs_secret": True,
                    "auth": "password",
                    "fields": [],
                    "setup_help": "",
                },
            },
            "redirect_uri": "",
            "workspaces": [],
        })
    if path.startswith("/api/orchestration"):
        return web.json_response({"runs": [], "policy": {}, "interrupted": []})
    if path.startswith("/api/llm"):
        return web.json_response({
            "providers": [],
            "keychain_available": False,
            "keychain_backend": "none",
            "default_provider": "",
            "default_model": "",
            "policy": {
                "profile": "open",
                "features": {
                    "user_mcp_servers": True,
                    "comms_streams": True,
                },
            },
        })
    if path.startswith("/api/verbs"):
        return web.json_response({"verbs": []})
    if path.startswith("/api/projects"):
        return web.json_response({"projects": []})
    if path.startswith("/api/tree"):
        return web.json_response({"files": []})
    if path.startswith("/api/sources"):
        return web.json_response({
            "sources": [], "internal_pages": 0, "pages_scanned": 0,
        })
    if path.startswith("/api/file-routes"):
        return web.json_response({"routes": []})
    if path.startswith("/api/threads"):
        return await handle_threads(request)
    if path.startswith("/api/rail/events"):
        override = STATE.get("rail_events_override")
        if override is not None:
            events = list(override)
        else:
            by_ws = STATE.get("rail_events_by_ws") or {}
            events = list(by_ws.get(STATE["workspace"]) or [])
        thread_id = request.rel_url.query.get("thread_id")
        if thread_id:
            events = [row for row in events if row.get("thread_id") == thread_id]
        return web.json_response({
            "events": events,
            "has_more": False,
        })
    if path.startswith("/api/runs"):
        return web.json_response({"runs": []})
    if path.startswith("/api/tools"):
        return web.json_response({"tools": []})
    if path.startswith("/api/agent_rules"):
        return web.json_response({"rules": []})
    if path.startswith("/api/command_palettes"):
        return web.json_response({
            "commands": [],
            "rung": {"label": "Economy", "prompt_budget": 0},
        })
    if path.startswith("/api/desks"):
        return web.json_response({"desks": []})
    if path.startswith("/api/skills"):
        return web.json_response({"skills": []})
    if path == "/api/prompts/ensure":
        return web.json_response({"ok": True})
    if path == "/api/prompts/file":
        return web.json_response({
            "content": "# Saved prompts\n",
            "text": "# Saved prompts\n",
        })
    if path.startswith("/api/proposals"):
        return web.json_response({"proposals": []})
    return web.json_response({})


async def handle_ws(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    STATE["clients"].add(ws)
    await ws.send_str(json.dumps(_custom(_hello())))
    try:
        async for msg in ws:
            if msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                break
    finally:
        STATE["clients"].discard(ws)
    return ws


async def handle_fail_save(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    STATE["fail_save"] = bool((body or {}).get("fail"))
    return web.json_response({"ok": True, "fail_save": STATE["fail_save"]})


def _permission_pending() -> list[dict[str, Any]]:
    rows = STATE.setdefault("permission_pending", [])
    return rows if isinstance(rows, list) else []


async def handle_permission_pending(_request: web.Request) -> web.Response:
    """Hold the snapshot until the spec releases it, then return live cards."""
    while STATE.get("pending_hold"):
        await asyncio.sleep(0.02)
    return web.json_response({
        "pending": list(_permission_pending()),
        "muted_origins": [],
    })


async def handle_pending_hold(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    STATE["pending_hold"] = bool((body or {}).get("hold"))
    return web.json_response({"ok": True, "hold": STATE["pending_hold"]})


async def handle_push(request: web.Request) -> web.Response:
    body = await request.json()
    if isinstance(body, dict) and body.get("type") == "permission_request":
        req_id = str(body.get("req_id") or "")
        rows = _permission_pending()
        rows[:] = [row for row in rows if row.get("req_id") != req_id]
        rows.append({
            "req_id": req_id,
            "provider": body.get("provider"),
            "tool": body.get("tool"),
            "tool_input": body.get("tool_input") or {},
            "pattern": body.get("pattern"),
            "run_id": body.get("run_id"),
            "thread_id": body.get("thread_id"),
            "origin": body.get("origin"),
            "origin_path": body.get("origin_path"),
        })
    if isinstance(body, dict) and body.get("type") == "web_policy":
        ws = str(body.get("workspace") or STATE["workspace"])
        if "enabled" in body:
            STATE["policies"][ws] = bool(body.get("enabled"))
        if "admin_allows" in body:
            STATE["admin_allows"] = bool(body.get("admin_allows"))
    await _broadcast(body if isinstance(body, dict) else {})
    return web.json_response({"ok": True})


async def handle_permission_decide(request: web.Request) -> web.Response:
    """Record what the rail card posts so a spec can check it."""
    body = await request.json()
    STATE.setdefault("permission_decisions", []).append(body if isinstance(body, dict) else {})
    if isinstance(body, dict):
        req_id = body.get("req_id")
        rows = _permission_pending()
        rows[:] = [row for row in rows if row.get("req_id") != req_id]
        await _broadcast({
            "type": "permission_resolved",
            "req_id": req_id,
            "decision": body.get("decision"),
        })
    return web.json_response({"ok": True})


async def handle_permission_decisions(_request: web.Request) -> web.Response:
    return web.json_response({"decisions": STATE.get("permission_decisions", [])})


async def handle_ce_mode(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    mode = str((body or {}).get("mode") or "absent")
    STATE["ce"] = mode if mode in ("absent", "stub") else "absent"
    STATE["graph_tab"] = bool((body or {}).get("graph_tab"))
    return web.json_response({"ok": True, "ce": STATE["ce"], "graph_tab": STATE["graph_tab"]})


# A stand-in for CE's embed.js: enough of CEEmbed.create for Switch Bay's
# dual-mount session (sidebar shell + canvas shell are Switch Bay markup).
_CE_EMBED_STUB = """
(function () {
  window.CEEmbed = {
    create: function (opts) {
      return fetch(opts.dataUrl).then(function (r) { return r.json(); }).then(function (data) {
        var live = false;
        return {
          getData: function () { return data; },
          mountSidebar: function (el) {
            var list = el.querySelector('#sidebar-list');
            if (list) list.innerHTML = ''
              + '<div class="type-group" data-type="concept">'
              + '<button type="button" class="type-group-header">'
              + '<span class="group-chev">▾</span>'
              + '<span class="type-group-name">Concepts</span>'
              + '<span class="type-group-count">1</span>'
              + '</button>'
              + '<div class="type-group-body">'
              + '<div class="sidebar-row" data-id="p1">[con] Page one</div>'
              + '</div></div>';
          },
          mountCanvas: function (el) {
            live = true;
            var graph = (el && el.querySelector && el.querySelector('#graph')) || el;
            if (!graph) return;
            graph.innerHTML = '<svg viewBox="0,0,0,0" width="100%" height="100%"></svg>';
            function measure() {
              var svg = graph.querySelector('svg');
              if (!svg) return;
              var box = svg.getBoundingClientRect();
              if (box.width < 2 || box.height < 2) return;
              svg.setAttribute('viewBox', (-box.width / 2) + ',' + (-box.height / 2) + ',' + box.width + ',' + box.height);
            }
            window.addEventListener('resize', measure);
            measure();
          },
          unmountCanvas: function (o) { if (o && o.destroy) live = false; },
          isCanvasLive: function () { return live; },
          revalidate: function () {},
          destroy: function () { live = false; },
        };
      });
    },
  };
})();
"""


async def handle_ce_static(request: web.Request) -> web.Response:
    if STATE["ce"] != "stub":
        return web.Response(status=502, text="CE viewer not running")
    name = request.match_info.get("name", "")
    if name.endswith(".css"):
        left = int(STATE.get("css_json_left") or 0)
        if left > 0:
            STATE["css_json_left"] = left - 1
            return web.json_response(
                {"error": "embed upstream unreachable"}, status=502,
            )
        if STATE.get("css_poison_after_ok"):
            STATE["css_poison_after_ok"] = False
            STATE["css_json_left"] = 1
        css = (
            ".type-group-header{display:flex;align-items:center;gap:8px;width:100%;}"
            ".sidebar-row{display:flex;align-items:center;}"
            ".group-chev{display:inline-flex;width:10px;}"
        )
        return web.Response(text=css, content_type="text/css")
    body = _CE_EMBED_STUB if name == "embed.js" else "/* stub */"
    return web.Response(text=body, content_type="application/javascript")


async def handle_ce_data(_request: web.Request) -> web.Response:
    if STATE["ce"] != "stub":
        return web.Response(status=502, text="CE viewer not running")
    return web.json_response({
        "workspace": STATE["workspace"],
        "palette": {},
        "nodes": [{"id": "p1", "path": "wiki/concepts/p1.md", "title": "Page one", "type": "concept"}],
        "edges": [],
        "pages": {"p1": {"id": "p1", "path": "wiki/concepts/p1.md", "title": "Page one",
                         "type": "concept", "body_html": "<p>one</p>"}},
    })


async def handle_session_label(request: web.Request) -> web.Response:
    if request.method == "GET":
        return web.json_response({"label": STATE.get("session_label") or "public", "session": "e2e"})
    return web.json_response({"ok": True, "after": "public"})


async def handle_exclusion(request: web.Request) -> web.Response:
    if request.method == "PUT":
        body = await request.json()
        rules = body.get("rules") if isinstance(body, dict) else []
        cleaned = []
        for index, row in enumerate(rules or []):
            if not isinstance(row, dict) or not str(row.get("description") or "").strip():
                continue
            cleaned.append({
                "id": str(row.get("id") or f"r{index}"),
                "description": str(row["description"]),
                "decision": str(row.get("decision") or "ask"),
            })
        STATE["exclusion_rules"] = cleaned
    return web.json_response({"rules": STATE.get("exclusion_rules") or []})


async def handle_class_queue(_request: web.Request) -> web.Response:
    return web.json_response({"items": STATE.get("class_items") or [], "mandatory": False})


async def handle_class_decide(request: web.Request) -> web.Response:
    body = await request.json()
    item_id = str(body.get("id") or "")
    label = str(body.get("label") or "")
    STATE["class_items"] = [
        row for row in (STATE.get("class_items") or []) if row.get("id") != item_id
    ]
    return web.json_response({"ok": True, "item": {"id": item_id, "classification": label}})


async def handle_public_write(request: web.Request) -> web.Response:
    if request.method == "GET":
        return web.json_response({
            "presidio_installed": False,
            "presidio_enabled": STATE.get("presidio_enabled", True),
            "user_may_toggle": True,
            "guidance": "Presidio is off in this workspace, so public writes are not scanned for personal data.",
            "rules": STATE.get("public_rules") or [],
        })
    body = await request.json()
    if request.path.endswith("/presidio"):
        STATE["presidio_enabled"] = bool(body.get("enabled", True))
        return web.json_response({"ok": True, "enabled": STATE["presidio_enabled"], "guidance": "Presidio is off in this workspace, so public writes are not scanned for personal data."})
    if request.path.endswith("/confirm"):
        if body.get("choice") == "always":
            STATE.setdefault("public_rules", []).append({
                "id": "allow-1",
                "description": "Public write without Presidio",
                "decision": "allow",
                "scope": "global",
            })
        return web.json_response({"ok": body.get("choice") != "cancel"})
    if request.path.endswith("/scope"):
        for row in STATE.get("public_rules") or []:
            if row.get("id") == body.get("id"):
                row["scope"] = body.get("scope")
        return web.json_response({"ok": True})
    return web.json_response({"ok": True})


def _boot_export_env() -> None:
    """Keep e2e audit, policy, and destination rules out of the user profile."""
    os.environ.setdefault("SWITCHBAY_STATE_DIR", "/tmp/switchbay-e2e-state")
    os.environ.setdefault("XDG_CONFIG_HOME", "/tmp/switchbay-e2e-config")
    os.environ.setdefault("SWITCHBAY_ADMIN_POLICY", "/tmp/switchbay-e2e-admin.json")
    path = pathlib.Path(os.environ["SWITCHBAY_ADMIN_POLICY"])
    path.write_text("{}\n", encoding="utf-8")


def _write_admin(data: dict[str, Any]) -> None:
    path = pathlib.Path(os.environ["SWITCHBAY_ADMIN_POLICY"])
    path.write_text(json.dumps(data) + "\n", encoding="utf-8")
    from switchbay import admin_policy
    admin_policy.reset_cache()


def _apply_session(label: str) -> None:
    from switchbay.federation import session_label
    workspace = pathlib.Path(STATE["workspace"])
    workspace.mkdir(parents=True, exist_ok=True)
    session_label.set_current("e2e", workspace)
    stored = label if label in ("public", "internal", "confidential", "restricted") else "public"
    data = session_label._load(workspace)
    data["e2e"] = stored
    data[session_label._ACTIVE] = "e2e"
    session_label._save(workspace, data)


def _write_slideshow(spec: dict[str, Any]) -> None:
    slug = str(spec.get("slug") or "demo")
    folder = pathlib.Path(STATE["workspace"]) / "slideshows" / slug
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index.html").write_text("<!doctype html><title>deck</title><p>slide</p>", encoding="utf-8")
    payload = {"title": spec.get("title") or slug, "slides": spec.get("slides") or []}
    (folder / "deck.json").write_text(json.dumps(payload), encoding="utf-8")


def _reset_export_files() -> None:
    from switchbay.federation import audit
    workspace = pathlib.Path(STATE["workspace"])
    path = audit._path(workspace)
    if path.is_file():
        path.unlink()
    rules = pathlib.Path(os.environ["XDG_CONFIG_HOME"]) / "switchbay" / "export-destination-rules.json"
    if rules.is_file():
        rules.unlink()
    STATE["label_calls"] = 0
    STATE["label_id"] = ""
    STATE["label_name"] = ""


async def handle_e2e_seed(request: web.Request) -> web.Response:
    body = await request.json()
    if isinstance(body, dict):
        for key in ("session_label", "show_reviews", "class_items", "exclusion_rules", "presidio_enabled", "show_slideshow"):
            if key in body:
                STATE[key] = body[key]
        if body.get("reset_exports"):
            _reset_export_files()
        if "admin" in body and isinstance(body["admin"], dict):
            _write_admin(body["admin"])
        if "session_label" in body:
            _apply_session(str(body.get("session_label") or "public"))
        if isinstance(body.get("slideshow"), dict):
            _write_slideshow(body["slideshow"])
            STATE["show_slideshow"] = True
        if "css_json_left" in body:
            STATE["css_json_left"] = int(body.get("css_json_left") or 0)
        if "css_poison_after_ok" in body:
            STATE["css_poison_after_ok"] = bool(body.get("css_poison_after_ok"))
        if "product_locked" in body:
            STATE["product_locked"] = bool(body.get("product_locked"))
        if body.get("reset_product"):
            STATE["wiki_sources"] = {
                "chat_history": False,
                "thread_artifacts": False,
                "github_pr_evidence": False,
            }
            STATE["wiki_github"] = {"repo": "", "pulls": True, "comments": True}
            STATE["thrusters"] = False
            STATE["product_id"] = "full"
            STATE["product_defs"] = {}
            STATE["product_created"] = {}
            STATE["product_locked"] = False
            STATE["product_scope"] = {WS_A: "global", WS_B: "workspace"}
            for key in list(_PRODUCTS):
                if key not in _PRESET_IDS:
                    _PRODUCTS.pop(key, None)
            for key, value in _SHIPPED_PRODUCTS.items():
                _PRODUCTS[key] = dict(value)
        if body.get("reset_workspace"):
            STATE["workspace"] = WS_A
            STATE["hydrating"] = False
            STATE["css_json_left"] = 0
            STATE["css_poison_after_ok"] = False
            STATE["hydrate_delay"] = {}
            STATE["graph_delay"] = {}
            STATE["rail_events_by_ws"] = {}
            STATE["rail_events_override"] = None
            await _broadcast(_hello())
        if isinstance(body.get("rail_events_by_ws"), dict):
            STATE["rail_events_by_ws"] = {
                str(path): list(rows) for path, rows in body["rail_events_by_ws"].items()
                if isinstance(rows, list)
            }
        if isinstance(body.get("rail_events"), list):
            by_ws = dict(STATE.get("rail_events_by_ws") or {})
            by_ws[str(STATE["workspace"])] = body["rail_events"]
            STATE["rail_events_by_ws"] = by_ws
        if isinstance(body.get("hydrate_delay"), dict):
            STATE["hydrate_delay"] = {
                str(k): float(v) for k, v in body["hydrate_delay"].items()
            }
        if isinstance(body.get("graph_delay"), dict):
            STATE["graph_delay"] = {
                str(k): float(v) for k, v in body["graph_delay"].items()
            }
        if isinstance(body.get("fail_switch"), list):
            STATE["fail_switch"] = {str(p) for p in body["fail_switch"]}
        if "emit_stale_hello" in body:
            STATE["emit_stale_hello"] = bool(body.get("emit_stale_hello"))
    return web.json_response({"ok": True, "e2e_mock": True})


async def handle_export_policy(_request: web.Request) -> web.Response:
    from switchbay import pdf_export
    return web.json_response(pdf_export.policy_view())


async def handle_e2e_audit(_request: web.Request) -> web.Response:
    from switchbay.federation import audit
    return web.json_response({"rows": audit.read(pathlib.Path(STATE["workspace"]))})


async def handle_e2e_label(request: web.Request) -> web.Response:
    data = await request.read()
    STATE["label_calls"] = int(STATE.get("label_calls") or 0) + 1
    STATE["label_name"] = request.headers.get("X-Switchbay-Label") or ""
    STATE["label_id"] = request.headers.get("X-Switchbay-Label-Id") or ""
    if STATE.get("label_fail"):
        return web.Response(status=503, text="down")
    return web.Response(body=data, content_type="application/pdf")


async def handle_e2e_label_status(_request: web.Request) -> web.Response:
    return web.json_response({
        "calls": int(STATE.get("label_calls") or 0),
        "label": STATE.get("label_name") or "",
        "label_id": STATE.get("label_id") or "",
    })


async def handle_slideshow_file(_request: web.Request) -> web.Response:
    return web.Response(text="<!doctype html><title>deck</title>", content_type="text/html")


async def handle_slideshow_pdf(request: web.Request) -> web.Response:
    """Real export rules on a blank PDF. The UI test does not launch Chromium to draw slides."""
    import io

    from pypdf import PdfWriter

    from switchbay import pdf_export
    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    workspace = pathlib.Path(STATE["workspace"])
    decision = await asyncio.to_thread(
        pdf_export.prepare, workspace, body if isinstance(body, dict) else {},
    )
    if decision["status"] != 200:
        return web.json_response(decision["body"], status=decision["status"])
    writer = PdfWriter()
    writer.add_blank_page(width=960, height=540)
    buf = io.BytesIO()
    writer.write(buf)
    outcome = await asyncio.to_thread(
        pdf_export.finish, workspace, decision["body"], buf.getvalue(),
    )
    return web.json_response(outcome["body"], status=outcome["status"])


def _gallery_ws() -> pathlib.Path:
    return pathlib.Path(STATE.get("gallery_ws") or GALLERY_WS)


def _init_gallery() -> None:
    """Real plot + extracted-figure workspace for the plots e2e."""
    from PIL import Image, ImageDraw

    from switchbay import plots

    ws = GALLERY_WS
    if ws.exists():
        shutil.rmtree(ws)
    assets = ws / "wiki" / "figures" / "_assets"
    assets.mkdir(parents=True)
    pages = ws / "wiki" / "figures"

    def _write_figure(
        stem: str,
        title: str,
        caption: str,
        axes: tuple[str, str],
        legend: tuple[str, ...],
        draw_image,
    ) -> None:
        image = Image.new("RGB", (800, 480), "#fbfcfe")
        draw = ImageDraw.Draw(image)
        draw.text((56, 20), title, fill="#1a1d22")
        draw_image(draw)
        image.save(assets / f"{stem}.png", format="PNG")
        axis_lines = "\n".join(f'  - "{label}"' for label in axes)
        legend_lines = "\n".join(f'  - "{label}"' for label in legend)
        (pages / f"{stem}.md").write_text(
            "---\n"
            f'title: "{title}"\n'
            "type: figure\n"
            "origin: extracted\n"
            f"asset: {stem}.png\n"
            "sources: [source-doc]\n"
            "axis_titles:\n"
            f"{axis_lines}\n"
            "legend:\n"
            f"{legend_lines}\n"
            "---\n\n"
            f"![[figures/_assets/{stem}.png]]\n\n"
            f"*{caption}*\n",
            encoding="utf-8",
        )

    def _glucose_bars(draw: ImageDraw.ImageDraw) -> None:
        draw.rectangle((48, 64, 752, 430), outline="#d5d9e0")
        for i, height in enumerate((120, 180, 150, 220, 160)):
            x = 90 + i * 70
            draw.rectangle((x, 400 - height, x + 40, 400), fill="#e17c05")

    def _floor_plan(draw: ImageDraw.ImageDraw) -> None:
        draw.rectangle((80, 70, 720, 420), outline="#1d6996", width=3)
        draw.line((400, 70, 400, 420), fill="#1d6996", width=2)
        draw.line((80, 250, 720, 250), fill="#1d6996", width=2)
        draw.ellipse((180, 140, 210, 170), fill="#cc503e")
        draw.ellipse((520, 300, 550, 330), fill="#0f8554")

    _write_figure(
        "glucose",
        "Glucose curve",
        "Plasma glucose after the meal.",
        ("Time", "Concentration"),
        ("control", "treated"),
        _glucose_bars,
    )
    _write_figure(
        "site-plan",
        "Site plan",
        "Camera positions on the floor.",
        ("East-west", "North-south"),
        ("Lobby", "Loading dock"),
        _floor_plan,
    )
    plots.save_plot(
        ws,
        name="Revenue by region",
        spec={
            "title": "Revenue by region",
            "description": "Quarterly revenue split by region.",
            "mark": "bar",
            "data": {"values": [
                {"quarter": "Q1", "region": "North", "revenue": 10},
                {"quarter": "Q1", "region": "South", "revenue": 7},
                {"quarter": "Q2", "region": "North", "revenue": 12},
                {"quarter": "Q2", "region": "South", "revenue": 9},
            ]},
            "encoding": {
                "x": {"field": "quarter", "type": "ordinal", "title": "Quarter"},
                "y": {"field": "revenue", "type": "quantitative", "axis": {"title": "Revenue"}},
                "color": {"field": "region", "type": "nominal", "legend": {"title": "Region"}},
            },
        },
        sources=["vault/sales.csv"],
    )
    # On disk without a figure page, so opening the Plot tab backfills it.
    cohort = {
        "id": "cohort-retention",
        "name": "Cohort retention",
        "spec": {
            "title": "Cohort retention",
            "description": "Share of each cohort still active.",
            "mark": "line",
            "data": {"values": [
                {"week": 1, "cohort": "Jan", "share": 0.8},
                {"week": 4, "cohort": "Jan", "share": 0.55},
                {"week": 1, "cohort": "Feb", "share": 0.78},
                {"week": 4, "cohort": "Feb", "share": 0.5},
            ]},
            "encoding": {
                "x": {"field": "week", "type": "quantitative", "title": "Weeks since signup"},
                "y": {"field": "share", "type": "quantitative", "title": "Share still active"},
                "color": {"field": "cohort", "type": "nominal", "legend": {"title": "Cohort"}},
            },
        },
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    plot_dir = ws / ".workbench" / "plots"
    plot_dir.mkdir(parents=True, exist_ok=True)
    (plot_dir / "cohort-retention.json").write_text(json.dumps(cohort), encoding="utf-8")
    STATE["gallery"] = True
    STATE["gallery_ws"] = str(ws)
    STATE["workspace"] = str(ws)


def _ensure_gallery() -> None:
    if os.environ.get("E2E_GALLERY") != "1":
        return
    if STATE.get("gallery"):
        return
    _init_gallery()


async def handle_gallery_plots(_request: web.Request) -> web.Response:
    if not STATE.get("gallery"):
        return web.json_response({"plots": [], "extracted": []})
    from switchbay import plot_gallery
    ws = _gallery_ws()
    plot_gallery.backfill_figure_docs(ws)
    return web.json_response(plot_gallery.gallery(ws))


async def handle_gallery_plot(request: web.Request) -> web.Response:
    if not STATE.get("gallery"):
        return web.json_response({"error": "not found"}, status=404)
    from switchbay import plots
    plot_id = request.query.get("id", "").strip()
    try:
        rec = plots.get_plot(_gallery_ws(), plot_id)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    if rec is None:
        return web.json_response({"error": "not found"}, status=404)
    return web.json_response({"plot": rec})


async def handle_gallery_figure(request: web.Request) -> web.Response:
    if not STATE.get("gallery"):
        return web.json_response({"error": "not found"}, status=404)
    from switchbay import plot_gallery
    plot_id = request.query.get("id", "").strip()
    doc = plot_gallery.figure_doc_for_plot(_gallery_ws(), plot_id)
    if doc is None:
        return web.json_response({"error": "not found"}, status=404)
    return web.json_response(doc)


async def handle_gallery_thumb(request: web.Request) -> web.Response:
    if not STATE.get("gallery"):
        return web.json_response({"error": "not found"}, status=404)
    from switchbay import plot_gallery
    plot_id = request.match_info.get("plot_id", "").strip()
    png = plot_gallery.thumbnail_bytes(_gallery_ws(), plot_id)
    if not png:
        return web.json_response({"error": "not found"}, status=404)
    return web.Response(body=png, content_type="image/png")


async def handle_gallery_library(request: web.Request) -> web.Response:
    if not STATE.get("gallery"):
        return web.json_response({})
    from switchbay import library
    if request.path.endswith("/search"):
        q = str(request.query.get("q") or "")
        return web.json_response({"q": q, "hits": library.search(_gallery_ws(), q)})
    return web.json_response(library.list_all(_gallery_ws()))


async def handle_gallery_figures(request: web.Request) -> web.Response:
    if not STATE.get("gallery"):
        return web.json_response({"error": "not found"}, status=404)
    rel = request.match_info.get("path", "").strip()
    ws = _gallery_ws()
    roots = [
        (ws / "wiki" / "figures" / "_assets").resolve(),
        (ws / "figures").resolve(),
        (ws / "wiki" / "figures").resolve(),
    ]
    for root in roots:
        if not root.is_dir():
            continue
        candidate = (root / rel).resolve()
        if root not in candidate.parents and candidate != root:
            continue
        if candidate.is_file():
            return web.FileResponse(candidate)
    return web.json_response({"error": "not found"}, status=404)


def build_app(dist: pathlib.Path) -> web.Application:
    _ensure_gallery()
    app = web.Application()
    app["dist"] = dist

    async def handle_index(_request: web.Request) -> web.StreamResponse:
        index = dist / "index.html"
        if not index.is_file():
            return web.Response(text="frontend dist missing", status=500)
        resp = web.FileResponse(index)
        resp.headers["Content-Security-Policy"] = (
            "frame-src 'self' https://benjsmith.github.io "
            "https://embed.diagrams.net http://127.0.0.1:* "
            "http://localhost:* http://[::1]:*; "
            "frame-ancestors 'none'"
        )
        return resp

    app.router.add_get("/api/health", handle_health)
    app.router.add_post("/api/e2e/seed", handle_e2e_seed)
    app.router.add_get("/api/e2e/audit", handle_e2e_audit)
    app.router.add_post("/api/e2e/label", handle_e2e_label)
    app.router.add_get("/api/e2e/label-status", handle_e2e_label_status)
    app.router.add_get("/api/exports/policy", handle_export_policy)
    app.router.add_post("/api/slideshows/pdf", handle_slideshow_pdf)
    app.router.add_get("/api/slideshows/{slug}/index.html", handle_slideshow_file)
    app.router.add_get("/api/session/label", handle_session_label)
    app.router.add_get("/api/exclusion-rules", handle_exclusion)
    app.router.add_put("/api/exclusion-rules", handle_exclusion)
    app.router.add_get("/api/classification/queue", handle_class_queue)
    app.router.add_post("/api/classification/decide", handle_class_decide)
    app.router.add_get("/api/public-write", handle_public_write)
    app.router.add_post("/api/public-write/presidio", handle_public_write)
    app.router.add_post("/api/public-write/confirm", handle_public_write)
    app.router.add_post("/api/public-write/scope", handle_public_write)
    app.router.add_get("/api/plots", handle_gallery_plots)
    app.router.add_get("/api/plots/{plot_id}/thumb", handle_gallery_thumb)
    app.router.add_get("/api/plot/figure", handle_gallery_figure)
    app.router.add_get("/api/plot", handle_gallery_plot)
    app.router.add_get("/api/library/search", handle_gallery_library)
    app.router.add_get("/api/library", handle_gallery_library)
    app.router.add_get("/figures/{path:.*}", handle_gallery_figures)
    app.router.add_get("/api/comms/review", handle_comms_get)
    app.router.add_post("/api/comms/review", handle_comms_post)
    app.router.add_post("/api/comms/review/open", handle_comms_open)
    app.router.add_get("/api/settings", handle_settings_get)
    app.router.add_post("/api/settings", handle_settings_post)
    app.router.add_get("/api/web-policy", handle_web_policy_get)
    app.router.add_post("/api/web-policy", handle_web_policy_post)
    app.router.add_get("/api/act-policy", handle_act_policy_get)
    app.router.add_post("/api/act-policy", handle_act_policy_post)
    app.router.add_get("/api/workspaces", handle_workspaces)
    app.router.add_post("/api/workspaces/switch", handle_workspaces_switch)
    app.router.add_get("/api/mode", handle_mode)
    app.router.add_get("/api/product", handle_product_get)
    app.router.add_post("/api/product/select", handle_product_select)
    app.router.add_post("/api/product/save", handle_product_save)
    app.router.add_post("/api/product/create", handle_product_create)
    app.router.add_post("/api/product/restore", handle_product_restore)
    app.router.add_post("/api/product/delete", handle_product_delete)
    app.router.add_post("/api/product/glyph", handle_product_glyph)
    app.router.add_get("/api/threads", handle_threads)
    app.router.add_get("/api/graph/data", handle_graph)
    app.router.add_post("/api/e2e/fail-save", handle_fail_save)
    app.router.add_post("/api/e2e/push", handle_push)
    app.router.add_post("/api/e2e/ce", handle_ce_mode)
    app.router.add_post("/api/permission/decide", handle_permission_decide)
    app.router.add_get("/api/permission/pending", handle_permission_pending)
    app.router.add_post("/api/e2e/pending-hold", handle_pending_hold)
    app.router.add_get("/api/e2e/permission-decisions", handle_permission_decisions)
    app.router.add_get("/embed/ce/data.json", handle_ce_data)
    app.router.add_get("/embed/ce/static/{name:.*}", handle_ce_static)
    app.router.add_get("/ws", handle_ws)
    app.router.add_route("GET", "/api/{tail:.*}", handle_json)
    app.router.add_route("POST", "/api/{tail:.*}", handle_json)
    app.router.add_route("PATCH", "/api/{tail:.*}", handle_json)
    app.router.add_get("/", handle_index)
    if dist.is_dir():
        app.router.add_static("/", dist, show_index=False)
    return app


def main() -> None:
    _boot_export_env()
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=41765)
    p.add_argument("--dist", required=True)
    args = p.parse_args()
    dist = pathlib.Path(args.dist)
    # Previous Playwright specs SIGTERM their mock and exit immediately.
    # On a loaded runner the old process can still hold the port for a
    # moment, so retry bind instead of failing the next spec.
    deadline = time.time() + 8
    while True:
        try:
            web.run_app(build_app(dist), host=args.host, port=args.port, print=None)
            return
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE or time.time() >= deadline:
                raise
            time.sleep(0.2)


if __name__ == "__main__":
    main()
