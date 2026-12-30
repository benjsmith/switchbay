"""A GET request changes nothing.

A link on another site can make a browser send a top-level GET to the
daemon with no CORS check, so no GET route may write a file, start a
process or agent, fetch from another host, or spend quota. These tests
walk the real route table: every GET route is on a reviewed list, each
one is called with a snapshot of the home directory taken before and
after, and the routes that used to do work now leave that work to a POST.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from switchbay import (
    cebridge,
    conversations,
    curation_history,
    daemon,
    llmgateway,
    model_cache,
    plot_gallery,
    sketches,
    slide_layouts,
    statedir,
    streams,
    updater,
)
from switchbay import kernel as sbk
from switchbay.httpapi import guard

# --- the reviewed list ----------------------------------------------------

# Kinds of reviewed GET route.
#   read    - looks something up and returns it.
#   probe   - read-only look at this machine or a loopback service: it may
#             start a read-only local query (ldconfig, ps) or call
#             127.0.0.1, never another host.
#   shell   - the single-page app and its static files.
#   proxy   - same-origin pass-through to a loopback skill daemon.
#   socket  - the WebSocket upgrade; a plain GET to it is refused.
#   oauth   - the provider's redirect back. It stays a GET because a
#             redirect is a GET; it only acts on a state value this daemon
#             issued, once, within its lifetime.
PROBES = {
    "/.well-known/agent-card.json",
    "/.well-known/agent.json",
    "/api/core-skills/status",
    "/api/llm/ladder",
    "/api/llm/providers",
    "/api/llm/reasoning-options",
    "/api/localllm/status",
    "/api/okstratr/harness",
    "/api/orchestration/models",
    "/api/wiki/health",
    "/api/wiki/health/current-state",
    "/api/wiki/health/page",
    "/api/workspaces/{ws}/wiki/health",
    "/api/workspaces/{ws}/wiki/health/current-state",
    "/api/workspaces/{ws}/wiki/health/page",
}
PROXIES = {
    "/embed/ce", "/embed/ce/", "/embed/ce/{tail}",
    "/embed/okstratr", "/embed/okstratr/", "/embed/okstratr/{tail}",
}
READ = {
    "/api/act-policy", "/api/action-buttons", "/api/admin-policy", "/api/agent_rules",
    "/api/analyses", "/api/analysis", "/api/analysis/by-slide",
    "/api/classification/queue", "/api/command_palettes", "/api/comms/review",
    "/api/copilot/login/status", "/api/curation/history", "/api/curator-profile",
    "/api/db/introspect", "/api/decisions/pending", "/api/decks",
    "/api/wiki-health", "/api/wiki-health/pending",
    "/embed/ce/api/wiki-health", "/embed/ce/api/wiki-health/pending",
    "/api/curate-usage", "/api/curate-cap/pending",
    "/api/decks/{slug}", "/api/decks/{slug}/{path}", "/api/desks", "/api/digest",
    "/api/duckdb/starters", "/api/easter/mars-hopper",
    "/api/easter/mars-hopper/{name}", "/api/easter/thrusters",
    "/api/exclusion-rules", "/api/exports/policy", "/api/file", "/api/file-routes",
    "/api/fs/inventory", "/api/fs/raw", "/api/fs/stat", "/api/graph/data",
    "/api/health", "/api/intro", "/api/library", "/api/library/search",
    "/api/llm/reasoning-policy", "/api/localllm/harness", "/api/mcp-servers",
    "/api/micro-edits/model", "/api/micro-edits/status", "/api/mode",
    "/api/orchestration/interrupted", "/api/orchestration/org",
    "/api/orchestration/policy", "/api/owid/search", "/api/packs",
    "/api/packs/registry", "/api/packs/{name}/files/{path}", "/api/page",
    "/api/pasteboard", "/api/pasteboard/image", "/api/pasteboard/slot",
    "/api/preview/errors", "/api/preview/logs", "/api/preview/servers",
    "/api/permission/allow", "/api/permission/pending", "/api/plot",
    "/api/product",
    "/api/plot/figure", "/api/plots", "/api/plots/{plot_id}/thumb",
    "/api/projects", "/api/projects/{name}", "/api/proposals/pending",
    "/api/public-write", "/api/rail/events", "/api/report-packages",
    "/api/report-packages/{slug}", "/api/report-packages/{slug}/{path}",
    "/api/report/{report_id}", "/api/runs/active", "/api/schedules",
    "/api/session/label", "/api/settings", "/api/share/preview", "/api/sheet",
    "/api/sheet/focus", "/api/shell/detect", "/api/sketch", "/api/sketches",
    "/api/skill", "/api/skills", "/api/slideshows", "/api/slideshows/{slug}",
    "/api/slideshows/{slug}/{path}", "/api/sources", "/api/streams",
    "/api/threads", "/api/threads/history", "/api/threads/{thread_id}/share",
    "/api/threads/{thread_id}/share/attachments/{blob_id}",
    "/api/threads/{thread_id}/share/audit",
    "/api/thread-sync/status",
    "/api/tabs/custom",
    "/api/tools", "/api/tree", "/api/ui/focus", "/api/user-tabs",
    "/api/prompts", "/api/prompts/expand", "/api/prompts/file",
    "/api/verbs", "/api/voice/models", "/api/walkthrough/status", "/api/watch-folders",
    "/api/web-policy", "/api/worksheets", "/api/worksheets/snapshot",
    "/api/workspaces", "/api/workspaces/overview", "/api/workspaces/project-kg",
    "/api/workspaces/home",
    "/api/workspaces/wiki/sources",
    "/api/workspaces/merge/status",
    "/api/workspaces/split/status", "/figures/{path}",
}
REVIEWED: dict[str, str] = {
    **{p: "read" for p in READ},
    **{p: "probe" for p in PROBES},
    **{p: "proxy" for p in PROXIES},
    "/ws": "socket",
    "/ws/voice": "socket",
    "/{tail}": "shell",
    "/api/streams/oauth/callback": "oauth",
}

# Routes that used to answer a GET and change something or reach another
# host. Each is a POST now.
MOVED_TO_POST = (
    "/api/update/check",
    "/api/versions",
    "/api/local-models/search",
    "/api/local-models/verify",
    "/api/share/status",
    "/api/streams/{account_id}/login",
)

FILL = {
    "/api/decks/{slug}/{path}": "/api/decks/demo/index.html",
    "/api/slideshows/{slug}/{path}": "/api/slideshows/demo/index.html",
    "/api/report-packages/{slug}/{path}": "/api/report-packages/demo/index.html",
    "/api/packs/{name}/files/{path}": "/api/packs/x/files/a.js",
    "/api/plots/{plot_id}/thumb": "/api/plots/cohort/thumb",
    "/figures/{path}": "/figures/box1.png",
}
QUERY = {
    "/api/file": "path=notes.md",
    "/api/prompts/expand": "section=help&name=sharing",
    "/api/page": "path=notes/a.md",
    "/api/fs/raw": "path=notes.md",
    "/api/fs/stat": "path=notes.md",
    "/api/db/introspect": "path=data/x.csv",
    "/api/sketch": "id=box1",
    "/api/sheet": "path=data/x.csv",
    "/api/owid/search": "q=gdp",
    "/api/library/search": "q=cohort",
    "/api/plot": "id=cohort",
    "/api/plot/figure": "id=cohort",
    "/api/shell/detect": "text=ls",
    "/api/wiki/health/page": "page=preview.md",
    "/api/workspaces/{ws}/wiki/health/page": "page=preview.md",
}


def _url(template: str) -> str:
    path = FILL.get(template)
    if path is None:
        path = template
        for key in ("slug", "name", "report_id", "tail", "path", "account_id"):
            path = path.replace("{" + key + "}", "demo")
        path = path.replace("{ws}", "ws")
    query = QUERY.get(template)
    return f"{path}?{query}" if query else path


def _get_routes(app) -> set[str]:
    return {
        r.resource.canonical for r in app.router.routes() if r.method == "GET"
    }


# --- fixtures -------------------------------------------------------------

PLOT_RAW = {
    "id": "cohort",
    "name": "Cohort retention",
    "spec": {
        "title": "Cohort retention",
        "mark": "line",
        "data": {"values": [{"week": 1, "share": 0.8}]},
        "encoding": {
            "x": {"field": "week", "type": "quantitative"},
            "y": {"field": "share", "type": "quantitative"},
        },
    },
    "created_at": 1,
    "updated_at": 1,
}
SCENE = {
    "type": "excalidraw",
    "version": 2,
    "elements": [{
        "id": "a", "type": "rectangle", "x": 0, "y": 0, "width": 60,
        "height": 40, "angle": 0, "strokeColor": "#000000",
        "backgroundColor": "transparent", "fillStyle": "solid",
        "strokeWidth": 1, "strokeStyle": "solid", "roughness": 0,
        "opacity": 100, "groupIds": [], "isDeleted": False, "seed": 1,
        "version": 1, "versionNonce": 1, "updated": 1,
    }],
    "appState": {},
    "files": {},
}


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    h = tmp_path / "home"
    (h / ".config").mkdir(parents=True)
    for key, value in {
        "HOME": h,
        "USERPROFILE": h,
        "XDG_CONFIG_HOME": h / ".config",
        "XDG_DATA_HOME": h / ".local" / "share",
        "XDG_CACHE_HOME": h / ".cache",
        "XDG_STATE_HOME": h / ".local" / "state",
        "LOCALAPPDATA": h / "AppData" / "Local",
        "APPDATA": h / "AppData" / "Roaming",
        "MPLCONFIGDIR": tmp_path / "outside" / "mpl",
    }.items():
        monkeypatch.setenv(key, str(value))
    return h


@pytest.fixture
def workspace(home: Path) -> Path:
    ws = home / "ws"
    (ws / "wiki" / "notes").mkdir(parents=True)
    (ws / "wiki" / "figures" / "_assets").mkdir(parents=True)
    (ws / "wiki" / "notes" / "a.md").write_text("---\ntitle: A\ntype: note\n---\n\nHi [[b]].\n")
    (ws / "wiki" / "notes" / "b.md").write_text("---\ntitle: B\ntype: note\n---\n\nBye.\n")
    (ws / "notes.md").write_text("hello\n")
    (ws / "data").mkdir()
    (ws / "data" / "x.csv").write_text("a,b\n1,2\n")
    (ws / "slideshows" / "demo").mkdir(parents=True)
    (ws / "slideshows" / "demo" / "index.html").write_text("<p>deck</p>")
    (ws / "reports" / "demo").mkdir(parents=True)
    (ws / "reports" / "demo" / "index.html").write_text("<p>report</p>")
    plots_dir = ws / ".workbench" / "plots"
    plots_dir.mkdir(parents=True)
    (plots_dir / "cohort.json").write_text(json.dumps(PLOT_RAW), encoding="utf-8")
    sketches.save_sketch(ws, name="Box", kind="excalidraw", sketch_id="box1", data=SCENE)
    # Saving exports a picture; take it away, as for a sketch whose
    # canonical export has not run yet.
    (ws / "wiki" / "figures" / "_assets" / "box1.png").unlink()
    # The daemon opens the rail-history database when it starts, before it
    # serves a request. A request test skips the startup hooks, so do it here.
    with conversations._connect(ws):
        pass
    return ws


def _app(workspace: Path):
    app = daemon.build_app(workspace)
    app.on_startup.clear()
    return app


@pytest.fixture
async def client(workspace: Path):
    app = _app(workspace)
    async with TestServer(app) as server:
        async with TestClient(server) as c:
            yield c


@pytest.fixture
def effects(monkeypatch, client):
    """Record every process start and every connection to another host."""
    seen: dict[str, list[str]] = {"processes": [], "hosts": []}
    port = client.server.port

    def popen(self, args, *a, **k):
        seen["processes"].append(str(args))
        raise FileNotFoundError("blocked by test")

    async def no_exec(*args, **k):
        seen["processes"].append(" ".join(map(str, args)))
        raise FileNotFoundError("blocked by test")

    def urlopen(req, *a, **k):
        url = req if isinstance(req, str) else req.full_url
        seen["hosts"].append(urllib.parse.urlsplit(url).hostname or "")
        raise urllib.error.URLError("blocked by test")

    real_request = aiohttp.ClientSession._request

    async def request(self, method, url, **k):
        parts = urllib.parse.urlsplit(str(url))
        if parts.hostname == "127.0.0.1" and parts.port == port:
            return await real_request(self, method, url, **k)
        seen["hosts"].append(parts.hostname or "")
        raise aiohttp.ClientConnectionError("blocked by test")

    def connect(address, *a, **k):
        seen["hosts"].append(str(address[0]))
        raise OSError("blocked by test")

    monkeypatch.setattr(subprocess.Popen, "__init__", popen)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_exec)
    monkeypatch.setattr(asyncio, "create_subprocess_shell", no_exec)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(aiohttp.ClientSession, "_request", request)
    monkeypatch.setattr(socket, "create_connection", connect)
    return seen


_SKIP_PARTS = {"__pycache__", "matplotlib", "fontconfig"}


def _snapshot(root: Path) -> dict[str, tuple[str, int, int]]:
    out: dict[str, tuple[str, int, int]] = {}
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIP_PARTS]
        for name in [*dirs, *files]:
            p = Path(dirpath) / name
            try:
                st = p.lstat()
            except OSError:
                continue
            kind = "dir" if p.is_dir() and not p.is_symlink() else "file"
            out[str(p.relative_to(root))] = (
                kind, st.st_size if kind == "file" else 0, st.st_mtime_ns,
            )
    return out


LOOPBACK = {"127.0.0.1", "localhost", "::1"}

# --- every GET route is reviewed -----------------------------------------


def test_every_get_route_is_on_the_reviewed_list(workspace):
    """A new GET route fails here until someone reads its handler and adds
    it to the list above, in the kind that says what it may do."""
    app = _app(workspace)
    found = _get_routes(app)
    assert found - set(REVIEWED) == set(), "GET route not reviewed: add it, or make it a POST"
    assert set(REVIEWED) - found == set(), "reviewed route no longer exists: remove it"


def test_the_moved_routes_are_post_only(workspace):
    app = _app(workspace)
    methods: dict[str, set[str]] = {}
    for r in app.router.routes():
        methods.setdefault(r.resource.canonical, set()).add(r.method)
    for path in MOVED_TO_POST:
        assert "POST" in methods[path], path
        assert "GET" not in methods[path], path


async def test_a_get_no_longer_starts_a_moved_route(client, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(updater, "check", lambda *a, **k: calls.append("check") or {})
    monkeypatch.setattr(updater, "installed_components", lambda *a, **k: calls.append("versions") or [])
    for path in ("/api/update/check", "/api/versions", "/api/local-models/search", "/api/share/status"):
        resp = await client.get(path)
        assert resp.status != 200, path
    assert calls == []


@pytest.mark.parametrize(
    "path", sorted(p for p in REVIEWED if REVIEWED[p] != "socket"),
    ids=sorted(p for p in REVIEWED if REVIEWED[p] != "socket"),
)
async def test_a_get_changes_nothing(path, client, workspace, home, effects):
    kind = REVIEWED[path]
    before = _snapshot(home)
    resp = await client.get(
        _url(path),
        headers={"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"},
    )
    await resp.read()
    # Let any task the handler started run to completion.
    for _ in range(3):
        await asyncio.sleep(0)
    pending = [
        t for t in asyncio.all_tasks()
        if t is not asyncio.current_task() and not t.done()
        and getattr(t.get_coro(), "__qualname__", "").startswith(("_pull", "_enrich", "_refresh", "_rebuild"))
    ]
    assert pending == []
    assert resp.status != 500, path
    after = _snapshot(home)
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    assert changed == [], f"GET {path} changed {changed}"
    assert set(effects["hosts"]) <= LOOPBACK, effects["hosts"]
    if kind not in ("probe", "proxy"):
        assert effects["processes"] == [], effects["processes"]


# --- what a link on another site can reach -------------------------------

# The shell, the OAuth redirect back, and the public discovery documents.
NAVIGABLE = {
    "/{tail}", "/api/streams/oauth/callback",
    "/.well-known/agent-card.json", "/.well-known/agent.json",
}


@pytest.mark.parametrize("path", sorted(REVIEWED), ids=sorted(REVIEWED))
async def test_a_navigation_from_another_site_reaches_only_the_shell_the_callback_and_discovery(path, client):
    nav = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
    resp = await client.get(_url(path), headers=nav)
    if path in NAVIGABLE:
        assert resp.status != 403, path
    else:
        assert resp.status == 403, path
    head = await client.head(_url(path), headers=nav)
    assert (head.status == 403) == (path not in NAVIGABLE) or path == "/ws", path


@pytest.mark.parametrize("path", sorted(REVIEWED), ids=sorted(REVIEWED))
async def test_a_sandboxed_page_and_a_foreign_origin_cannot_send_a_get(path, client):
    for headers in (
        {"Origin": "null"},
        {"Origin": "https://evil.example"},
        {"Host": "evil.example"},
        {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"},
    ):
        resp = await client.get(_url(path), headers=headers)
        assert resp.status == 403, (path, headers)


@pytest.mark.parametrize("path", [
    "/", "/index.html", "/assets/app.js", "/api/streams/oauth/callback",
    "/.well-known/agent.json",
])
def test_pages_another_site_may_open(path):
    assert guard._navigable_from_other_site(path)


@pytest.mark.parametrize("path", [
    "/api/tree", "/api/health", "/api/page", "/embed/ce", "/embed/ce/x",
    "/embed/okstratr/", "/ws", "/figures/a.png", "/api/streams/oauth/callbacks",
])
def test_routes_another_site_may_not_open(path):
    assert not guard._navigable_from_other_site(path)


# --- the WebSocket upgrade ------------------------------------------------


async def test_a_plain_get_to_the_socket_starts_nothing(client):
    app = client.server.app
    resp = await client.get("/ws", headers={"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"})
    assert resp.status == 400
    assert len(app["ws_clients"]) == 0


async def test_the_socket_refuses_a_navigation_a_sandboxed_page_and_another_site(client):
    app = client.server.app
    for headers in (
        {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"},
        {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "websocket", "Origin": "https://evil.example"},
        {"Origin": "null"},
    ):
        resp = await client.get("/ws", headers=headers)
        assert resp.status == 403, headers
        assert len(app["ws_clients"]) == 0


async def test_the_socket_upgrade_itself_only_greets_the_client(client, workspace, home):
    before = _snapshot(home)
    ws = await client.ws_connect("/ws", headers={"Origin": "http://127.0.0.1"})
    hello = await ws.receive_json()
    await ws.close()
    assert hello  # the greeting
    assert _snapshot(home) == before


# --- the OAuth redirect back ---------------------------------------------


@pytest.fixture
def token_writes(monkeypatch):
    stored: list[Any] = []
    monkeypatch.setattr(streams, "_store_tokens", lambda *a, **k: stored.append(a))
    monkeypatch.setattr(streams, "update_account", lambda *a, **k: stored.append(a))
    streams._PENDING_AUTH.clear()
    yield stored
    streams._PENDING_AUTH.clear()


async def test_the_callback_ignores_a_state_this_daemon_never_issued(client, token_writes):
    resp = await client.get("/api/streams/oauth/callback", params={"state": "forged", "code": "c"})
    assert "expired or unknown" in await resp.text()
    assert token_writes == []


async def test_the_callback_needs_both_state_and_code(client, token_writes):
    streams._PENDING_AUTH["s"] = {"account_id": "a", "verifier": "v", "exp": time.time() + 60}
    for params in ({"state": "s"}, {"code": "c"}, {}):
        resp = await client.get("/api/streams/oauth/callback", params=params)
        assert "missing state/code" in await resp.text()
    assert "s" in streams._PENDING_AUTH
    assert token_writes == []


async def test_a_state_works_once(client, token_writes):
    streams._PENDING_AUTH["once"] = {"account_id": "gone", "verifier": "v", "exp": time.time() + 60}
    first = await client.get("/api/streams/oauth/callback", params={"state": "once", "code": "c"})
    assert "removed mid-login" in await first.text()
    second = await client.get("/api/streams/oauth/callback", params={"state": "once", "code": "c"})
    assert "expired or unknown" in await second.text()
    assert token_writes == []


async def test_an_expired_state_is_refused(client, token_writes):
    streams._PENDING_AUTH["old"] = {"account_id": "gone", "verifier": "v", "exp": time.time() - 1}
    resp = await client.get("/api/streams/oauth/callback", params={"state": "old", "code": "c"})
    assert "expired or unknown" in await resp.text()
    assert token_writes == []


# --- each route that used to act on a GET --------------------------------


def _graph_stubs(monkeypatch, *, cached):
    calls: list[str] = []

    async def build(workspace):
        calls.append("build")
        return {"nodes": [], "edges": [], "pages": {}}

    async def enrich(app, key):
        calls.append("enrich")

    async def refresh(app, key):
        calls.append("rebuild")

    async def warm(workspace):
        calls.append("history")

    monkeypatch.setattr(cebridge, "build", build)
    monkeypatch.setattr(cebridge, "read_cached", lambda ws, enrich=False: cached)
    monkeypatch.setattr(daemon, "_enrich_graph_cache", enrich)
    monkeypatch.setattr(daemon, "_refresh_graph_cache", refresh)
    monkeypatch.setattr(daemon, "_warm_curation_history", warm)
    return calls


async def test_reading_the_graph_never_builds_it(client, monkeypatch):
    calls = _graph_stubs(monkeypatch, cached=None)
    resp = await client.get("/api/graph/data")
    assert resp.status == 404
    assert (await resp.json())["needs_build"] is True
    await asyncio.sleep(0)
    assert calls == []


async def test_reading_a_cached_graph_starts_no_rebuild(client, monkeypatch):
    calls = _graph_stubs(monkeypatch, cached={"nodes": [{"id": "a"}], "edges": [], "pages": {}})
    for _ in range(2):
        resp = await client.get("/api/graph/data")
        assert resp.status == 200
    await asyncio.sleep(0)
    assert calls == []


async def test_a_graph_that_was_never_built_is_built_by_the_post(client, monkeypatch):
    calls = _graph_stubs(monkeypatch, cached=None)
    resp = await client.post("/api/graph/refresh")
    assert resp.status == 200
    assert "build" in calls


async def test_the_post_revalidates_a_graph_read_from_disk_once(client, monkeypatch):
    calls = _graph_stubs(monkeypatch, cached={"nodes": [], "edges": [], "pages": {}})
    assert (await client.get("/api/graph/data")).status == 200
    for _ in range(2):
        resp = await client.post("/api/graph/refresh")
        assert resp.status == 202
        for _ in range(3):
            await asyncio.sleep(0)
    assert calls.count("rebuild") == 1
    assert "build" not in calls


async def test_the_graph_route_refuses_a_workspace_outside_home(client, tmp_path, monkeypatch):
    calls = _graph_stubs(monkeypatch, cached=None)
    outside = tmp_path / "outside"
    outside.mkdir()
    assert (await client.get("/api/graph/data", params={"workspace": str(outside)})).status == 400
    assert (await client.post("/api/graph/refresh", params={"workspace": str(outside)})).status == 400
    assert calls == []


async def test_the_curation_history_is_read_not_built(client, workspace, monkeypatch):
    async def build(*a, **k):
        raise AssertionError("a GET built the curation history")

    monkeypatch.setattr(curation_history, "build_history", build)
    cache = curation_history.cache_path(workspace)
    resp = await client.get("/api/curation/history")
    assert (await resp.json())["source"] == "missing"
    assert not cache.exists()
    cache.parent.mkdir(parents=True, exist_ok=True)
    old = {"version": curation_history.SCHEMA_VERSION, "events": [{"t": 1}], "generated_at": 0, "duration": 5.0}
    cache.write_text(json.dumps(old), encoding="utf-8")
    (workspace / "wiki" / "notes" / "a.md").write_text("newer")
    resp = await client.get("/api/curation/history")
    assert (await resp.json())["events"] == [{"t": 1}]
    assert json.loads(cache.read_text(encoding="utf-8")) == old


@pytest.fixture
def spy_tasks(monkeypatch):
    names: list[str] = []
    real = asyncio.create_task

    def create_task(coro, *a, **k):
        names.append(getattr(coro, "__qualname__", ""))
        return real(coro, *a, **k)

    monkeypatch.setattr(asyncio, "create_task", create_task)
    return names


@pytest.fixture
def external_checks(monkeypatch):
    seen: list[str] = []
    monkeypatch.setattr(daemon, "_check_external_edit", lambda app, rel: seen.append(rel))
    return seen


async def test_reading_a_file_or_page_records_nothing(client, external_checks, spy_tasks):
    assert (await client.get("/api/file", params={"path": "notes.md"})).status == 200
    assert (await client.get("/api/page", params={"path": "notes/a.md"})).status == 200
    assert external_checks == []


async def test_opening_a_file_in_the_editor_records_it(client, external_checks):
    post = client.post
    assert (await post("/api/file/opened", json={"path": "notes/a.md", "kind": "page"})).status == 200
    assert (await post("/api/file/opened", json={"path": "wiki/notes/a.md", "kind": "page"})).status == 200
    assert (await post("/api/file/opened", json={"path": "notes.md", "kind": "file"})).status == 200
    assert external_checks == ["wiki/notes/a.md", "wiki/notes/a.md", "notes.md"]
    assert (await post("/api/file/opened", json={"path": "../outside.md", "kind": "file"})).status == 400
    assert (await post("/api/file/opened", json={"path": "missing.md", "kind": "file"})).status == 404
    assert (await post("/api/file/opened", json={"kind": "file"})).status == 400
    assert external_checks == ["wiki/notes/a.md", "wiki/notes/a.md", "notes.md"]


@pytest.fixture
def cloud_placeholder(monkeypatch):
    """Every file looks like a cloud-sync placeholder; reading one is
    what starts the download, so count the reads."""
    reads: list[Path] = []
    done = threading.Event()
    real = Path.read_bytes

    def read_bytes(self):
        reads.append(self)
        done.set()
        return real(self)

    monkeypatch.setattr(statedir, "is_dataless", lambda p: True)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    return reads, done


async def test_reading_a_placeholder_does_not_download_it(client, cloud_placeholder, spy_tasks):
    reads, _done = cloud_placeholder
    for url in ("/api/file?path=notes.md", "/api/page?path=notes/a.md"):
        resp = await client.get(url)
        assert resp.status == 202
        assert (await resp.json())["syncing"] is True
    assert not any(name.endswith("_pull") for name in spy_tasks)
    assert reads == []


async def test_the_download_starts_on_the_post(client, cloud_placeholder):
    reads, done = cloud_placeholder
    resp = await client.post("/api/file/hydrate", json={"path": "notes.md", "kind": "file"})
    assert resp.status == 202
    assert await asyncio.to_thread(done.wait, 10)
    assert [p.name for p in reads] == ["notes.md"]


async def test_a_sketch_picture_is_rendered_not_written(client, workspace, home, monkeypatch):
    calls: list[int] = []
    real = slide_layouts.rasterize_scene_png

    def raster(scene):
        calls.append(1)
        return real(scene)

    monkeypatch.setattr(slide_layouts, "rasterize_scene_png", raster)
    before = _snapshot(home)
    first = await client.get("/figures/box1.png")
    assert first.status == 200
    assert first.headers["Content-Type"] == "image/png"
    body = await first.read()
    assert body.startswith(b"\x89PNG")
    second = await client.get("/figures/box1.png")
    assert await second.read() == body
    assert calls == [1]
    assert _snapshot(home) == before
    assert not (workspace / "wiki" / "figures" / "_assets" / "box1.png").exists()


async def test_a_plot_thumbnail_is_rendered_not_written(client, workspace, home, monkeypatch):
    from PIL import Image
    import io

    calls: list[int] = []

    def render(plot, *, width, height):
        calls.append(1)
        buf = io.BytesIO()
        Image.new("RGB", (width // 4, height // 4), "#336699").save(buf, format="PNG")
        return buf.getvalue()

    monkeypatch.setattr(plot_gallery, "render_chart_png", render)
    before = _snapshot(home)
    for _ in range(2):
        resp = await client.get("/api/plots/cohort/thumb")
        assert resp.status == 200
        assert (await resp.read()).startswith(b"\x89PNG")
    assert calls == [1]
    assert _snapshot(home) == before


async def test_listing_plots_writes_no_figure_page(client, workspace, home):
    before = _snapshot(home)
    for url in ("/api/plots", "/api/library", "/api/library/search?q=cohort"):
        assert (await client.get(url)).status == 200
    assert _snapshot(home) == before
    assert list((workspace / "wiki" / "figures").glob("*.md")) == []


async def test_the_figure_pages_are_written_by_the_post(client, workspace):
    resp = await client.post("/api/plots/backfill")
    assert resp.status == 200
    assert (await resp.json())["created"] == ["cohort"]
    assert len(list((workspace / "wiki" / "figures").glob("*.md"))) == 1
    again = await client.post("/api/plots/backfill")
    assert (await again.json())["created"] == []


async def test_listing_providers_fetches_no_model_list(client, monkeypatch):
    async def refresh(pid):
        raise AssertionError("a GET refreshed a model list")

    def kick(pid):
        raise AssertionError("a GET started a background refresh")

    monkeypatch.setattr(model_cache, "get_cached", lambda pid: ([], False))
    monkeypatch.setattr(model_cache, "refresh", refresh)
    monkeypatch.setattr(model_cache, "kick_background_refresh", kick)
    resp = await client.get("/api/llm/providers")
    assert resp.status == 200
    assert all(p["models_fresh"] is False for p in (await resp.json())["providers"])


async def test_the_post_refreshes_stale_lists_of_providers_with_a_key(client, monkeypatch):
    seen: list[str] = []

    async def refresh(pid):
        seen.append(pid)

    monkeypatch.setattr(
        llmgateway, "list_providers",
        lambda: [{"id": "a", "has_key": True}, {"id": "b", "has_key": False}, {"id": "c", "has_key": True}],
    )
    monkeypatch.setattr(model_cache, "get_cached", lambda pid: ([], pid == "c"))
    monkeypatch.setattr(model_cache, "refresh", refresh)
    resp = await client.post("/api/llm/providers/refresh")
    assert resp.status == 200
    assert seen == ["a"]
    assert (await resp.json())["refreshed"] == ["a"]


async def test_reading_the_harness_does_not_create_its_file(client, home):
    path = Path((await (await client.get("/api/localllm/harness")).json())["path"])
    assert not path.exists()
    body = await (await client.get("/api/localllm/harness")).json()
    assert body["text"]
    assert not path.exists()


async def test_listing_desks_reports_the_real_state_without_saving_it(client, workspace):
    app = client.server.app
    sbk.seat(workspace, sbk.DESK_CURATE, chief_provider="p", chief_model="m", run_id="r1", org=[])
    assert sbk.get(workspace, sbk.DESK_CURATE).state == sbk.STATE_WORKING
    body = await (await client.get("/api/desks")).json()
    assert [d["state"] for d in body["desks"]] == [sbk.STATE_QUIET]
    assert sbk.get(workspace, sbk.DESK_CURATE).state == sbk.STATE_WORKING

    sbk.quiet(workspace, sbk.DESK_CURATE, keep_run=True)
    app["runs"] = {"r1": {"status": next(iter(daemon._ORCH_BUSY_STATUSES)), "workspace": str(workspace)}}
    body = await (await client.get("/api/desks")).json()
    assert [d["state"] for d in body["desks"]] == [sbk.STATE_WORKING]
    assert sbk.get(workspace, sbk.DESK_CURATE).state == sbk.STATE_QUIET
