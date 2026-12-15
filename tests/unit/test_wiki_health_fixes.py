"""Fixes from the wiki health live test: the curate cap, the curator model,
the wiki commit scope, copied workspace config and a few small ones."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import switchbay.daemon as daemon
from switchbay import app_settings, ce_host, ce_wave, curate_usage, modestore


# curate usage: counted when dispatched ------------------------------


def test_start_run_counts_at_once_and_cancel_gives_it_back():
    assert curate_usage.runs_today() == 0
    first = curate_usage.start_run("/a", source="health")
    assert curate_usage.runs_today() == 1
    second = curate_usage.start_run("/b")
    assert curate_usage.runs_today() == 2
    assert curate_usage.cancel_run(first) is True
    assert curate_usage.runs_today() == 1
    assert curate_usage.cancel_run(first) is False   # already gone
    assert curate_usage.cancel_run(second) is True
    assert curate_usage.runs_today() == 0


async def test_a_running_curate_is_already_in_the_count(tmp_path, monkeypatch):
    from switchbay import kernel as sbk
    from switchbay.httpapi import desk_runtime
    seen: list[int] = []

    async def fake_dispatch(*_a, **_k):
        seen.append(curate_usage.runs_today())   # the run is still going
        return "run-1"

    async def fake_extra(*_a, **_k):
        return ""

    monkeypatch.setattr(daemon, "_dispatch_auto", fake_dispatch)
    monkeypatch.setattr(desk_runtime, "_curate_extra_system", fake_extra)
    monkeypatch.setattr(daemon, "_ce_action_provider", lambda ws: (None, None))
    monkeypatch.setattr(sbk, "get", lambda ws, d: SimpleNamespace(state=sbk.STATE_WORKING))
    assert await desk_runtime._run_curate_desk({}, "", workspace=tmp_path) == "run-1"
    assert seen == [1]
    assert curate_usage.runs_today() == 1


async def test_a_curate_that_does_not_start_is_not_counted(tmp_path, monkeypatch):
    from switchbay import kernel as sbk
    from switchbay.httpapi import desk_runtime

    async def no_start(*_a, **_k):
        return None

    async def fake_extra(*_a, **_k):
        return ""

    monkeypatch.setattr(daemon, "_dispatch_auto", no_start)
    monkeypatch.setattr(desk_runtime, "_curate_extra_system", fake_extra)
    monkeypatch.setattr(daemon, "_ce_action_provider", lambda ws: (None, None))
    monkeypatch.setattr(sbk, "get", lambda ws, d: SimpleNamespace(state=sbk.STATE_WORKING))
    assert await desk_runtime._run_curate_desk({}, "", workspace=tmp_path) is None
    assert curate_usage.runs_today() == 0


@pytest.mark.parametrize("cap,used,prompts", [
    (None, 5, False),
    (1, 0, True),       # the only curate of the day
    (2, 0, False),
    (2, 1, True),       # the last one
    (3, 1, False),
    (3, 2, True),
    (4, 2, False),
    (4, 3, True),       # 80% of 4 is 3.2: the old rule asked only at 4 of 4
    (5, 3, False),
    (5, 4, True),
    (10, 7, False),
    (10, 8, True),
    (10, 9, True),
    (0, 0, True),
])
def test_prompt_comes_at_80_percent_or_on_the_last_curate(cap, used, prompts):
    assert curate_usage.needs_prompt(used, cap) is prompts


def test_small_caps_prompt_while_there_is_still_room():
    app_settings.set_curate_usage_cap(3)
    for _ in range(2):
        curate_usage.record_run("/a")
    view = curate_usage.prompt_view({"id": "x", "workspace": "/a"})
    assert curate_usage.needs_prompt(view["used_today"], view["cap"])
    assert view["keep_proceeds"] is True and view["remaining"] == 1


# the curator is the model the curate was routed to -------------------


async def test_curator_node_runs_on_the_routed_model_not_a_hired_worker(tmp_path, monkeypatch):
    from switchbay import kernel as sbk
    from switchbay.agents import orchestration
    from switchbay.llmgateway import base

    executed: list = []

    async def fake_execute(plan, **_kw):
        executed.append(plan)
        return SimpleNamespace(ok=True, cancelled=False, output="ok", results=[],
                               telemetry={"stop_reason": None}, error=None)

    async def noop(*_a, **_k):
        return None

    class Prov:
        ID = "grok_build"
        LABEL = "Grok Build"
        DEFAULT_MODEL = "grok-4.7"
        PROVIDER = {"id": "grok_build", "default_model": "grok-4.7", "category": "subscription"}

        def has_key(self):
            return True

        async def chat_stream(self, req):
            yield base.TextChunk(text="ok")
            yield base.DoneChunk(stop_reason="end_turn")

    # The hire logic would pick a different model for a worker.
    monkeypatch.setattr(sbk, "decide_hire", lambda *a, **k: sbk.HireDecision(
        True, "desk prior", provider="grok_build", model="grok-4.6", harness="rail",
        package_id=sbk.CURATOR_ID))
    monkeypatch.setattr(orchestration, "execute", fake_execute)
    monkeypatch.setattr(daemon, "_chat_notice", noop)
    monkeypatch.setattr(daemon, "_broadcast", noop)
    monkeypatch.setattr(daemon, "_append_event", lambda *a, **k: None)
    monkeypatch.setattr(daemon, "_remember_run_workspace", lambda *a, **k: None)
    monkeypatch.setattr(daemon, "_remember_run_thread", lambda *a, **k: None)
    monkeypatch.setattr(daemon, "_finish_desk", lambda *a, **k: None)
    monkeypatch.setattr(daemon, "_stream_parent_reply", noop)
    monkeypatch.setattr(daemon, "_effective_model", lambda *_a, **_k: "grok-4.7")
    monkeypatch.setattr("switchbay.conversations.new_thread", lambda *_a, **_k: "th")
    monkeypatch.setattr("switchbay.llmgateway.get", lambda *_a, **_k: Prov())
    monkeypatch.setattr(daemon, "_keyed_provider_count", lambda: 1)
    monkeypatch.setattr("switchbay.llmgateway.list_providers",
                        lambda: [{"id": "grok_build", "has_key": True, "category": "subscription"}])
    monkeypatch.setattr("switchbay.agents.fanout.append_to_rail_log", lambda *a, **k: None)
    monkeypatch.setattr("switchbay.agents.fanout.write_summary", lambda *a, **k: None)
    app = {"workspace": tmp_path, "runs": {}, "run_ws": {}, "ws_clients": set(),
           "thread_id": "th", "thread_kind": "structured-agent"}
    rid = await daemon._dispatch_auto(
        app, None, "Run a targeted curate.", workspace_override=tmp_path,
        provider_override="grok_build", model_override="grok-4.7",
        command="curate", task_kind="curation", constrained=False, lock_provider=False,
    )
    assert rid and executed
    curator = next(n for n in executed[0].nodes if n.role == "curator")
    assert (curator.provider, curator.model) == ("grok_build", "grok-4.7")
    assert app["run_outcomes"][rid] == {"ok": True, "cancelled": False, "error": None}


# the wiki commit leaves outside changes alone ------------------------


def _git(wiki: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(wiki), *args], check=True,
                          capture_output=True, text=True).stdout


@pytest.fixture
def wave_ws(tmp_path: Path):
    ws = tmp_path / "ws"
    wiki = ws / "wiki"
    wiki.mkdir(parents=True)
    for name in ("keep", "outside-edit", "outside-gone"):
        (wiki / f"{name}.md").write_text(f"# {name}\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(wiki), "init", "-q"], check=True)
    _git(wiki, "config", "user.name", "t")
    _git(wiki, "config", "user.email", "t@x")
    _git(wiki, "add", "-A")
    _git(wiki, "commit", "-qm", "base")
    return ws


def _outside_changes(wiki: Path) -> None:
    (wiki / "outside-gone.md").unlink()
    (wiki / "outside-edit.md").write_text("# edited elsewhere\n", encoding="utf-8")
    (wiki / "outside-new.md").write_text("# new elsewhere\n", encoding="utf-8")


def test_commit_takes_only_what_the_wave_wrote(wave_ws: Path):
    wiki = wave_ws / "wiki"
    _outside_changes(wiki)
    ce_wave.record_start(wave_ws)
    (wiki / "keep.md").write_text("# keep\nrepaired link\n", encoding="utf-8")
    (wiki / "wave-new.md").write_text("# wave\n", encoding="utf-8")
    out = ce_host.wiki_commit(wave_ws, {"message": "curate: repair"})
    assert out["ok"] and out["committed"] and out["left_uncommitted"] == 3
    assert sorted(_git(wiki, "show", "--name-only", "--format=", "HEAD").split()) == [
        "keep.md", "wave-new.md"]
    left = _git(wiki, "status", "--porcelain").splitlines()
    assert sorted(line[3:] for line in left) == ["outside-edit.md", "outside-gone.md", "outside-new.md"]
    # The wave is finished although the outside changes are still there.
    assert ce_wave.check_finish(wave_ws).kind == "committed"
    assert ce_wave.finish_tool(wave_ws, {})["ok"] is True


def test_commit_includes_an_outside_path_the_wave_wrote_to(wave_ws: Path):
    wiki = wave_ws / "wiki"
    _outside_changes(wiki)
    ce_wave.record_start(wave_ws)
    (wiki / "outside-edit.md").write_text("# edited elsewhere\nand by the wave\n", encoding="utf-8")
    out = ce_host.wiki_commit(wave_ws, {"message": "curate: both"})
    assert out["committed"] is True
    assert _git(wiki, "show", "--name-only", "--format=", "HEAD").split() == ["outside-edit.md"]
    left = sorted(line[3:] for line in _git(wiki, "status", "--porcelain").splitlines())
    assert left == ["outside-gone.md", "outside-new.md"]


def test_commit_with_only_outside_changes_commits_nothing(wave_ws: Path):
    wiki = wave_ws / "wiki"
    _outside_changes(wiki)
    head = _git(wiki, "rev-parse", "HEAD")
    ce_wave.record_start(wave_ws)
    out = ce_host.wiki_commit(wave_ws, {"message": "curate: nothing"})
    assert out["ok"] and out["committed"] is False and out["left_uncommitted"] == 3
    assert _git(wiki, "rev-parse", "HEAD") == head
    assert ce_wave.check_finish(wave_ws).kind == "no_commit"


def test_staged_outside_changes_stay_out_of_the_commit(wave_ws: Path):
    wiki = wave_ws / "wiki"
    (wiki / "outside-edit.md").write_text("# staged by someone\n", encoding="utf-8")
    _git(wiki, "add", "outside-edit.md")
    ce_wave.record_start(wave_ws)
    (wiki / "keep.md").write_text("# keep\nrepaired\n", encoding="utf-8")
    ce_host.wiki_commit(wave_ws, {"message": "curate: repair"})
    assert _git(wiki, "show", "--name-only", "--format=", "HEAD").split() == ["keep.md"]


def test_commit_still_takes_everything_without_outside_changes(wave_ws: Path):
    wiki = wave_ws / "wiki"
    ce_wave.record_start(wave_ws)
    (wiki / "keep.md").write_text("# keep\nx\n", encoding="utf-8")
    (wiki / "a b.md").write_text("# spaced name\n", encoding="utf-8")
    out = ce_host.wiki_commit(wave_ws, {"message": "curate: all"})
    assert out["committed"] is True and "left_uncommitted" not in out
    assert sorted(_git(wiki, "show", "--name-only", "--format=", "HEAD").splitlines()) == [
        "a b.md", "keep.md"]


def test_a_wave_with_an_old_start_record_commits_everything(wave_ws: Path):
    wiki = wave_ws / "wiki"
    (wiki / "outside-new.md").write_text("# new\n", encoding="utf-8")
    ce_wave.record_start(wave_ws)
    (wave_ws / ce_wave.START_FILE).write_text('{"head": "%s"}' % ce_wave.head(wiki), encoding="utf-8")
    out = ce_host.wiki_commit(wave_ws, {"message": "curate: old record"})
    assert out["committed"] is True
    assert _git(wiki, "status", "--porcelain") == ""


def test_dirty_paths_reads_renames_and_odd_names(wave_ws: Path):
    wiki = wave_ws / "wiki"
    _git(wiki, "mv", "keep.md", "kept moved.md")
    (wiki / "weird \u00e9.md").write_text("x\n", encoding="utf-8")
    dirty = ce_wave.dirty_paths(wiki)
    assert dirty is not None
    assert set(dirty) == {
        "kept moved.md", "weird \u00e9.md"}


# a copied workspace's MCP servers -----------------------------------


def _server(name: str, ws: str, *, extra: str = "") -> str:
    # json.dumps escapes the backslashes of a Windows path, as a TOML
    # basic string needs.
    return (f"[mcp_servers.{name}]\ncommand = {json.dumps(sys.executable)}\n"
            f"args = [\"-m\", \"switchbay.mcp_server\"]\n\n"
            f"[mcp_servers.{name}.env]\nCSWY_WORKSPACE = {json.dumps(ws)}\n{extra}\n")


def test_stale_switchbay_servers_are_dropped_and_others_kept(tmp_path: Path):
    from switchbay.llmgateway import grok_build
    mine = tmp_path / "mine"
    other = tmp_path / "other"
    mine.mkdir()
    other.mkdir()
    cfg = mine / ".grok" / "config.toml"
    cfg.parent.mkdir()
    cfg.write_text(
        _server("switchbay", str(other))
        + _server("switchbay_ab12cd34", str(other), extra='CSWY_ALLOWED_TOOLS = "a,b"\n')
        + _server("switchbay_ee00ff11", str(mine))
        + "[mcp_servers.notes]\ncommand = \"notes-mcp\"\n"
        + "[permissions]\nmode = \"ask\"\n",
        encoding="utf-8",
    )
    grok_build._drop_stale_own_servers(cfg, mine)
    text = cfg.read_text(encoding="utf-8")
    assert "mcp_servers.switchbay]" not in text
    assert "switchbay_ab12cd34" not in text
    assert "switchbay_ee00ff11" in text and "[mcp_servers.notes]" in text
    assert "[permissions]" in text
    import tomllib
    data = tomllib.loads(text)
    assert set(data["mcp_servers"]) == {"switchbay_ee00ff11", "notes"}


async def test_ensure_mcp_replaces_a_copied_servers_entry(tmp_path: Path, monkeypatch):
    from switchbay.llmgateway import claude_code_settings as ccs
    from switchbay.llmgateway import grok_build
    mine = tmp_path / "mine"
    other = tmp_path / "other"
    mine.mkdir()
    other.mkdir()
    spec = ccs.mcp_server_spec(mine)
    cfg = mine / ".grok" / "config.toml"
    cfg.parent.mkdir()
    # What a copy carries: the right command, another workspace.
    cfg.write_text(_server("switchbay", str(other)), encoding="utf-8")
    added: list[list[str]] = []

    class Proc:
        async def wait(self):
            return 0

    async def fake_exec(*argv, **_kw):
        added.append(list(argv))
        return Proc()

    monkeypatch.setattr(grok_build.asyncio, "create_subprocess_exec", fake_exec)
    assert await grok_build._ensure_mcp(mine) == "switchbay"
    assert "mcp_servers.switchbay" not in cfg.read_text(encoding="utf-8")
    assert len(added) == 1 and "add" in added[0] and "switchbay" in added[0]
    assert f"CSWY_WORKSPACE={spec['env']['CSWY_WORKSPACE']}" in added[0]


async def test_ensure_mcp_leaves_its_own_current_entry_alone(tmp_path: Path, monkeypatch):
    from switchbay.llmgateway import grok_build
    mine = tmp_path / "mine"
    mine.mkdir()
    cfg = mine / ".grok" / "config.toml"
    cfg.parent.mkdir()
    cfg.write_text(_server("switchbay", str(mine.resolve())), encoding="utf-8")

    async def boom(*_a, **_k):
        raise AssertionError("grok mcp add must not run for a current entry")

    monkeypatch.setattr(grok_build.asyncio, "create_subprocess_exec", boom)
    assert await grok_build._ensure_mcp(mine) == "switchbay"


def test_permission_hook_port_is_rewritten_for_this_daemon(tmp_path: Path):
    import json
    from switchbay.llmgateway import grok_build
    grok_build._ensure_hooks(tmp_path, 8765)
    first = grok_build.hooks_path(tmp_path).read_text(encoding="utf-8")
    grok_build._ensure_hooks(tmp_path, 8775)
    second = grok_build.hooks_path(tmp_path).read_text(encoding="utf-8")
    assert " 8765" in first and " 8775" in second and " 8765" not in second
    json.loads(second)


# small ones ---------------------------------------------------------


def test_mode_json_with_only_a_ladder_keeps_it(tmp_path: Path):
    (tmp_path / ".workbench").mkdir()
    ladder = {"hard": {"provider": "grok_build", "model": "grok-4.7"}}
    import json
    (tmp_path / ".workbench" / "mode.json").write_text(
        json.dumps({"model_ladder": ladder}), encoding="utf-8")
    mode = modestore.load(tmp_path)
    assert mode["model_ladder"] == ladder
    assert mode["tabs"], "the default tabs fill in"
    assert modestore.resolve_for_difficulty(tmp_path, "hard") == ("grok_build", "grok-4.7")


def test_cooldown_time_is_in_local_time():
    from switchbay.agents import orchestration_health as health
    ts = 1_800_000_000.0
    label = health._fmt_until(ts)
    assert label.startswith(time.strftime("%b %d %H:%M", time.localtime(ts)))
    assert not label.endswith("UTC") or time.localtime(ts).tm_gmtoff == 0


@pytest.mark.skipif(
    not hasattr(time, "tzset"),
    reason="Windows cannot switch the process time zone at run time",
)
def test_cooldown_time_names_the_local_zone(monkeypatch):
    from switchbay.agents import orchestration_health as health
    monkeypatch.setenv("TZ", "Europe/Zurich")
    time.tzset()
    try:
        label = health._fmt_until(1_800_000_000.0)   # 2027-01-15 08:00 UTC
        assert label == "Jan 15 09:00 CET"
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_regen_clears_an_empty_png_so_regen_sees_it_missing(tmp_path: Path, monkeypatch):
    from switchbay import cebridge, ce_tools
    assets = tmp_path / "wiki" / "figures" / "_assets"
    assets.mkdir(parents=True)
    (assets / "empty.png").write_bytes(b"")
    (assets / "real.png").write_bytes(b"\x89PNG\r\n\x1a\nrest")
    (assets / "empty.txt").write_bytes(b"")
    calls: list[list[str]] = []

    def fake_run(script, args, **_kw):
        calls.append(list(args))
        return {"ok": True, "exists_at_run": sorted(p.name for p in assets.iterdir())}

    monkeypatch.setattr(cebridge, "run_script", fake_run)
    out = ce_tools._ce_figures(tmp_path, {"verb": "regen"})
    assert out["exists_at_run"] == ["empty.txt", "real.png"]
    assert calls == [["regen", "wiki"]]
    # Other verbs leave files alone.
    (assets / "empty.png").write_bytes(b"")
    out = ce_tools._ce_figures(tmp_path, {"verb": "check"})
    assert "empty.png" in out["exists_at_run"]


def test_auto_fix_setting_round_trips_and_defaults_off():
    assert app_settings.get_wiki_health_auto_fix() is False
    app_settings.set_wiki_health_auto_fix(True)
    assert app_settings.get_wiki_health_auto_fix() is True
