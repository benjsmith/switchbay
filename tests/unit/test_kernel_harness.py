"""Pi and Grok Build implement the same package job."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from switchbay.kernel import NodeRequest, get_package, pick_harness
from switchbay.kernel.harness_grok import GrokBuildHarness
from switchbay.kernel.harness_pi import PACK_ROOT, pack_extension
from switchbay.kernel.packages import CURATOR_ID
from switchbay.llmgateway import base


class _FakeGrok:
    ID = "grok-build"
    DEFAULT_MODEL = "grok-4.6"

    def __init__(self) -> None:
        self.calls: list[base.ChatRequest] = []

    async def chat_stream(self, req: base.ChatRequest):
        self.calls.append(req)
        yield base.TextChunk(text="curator via grok")
        yield base.DoneChunk(stop_reason="end_turn", input_tokens=3, output_tokens=4)


@pytest.mark.asyncio
async def test_grok_harness_runs_curator_package(tmp_path: Path, monkeypatch):
    fake = _FakeGrok()
    monkeypatch.setattr("switchbay.llmgateway.get", lambda pid: fake)
    pkg = get_package(CURATOR_ID)
    assert pkg is not None
    req = NodeRequest(
        package_id=CURATOR_ID,
        system=pkg.system,
        user="curate this wiki",
        tools=list(pkg.tools),
        provider_id="grok-build",
        model="grok-4.6",
        workspace=tmp_path,
    )
    result = await GrokBuildHarness().run(req)
    assert result.error is None
    assert "curator via grok" in result.text
    assert result.harness == "grok-build"
    assert fake.calls
    assert "CURATE" in (fake.calls[0].system or "") or "curiosity-engine" in (fake.calls[0].system or "").lower()


@pytest.mark.asyncio
@pytest.mark.skipif(
    sys.platform == "win32",
    reason="fake Pi probe uses select.select on stdin; Windows select is sockets-only",
)
async def test_pi_rpc_keeps_stdin_open_until_settled(tmp_path: Path, monkeypatch):
    """EOF on Pi stdin aborts the model turn; the harness must not close early."""
    import os
    import sys
    script = tmp_path / "fake_pi.py"
    script.write_text(
        "import json, sys, time\n"
        "sys.stdout.write(json.dumps({'id':'job-1','type':'response','command':'prompt','success':True})+'\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stdout.write(json.dumps({'type':'agent_start'})+'\\n')\n"
        "sys.stdout.flush()\n"
        "# If stdin was closed already, this read returns immediately.\n"
        "import select\n"
        "ready, _, _ = select.select([sys.stdin], [], [], 0.05)\n"
        "if ready and sys.stdin.read(1) == '':\n"
        "    sys.exit(0)  # harness closed stdin too soon\n"
        "sys.stdout.write(json.dumps({'type':'message_update','assistantMessageEvent':{'type':'text_delta','delta':'pong'}})+'\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stdout.write(json.dumps({'type':'agent_end','messages':[]})+'\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stdin.read()\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("switchbay.kernel.harness_pi.pi_binary", lambda: sys.executable)
    monkeypatch.setattr(
        "switchbay.kernel.harness_pi.pi_argv",
        lambda req, *, binary, ext: [sys.executable, str(script)],
    )
    from switchbay.kernel.harness_pi import PiHarness
    pkg = get_package(CURATOR_ID)
    result = await PiHarness().run(NodeRequest(
        package_id=CURATOR_ID,
        system=pkg.system if pkg else "",
        user="ping",
        tools=[],
        provider_id="xai",
        model="grok-4.5",
        workspace=tmp_path,
        extra={"timeout_sec": 5},
    ))
    assert result.error is None
    assert "pong" in result.text


@pytest.mark.asyncio
async def test_pi_harness_missing_binary(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("switchbay.kernel.harness_pi.pi_binary", lambda: None)
    from switchbay.kernel.harness_pi import PiHarness
    pkg = get_package(CURATOR_ID)
    result = await PiHarness().run(NodeRequest(
        package_id=CURATOR_ID,
        system=pkg.system if pkg else "",
        user="curate",
        tools=[],
        provider_id="anthropic",
        model="claude-opus-4",
        workspace=tmp_path,
    ))
    assert result.error
    assert "PATH" in result.error


def test_curator_pi_pack_is_on_disk():
    path = pack_extension(CURATOR_ID)
    assert path is not None
    text = path.read_text(encoding="utf-8")
    assert "ce_wave_prime" in text
    assert "ToolServer" in text
    client = (path.parent / "tool_server.ts").read_text(encoding="utf-8")
    assert "switchbay.pi_tool_server" in client
    assert "no bash" in text.lower() or "no-builtin" in text or "ce_cli" in text
    assert PACK_ROOT.name == "pi_packages"


def test_same_package_two_harnesses():
    assert pick_harness(CURATOR_ID, "grok-build", pi_available=True) == "grok-build"
    assert pick_harness(CURATOR_ID, "anthropic", pi_available=True) == "pi"
    assert pick_harness(CURATOR_ID, "xai", pi_available=True) == "pi"
    assert pick_harness("slideshow", "xai", pi_available=True) == "pi"


def test_pi_argv_uses_xai_api_not_offline(tmp_path: Path):
    from switchbay.kernel.harness_pi import pack_extension, pi_argv, pi_provider_id
    pkg = get_package(CURATOR_ID)
    ext = pack_extension(CURATOR_ID)
    assert ext is not None
    req = NodeRequest(
        package_id=CURATOR_ID,
        system=pkg.system if pkg else "",
        user="curate",
        tools=[],
        provider_id="xai",
        model="grok-4.5",
        workspace=tmp_path,
    )
    argv = pi_argv(req, binary="/tmp/pi", ext=ext)
    assert "--offline" not in argv
    assert argv[argv.index("--provider") + 1] == "xai"
    assert argv[argv.index("--model") + 1] == "grok-4.5"
    assert pi_provider_id("grok-build") is None
    assert pi_provider_id("xai") == "xai"


def test_spawn_env_pythonpath_is_absolute(tmp_path: Path):
    from switchbay.kernel.harness_pi import spawn_env
    req = NodeRequest(
        package_id=CURATOR_ID, system="", user="x", tools=[],
        provider_id="xai", model="grok-4.5", workspace=tmp_path,
    )
    env = spawn_env(req)
    src_path = Path(env["PYTHONPATH"])
    assert src_path.name == "src"
    assert src_path.is_absolute()
    assert env["SWITCHBAY_SRC"] == env["PYTHONPATH"]
    assert "ce_wave_prime" in env["SWITCHBAY_PACKAGE_TOOLS"].split(",")
    assert env["SWITCHBAY_PACKAGE_ID"] == CURATOR_ID


def test_spawn_env_injects_anthropic_key(tmp_path: Path, monkeypatch):
    from switchbay.kernel.harness_pi import spawn_env
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(
        "switchbay.secrets.get",
        lambda pid: "sk-ant-test" if pid == "anthropic" else None,
    )
    req = NodeRequest(
        package_id=CURATOR_ID, system="", user="x", tools=["ce_query"],
        provider_id="anthropic", model="claude-opus-4", workspace=tmp_path,
    )
    env = spawn_env(req)
    assert env["ANTHROPIC_API_KEY"] == "sk-ant-test"
    # The curator's core tools ride along with the node's own list.
    from switchbay.kernel.packages import CURATOR_CORE_TOOLS
    # A list with no CURATE wave tool is a question-answering node, which
    # is also offered find_wiki_pages.
    assert env["SWITCHBAY_PACKAGE_TOOLS"] == ",".join(
        ["ce_query", *CURATOR_CORE_TOOLS, "find_wiki_pages"]
    )


def test_pi_binary_env(monkeypatch, tmp_path: Path):
    fake = tmp_path / "pi"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("SWITCHBAY_PI", str(fake))
    from switchbay.kernel.harness_pi import pi_binary
    assert pi_binary() == str(fake)


def test_probe_arms_are_not_nested():
    from switchbay.kernel.probe import ARMS
    assert ARMS["grok-build"]["provider"] == "grok-build"
    assert ARMS["pi-xai"]["provider"] == "xai"
    assert ARMS["pi-xai"]["harness"] == "pi"
    assert ARMS["pi-xai"]["provider"] != "grok-build"
    assert ARMS["pi-mlx"]["provider"] == "mlx"
    assert ARMS["pi-mlx"]["harness"] == "pi"
    assert ARMS["pi-mlx"]["model"] == "default_model"


def test_slideshow_package_has_ce_query():
    from switchbay.kernel.packages import SLIDESHOW_ID, get_package as gp
    pkg = gp(SLIDESHOW_ID)
    assert pkg is not None
    assert "ce_query" in pkg.tools
    assert "create_slideshow" in pkg.tools
    pack = pack_extension(CURATOR_ID)
    assert pack is not None
    text = pack.read_text(encoding="utf-8")
    assert "ce_query" in text
    # create_slideshow is described by the tool registry, through the schema file.
    assert "loadSharedTools" in text
    shared = json.loads((pack.parent / "shared_schemas.json").read_text(encoding="utf-8"))
    slide = shared["create_slideshow"]["parameters"]["properties"]["slides"]["items"]
    assert slide["required"] == ["heading"]
    assert "Type.Object" in text
    assert "Type.Object({}, { additionalProperties: true })" not in text
    assert "verb: S(" in text
    assert "query: S(" in text
    assert "title: S(" in text
    assert "summary: S(" in text
    assert "html: S(" in text
    assert "ce_lint" in text
    assert "ce_planner" in text
    assert "ce_tables" in text
    assert "ce_figures" in text
    assert "SWITCHBAY_PACKAGE_TOOLS" in text
    assert "research_search" in text
    assert "research_fetch" in text
    assert "registerProvider" in text


def test_pick_harness_mlx_is_pi():
    assert pick_harness(CURATOR_ID, "mlx", pi_available=True) == "pi"


def test_pick_harness_known_package_does_not_force_pi():
    assert pick_harness(CURATOR_ID, "github_copilot", pi_available=True) == "rail"


def _fake_pi(tmp_path: Path, monkeypatch) -> Path:
    fake = tmp_path / "pi"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("SWITCHBAY_PI", str(fake))
    return fake


def test_pi_harness_default_off_picks_rail(tmp_path: Path, monkeypatch):
    from switchbay import admin_policy, llm_config
    from switchbay.kernel.harness import pi_available, pi_harness_permitted
    from switchbay.kernel.harness_pi import pi_binary
    _fake_pi(tmp_path, monkeypatch)
    admin_policy.reset_cache()
    assert admin_policy.feature_enabled("pi_harness")
    assert pi_binary() is not None
    assert "pi_harness" not in llm_config.load()
    assert llm_config.get_pi_harness() is False
    assert pi_harness_permitted() is False
    assert pi_available() is False
    for provider in ("xai", "anthropic", "openai", "mlx"):
        assert pick_harness(CURATOR_ID, provider) == "rail"
    assert pick_harness(CURATOR_ID, "grok-build") == "grok-build"


def test_pi_harness_opt_in_with_binary_picks_pi(tmp_path: Path, monkeypatch):
    from switchbay import admin_policy, llm_config
    from switchbay.kernel.harness import pi_available
    _fake_pi(tmp_path, monkeypatch)
    admin_policy.reset_cache()
    llm_config.set_pi_harness(True)
    assert pi_available() is True
    assert pick_harness(CURATOR_ID, "xai") == "pi"
    assert pick_harness(CURATOR_ID, "mlx") == "pi"
    assert pick_harness(CURATOR_ID, "grok-build") == "grok-build"
    assert pick_harness(CURATOR_ID, "github_copilot") == "rail"


def test_pi_harness_opt_in_without_binary_picks_rail(tmp_path: Path, monkeypatch):
    from switchbay import admin_policy, llm_config
    monkeypatch.setattr("switchbay.kernel.harness_pi.pi_binary", lambda: None)
    admin_policy.reset_cache()
    llm_config.set_pi_harness(True)
    assert pick_harness(CURATOR_ID, "xai") == "rail"


def test_pi_harness_enterprise_denies_opt_in(tmp_path: Path, monkeypatch):
    from switchbay import admin_policy, llm_config
    _fake_pi(tmp_path, monkeypatch)
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    admin_policy.reset_cache()
    llm_config.set_pi_harness(True)
    assert pick_harness(CURATOR_ID, "xai") == "rail"
    admin_policy.reset_cache()


def test_pi_user_opt_out_blocks_availability(tmp_path: Path, monkeypatch):
    from switchbay import admin_policy, llm_config
    from switchbay.kernel.harness import pi_available, pi_harness_permitted
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    admin_policy.reset_cache()
    llm_config.set_pi_harness(False)
    assert llm_config.get_pi_harness() is False
    assert pi_harness_permitted() is False
    assert pi_available() is False
    llm_config.set_pi_harness(True)
    assert pi_harness_permitted() is True


def test_pi_harness_admin_flag_blocks_availability(monkeypatch):
    from switchbay import admin_policy
    from switchbay.kernel.harness import pi_available, pi_harness_permitted
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    admin_policy.reset_cache()
    assert pi_harness_permitted() is False
    assert pi_available() is False
    admin_policy.reset_cache()


def test_pi_argv_mlx_provider(tmp_path: Path):
    from switchbay.kernel.harness_pi import pack_extension, pi_argv, spawn_env
    pkg = get_package(CURATOR_ID)
    ext = pack_extension(CURATOR_ID)
    assert ext is not None
    req = NodeRequest(
        package_id=CURATOR_ID,
        system=pkg.system if pkg else "",
        user="curate",
        tools=[],
        provider_id="mlx",
        model="default_model",
        workspace=tmp_path,
        extra={"mlx_url": "http://127.0.0.1:8888/v1", "mlx_model": "default_model"},
    )
    argv = pi_argv(req, binary="/tmp/pi", ext=ext)
    assert argv[argv.index("--provider") + 1] == "mlx"
    assert argv[argv.index("--model") + 1] == "default_model"
    env = spawn_env(req)
    assert env["SWITCHBAY_MLX_URL"] == "http://127.0.0.1:8888/v1"
    assert env["SWITCHBAY_MLX_MODEL"] == "default_model"


def test_spawn_env_path_includes_homebrew(tmp_path: Path, monkeypatch):
    from switchbay.kernel.harness_pi import enrich_path, shebang_wants_node
    brew = tmp_path / "opt" / "homebrew" / "bin"
    brew.mkdir(parents=True)
    env = {"PATH": os.pathsep.join(["/usr/bin", "/bin"])}
    enrich_path(env, extra_dirs=(str(brew),))
    parts = env["PATH"].split(os.pathsep)
    assert str(brew) in parts
    assert parts[0] == "/usr/bin"
    script = tmp_path / "pi"
    script.write_text("#!/usr/bin/env node\nconsole.log(1)\n", encoding="utf-8")
    assert shebang_wants_node(str(script)) is True
    bin_py = tmp_path / "python"
    bin_py.write_bytes(b"\x7fELFnotashebang")
    assert shebang_wants_node(str(bin_py)) is False


def test_cancel_ce_runs_sets_user_cancel(tmp_path: Path):
    from switchbay.daemon import _cancel_ce_runs

    class _Task:
        def __init__(self) -> None:
            self.cancelled = False
        def done(self) -> bool:
            return False
        def cancel(self) -> None:
            self.cancelled = True

    task = _Task()
    rec = {
        "run_id": "run-1",
        "command": "code",
        "task": task,
        "workspace": str(tmp_path),
        "input_excerpt": "[code · background] plan",
    }
    child = {
        "run_id": "run-1-w1",
        "parent_run_id": "run-1",
        "command": "",
        "task": _Task(),
        "workspace": str(tmp_path),
    }
    app = {"runs": {"run-1": rec, "run-1-w1": child}}
    n = _cancel_ce_runs(app, "code", workspace=tmp_path)
    assert n >= 1
    assert rec["user_cancel"] is True
    assert child["user_cancel"] is True
    assert task.cancelled is True


def test_desk_slash_stop_is_quiet_dismiss_is_dismiss():
    from switchbay.daemon import _desk_slash_verb, _desk_stopped_notice
    assert _desk_slash_verb("stop") == "quiet"
    assert _desk_slash_verb("cancel") == "quiet"
    assert _desk_slash_verb("halt") == "quiet"
    assert _desk_slash_verb("dismiss") == "dismiss"
    assert _desk_slash_verb("fire") == "dismiss"
    assert _desk_slash_verb("staff the plan") is None
    assert _desk_slash_verb("") is None
    assert "quiet" in _desk_stopped_notice("projects").lower()
    assert "dismiss" in _desk_stopped_notice("projects").lower()
    assert "/code dismiss" in _desk_stopped_notice("code")
    assert "quiet" in _desk_stopped_notice("curation").lower()
    assert "/curate dismiss" in _desk_stopped_notice("curation")
    assert "deck" in _desk_stopped_notice("deck").lower()


def test_auto_dismiss_marks_parent_and_child_dismissed(tmp_path: Path):
    from switchbay.daemon import _desk_spec, _dismiss_desk
    from switchbay.kernel import DESK_AUTO, STATE_DISMISSED, get, seat

    class _Task:
        def __init__(self) -> None:
            self.cancelled = False
        def cancel(self) -> None:
            self.cancelled = True

    parent_t, child_t = _Task(), _Task()
    seat(tmp_path, DESK_AUTO, chief_provider="x", chief_model="y", run_id="run-auto")
    spec = _desk_spec("auto")
    assert spec is not None
    app = {
        "runs": {
            "run-auto": {"run_id": "run-auto", "task": parent_t},
            "run-auto-w0": {
                "run_id": "run-auto-w0",
                "parent_run_id": "run-auto",
                "task": child_t,
            },
        },
    }
    _dismiss_desk(app, spec, tmp_path)
    rec = get(tmp_path, DESK_AUTO)
    assert rec is not None
    assert rec.state == STATE_DISMISSED
    assert parent_t.cancelled is True
    assert child_t.cancelled is True
    assert all(r.get("user_dismiss") for r in app["runs"].values())
    assert all(r.get("user_cancel") for r in app["runs"].values())


def test_quiet_auto_cancels_run_and_children(tmp_path: Path):
    from switchbay.daemon import _quiet_desk, _desk_spec
    from switchbay.kernel import DESK_AUTO, STATE_QUIET, get, seat

    class _Task:
        def __init__(self) -> None:
            self.cancelled = False
        def cancel(self) -> None:
            self.cancelled = True

    parent_t, child_t = _Task(), _Task()
    seat(tmp_path, DESK_AUTO, chief_provider="x", chief_model="y", run_id="run-auto")
    spec = _desk_spec("auto")
    assert spec is not None
    assert spec["cancel"] == ()
    app = {
        "runs": {
            "run-auto": {"run_id": "run-auto", "task": parent_t},
            "run-auto-w0": {
                "run_id": "run-auto-w0",
                "parent_run_id": "run-auto",
                "task": child_t,
            },
        },
    }
    n = _quiet_desk(app, spec, tmp_path)
    rec = get(tmp_path, DESK_AUTO)
    assert rec is not None
    assert rec.state == STATE_QUIET
    assert rec.run_id == "run-auto"
    assert n >= 2
    assert parent_t.cancelled is True
    assert child_t.cancelled is True
    assert app["runs"]["run-auto"]["user_cancel"] is True
    assert app["runs"]["run-auto-w0"]["user_cancel"] is True


def test_quiet_desk_does_not_dismiss(tmp_path: Path):
    from switchbay.daemon import _quiet_desk, _dismiss_desk, _desk_spec
    from switchbay.kernel import DESK_CODE, STATE_DISMISSED, STATE_QUIET, get, seat

    seat(tmp_path, DESK_CODE, chief_provider="x", chief_model="y", run_id="run-1")
    spec = _desk_spec("code")
    assert spec is not None
    app = {"runs": {}}
    _quiet_desk(app, spec, tmp_path)
    rec = get(tmp_path, DESK_CODE)
    assert rec is not None
    assert rec.state == STATE_QUIET
    assert rec.run_id == "run-1"
    _dismiss_desk(app, spec, tmp_path)
    rec = get(tmp_path, DESK_CODE)
    assert rec is not None
    assert rec.state == STATE_DISMISSED


def test_desk_slash_aliases_map_to_work():
    from switchbay.daemon import _desk_spec, _desk_spec_from_id
    spec = _desk_spec("steer")
    assert spec is not None
    assert spec["command"] == "work"
    assert spec["slash"] == "work"
    assert spec["task_kind"] == "projects"
    assert _desk_spec("work")["desk_id"] == "projects"
    assert _desk_spec_from_id("projects")["slash"] == "work"
    assert _desk_spec("code")["command"] == "code"
    deck = _desk_spec("deck")
    assert deck is not None
    assert deck["desk_id"] == "deck"
    assert deck["task_kind"] == "deck"
    assert deck["slash"] is None
    assert _desk_spec_from_id("deck")["command"] == "deck"
    assert _desk_spec("curate")["task_kind"] == "curation"


@pytest.mark.asyncio
async def test_pi_cancel_reaps_process(tmp_path: Path, monkeypatch):
    import os
    import sys
    import time
    script = tmp_path / "hang_pi.py"
    pid_file = tmp_path / "pid.txt"
    script.write_text(
        "import os, sys, time\n"
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "sys.stdout.write('{\"type\":\"agent_start\"}\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("switchbay.kernel.harness_pi.pi_binary", lambda: sys.executable)
    monkeypatch.setattr(
        "switchbay.kernel.harness_pi.pi_argv",
        lambda req, *, binary, ext: [sys.executable, str(script)],
    )
    from switchbay.kernel.harness_pi import PiHarness
    import asyncio
    pkg = get_package(CURATOR_ID)
    task = asyncio.create_task(PiHarness().run(NodeRequest(
        package_id=CURATOR_ID,
        system=pkg.system if pkg else "",
        user="hang",
        tools=[],
        provider_id="xai",
        model="grok-4.5",
        workspace=tmp_path,
        extra={"timeout_sec": 20},
    )))
    for _ in range(50):
        if pid_file.is_file() and pid_file.read_text().strip():
            break
        await asyncio.sleep(0.05)
    child = int(pid_file.read_text().strip())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    deadline = time.time() + 3
    while time.time() < deadline:
        try:
            os.kill(child, 0)
        except OSError:
            break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError(f"pi child {child} still alive after cancel")


def test_research_package_on_same_pack():
    from switchbay.kernel.packages import RESEARCH_ID
    pkg = get_package(RESEARCH_ID)
    assert pkg is not None
    assert pkg.pi_extension == "curator/index.ts"
    assert "research_search" in pkg.tools


def test_pi_llamacpp_env_points_at_managed_server(tmp_path: Path, monkeypatch):
    from switchbay import localllm
    from switchbay.kernel.harness_pi import pi_argv, spawn_env
    monkeypatch.setattr(localllm, "load_config", lambda: {"alias": "qwen-local", "port": 8899, "ctx": 16384})
    req = NodeRequest(
        package_id=CURATOR_ID, system="", user="x", tools=[],
        provider_id="llamacpp", model="local", workspace=tmp_path,
    )
    env = spawn_env(req)
    assert env["SWITCHBAY_LLAMACPP_URL"] == "http://127.0.0.1:8899/v1"
    assert env["SWITCHBAY_LLAMACPP_MODEL"] == "qwen-local"
    assert env["SWITCHBAY_LLAMACPP_CTX"] == "16384"
    argv = pi_argv(req, binary="pi", ext=tmp_path / "index.ts")
    assert argv[argv.index("--provider") + 1] == "llamacpp"
    assert argv[argv.index("--model") + 1] == "qwen-local"
    assert pick_harness(CURATOR_ID, "llamacpp", pi_available=True) == "pi"
    assert pick_harness(CURATOR_ID, "llamacpp", pi_available=False) == "rail"


def test_assistant_usage_counts_cached_prompt_and_cost():
    from switchbay.kernel.harness_pi import Usage, assistant_usage
    msg = {"role": "assistant", "usage": {
        "input": 100, "output": 20, "cacheRead": 900, "cacheWrite": 0,
        "cost": {"total": 0.0042},
    }}
    assert assistant_usage(msg) == Usage(1000, 20, 0.0042)
    assert assistant_usage({"role": "assistant"}) == Usage(0, 0, 0.0)
    assert assistant_usage({"usage": {"input": True, "output": "x"}}) == Usage(0, 0, 0.0)


@pytest.mark.asyncio
async def test_pi_harness_sums_usage_across_turns(tmp_path: Path, monkeypatch):
    script = tmp_path / "fake_pi.py"
    turn = {"type": "message_end", "message": {
        "role": "assistant", "content": [{"type": "text", "text": "hi"}],
        "usage": {"input": 10, "output": 5, "cacheRead": 30, "cost": {"total": 0.01}},
    }}
    script.write_text(
        "import json, sys\n"
        "sys.stdin.readline()\n"
        f"turn = {json.dumps(turn)!r}\n"
        "for _ in range(2):\n"
        "    sys.stdout.write(turn + '\\n')\n"
        "sys.stdout.write(json.dumps({'type': 'agent_end', 'messages': []}) + '\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stdin.read()\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("switchbay.kernel.harness_pi.pi_binary", lambda: sys.executable)
    monkeypatch.setattr(
        "switchbay.kernel.harness_pi.pi_argv",
        lambda req, *, binary, ext: [sys.executable, str(script)],
    )
    from switchbay.kernel.harness_pi import PiHarness
    result = await PiHarness().run(NodeRequest(
        package_id=CURATOR_ID, system="", user="x", tools=[],
        provider_id="xai", model="grok-4.6", workspace=tmp_path,
    ))
    assert result.error is None
    assert result.input_tokens == 80
    assert result.output_tokens == 10
    assert result.cost_usd == pytest.approx(0.02)


@pytest.mark.asyncio
async def test_rail_harness_refuses_tools_for_http_providers(tmp_path: Path, monkeypatch):
    from switchbay.kernel.harness_rail import RailHarness
    called: list[str] = []
    monkeypatch.setattr("switchbay.llmgateway.get", lambda pid: called.append(pid))
    result = await RailHarness().run(NodeRequest(
        package_id=CURATOR_ID, system="", user="x", tools=["search_wiki"],
        provider_id="xai", model="grok-4.6", workspace=tmp_path,
    ))
    assert result.error is not None
    assert "orchestration node runner" in result.error
    assert called == []


@pytest.mark.asyncio
async def test_grok_harness_records_tool_trace(tmp_path: Path, monkeypatch):
    class _ToolGrok(_FakeGrok):
        async def chat_stream(self, req: base.ChatRequest):
            yield base.ToolUseChunk(id="1", name="search_wiki", input={"query": "q"})
            yield base.TextChunk(text="done")
            yield base.DoneChunk(stop_reason="end_turn", input_tokens=1, output_tokens=1)

    monkeypatch.setattr("switchbay.llmgateway.get", lambda pid: _ToolGrok())
    result = await GrokBuildHarness().run(NodeRequest(
        package_id=CURATOR_ID, system="", user="x", tools=["search_wiki"],
        provider_id="grok-build", model="grok-4.6", workspace=tmp_path,
    ))
    assert result.error is None
    assert result.tool_trace == ["search_wiki"]


@pytest.mark.asyncio
async def test_pi_run_ends_on_agent_end_with_stdin_open(tmp_path: Path, monkeypatch):
    """Pi 0.73 RPC sends agent_end and then waits for the next command.

    The harness used to wait for an "agent_settled" event Pi never sends,
    so every real Pi node sat idle until its timeout.
    """
    import time
    script = tmp_path / "fake_pi.py"
    seen = tmp_path / "commands.jsonl"
    script.write_text(
        "import json, sys\n"
        f"log = open({str(seen)!r}, 'w')\n"
        "for _ in range(2):\n"
        "    log.write(sys.stdin.readline())\n"
        "log.flush()\n"
        "out = [\n"
        "    {'type': 'response', 'id': 'retry-off', 'command': 'set_auto_retry', 'success': True},\n"
        "    {'type': 'response', 'id': 'job-1', 'command': 'prompt', 'success': True},\n"
        "    {'type': 'agent_start'},\n"
        "    {'type': 'message_update', 'assistantMessageEvent': {'type': 'text_delta', 'delta': 'answer'}},\n"
        "    {'type': 'turn_end', 'message': {'role': 'assistant', 'stopReason': 'stop'}},\n"
        "    {'type': 'agent_end', 'messages': []},\n"
        "]\n"
        "for ev in out:\n"
        "    sys.stdout.write(json.dumps(ev) + '\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stdin.read()\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("switchbay.kernel.harness_pi.pi_binary", lambda: sys.executable)
    monkeypatch.setattr(
        "switchbay.kernel.harness_pi.pi_argv",
        lambda req, *, binary, ext: [sys.executable, str(script)],
    )
    from switchbay.kernel.harness_pi import PiHarness
    started = time.monotonic()
    result = await PiHarness().run(NodeRequest(
        package_id=CURATOR_ID, system="", user="x", tools=[],
        provider_id="xai", model="grok-4.7", workspace=tmp_path,
        extra={"timeout_sec": 60},
    ))
    assert result.error is None
    assert result.text == "answer"
    assert time.monotonic() - started < 30
    commands = [json.loads(line) for line in seen.read_text().splitlines()]
    assert [c["type"] for c in commands] == ["set_auto_retry", "prompt"]
    assert commands[0]["enabled"] is False


def _looping_pi(tmp_path: Path, events: list[dict]) -> Path:
    """A fake Pi that emits events and never sends agent_end."""
    script = tmp_path / "looping_pi.py"
    script.write_text(
        "import json, sys, time\n"
        "sys.stdin.readline(); sys.stdin.readline()\n"
        f"for ev in {events!r}:\n"
        "    sys.stdout.write(json.dumps(ev) + '\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(3600)\n",
        encoding="utf-8",
    )
    return script


@pytest.mark.parametrize("extra,events,reason", [
    ({"max_tool_calls": 3},
     [{"type": "tool_execution_start", "toolName": "ce_query"}] * 10,
     "tool-call budget of 3"),
    ({"max_turns": 2},
     [{"type": "turn_start"}] * 10,
     "turn budget of 2"),
])
async def test_pi_run_stops_at_budget(tmp_path: Path, monkeypatch, extra, events, reason):
    """A looping Pi run is killed at its budget instead of running on
    until the node timeout (one such run spent past an API cap)."""
    import time
    script = _looping_pi(tmp_path, events)
    monkeypatch.setattr("switchbay.kernel.harness_pi.pi_binary", lambda: sys.executable)
    monkeypatch.setattr(
        "switchbay.kernel.harness_pi.pi_argv",
        lambda req, *, binary, ext: [sys.executable, str(script)],
    )
    from switchbay.kernel.harness_pi import PiHarness
    started = time.monotonic()
    result = await PiHarness().run(NodeRequest(
        package_id=CURATOR_ID, system="", user="x", tools=[],
        provider_id="xai", model="grok-4.7", workspace=tmp_path,
        extra={"timeout_sec": 60, **extra},
    ))
    assert result.error is not None and reason in result.error
    assert time.monotonic() - started < 30


def test_run_budget_ignores_bad_overrides():
    from switchbay.kernel.harness_pi import RunBudget
    base = RunBudget()
    assert RunBudget.from_extra({"max_turns": "9", "max_tool_calls": 0}) == base
    assert RunBudget.from_extra({"max_turns": True}) == base
    assert RunBudget.from_extra({"max_tool_calls": 5}).max_tool_calls == 5



def _scripted_pi(tmp_path: Path, events: list[dict]) -> Path:
    """A fake Pi that emits events, then agent_end, then waits for EOF."""
    script = tmp_path / "scripted_pi.py"
    script.write_text(
        "import json, sys\n"
        "sys.stdin.readline(); sys.stdin.readline()\n"
        f"for ev in {events!r} + [{{'type': 'agent_end', 'messages': []}}]:\n"
        "    sys.stdout.write(json.dumps(ev) + '\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stdin.read()\n",
        encoding="utf-8",
    )
    return script


_SAYS_COMMITTED = {"type": "message_update",
                   "assistantMessageEvent": {"type": "text_delta", "delta": "Committed the wave."}}


@pytest.mark.parametrize("events,error", [
    # Run 2 on L1: primed, wrote, claimed a commit, never verified.
    ([{"type": "tool_execution_start", "toolName": "ce_wave_prime"},
      {"type": "tool_execution_end", "toolName": "ce_wave_prime", "isError": False},
      _SAYS_COMMITTED], "without a verified wiki commit"),
    ([{"type": "tool_execution_start", "toolName": "ce_wave_prime"},
      {"type": "tool_execution_start", "toolName": "ce_wave_finish"},
      {"type": "tool_execution_end", "toolName": "ce_wave_finish", "isError": True},
      _SAYS_COMMITTED], "without a verified wiki commit"),
    ([{"type": "tool_execution_start", "toolName": "ce_wave_prime"},
      {"type": "tool_execution_start", "toolName": "ce_wave_finish"},
      {"type": "tool_execution_end", "toolName": "ce_wave_finish", "isError": False},
      _SAYS_COMMITTED], None),
    # Not a CURATE wave: nothing to verify.
    ([{"type": "tool_execution_start", "toolName": "search_wiki"}, _SAYS_COMMITTED], None),
])
async def test_pi_curate_wave_must_pass_finish(tmp_path: Path, monkeypatch, events, error):
    script = _scripted_pi(tmp_path, events)
    monkeypatch.setattr("switchbay.kernel.harness_pi.pi_binary", lambda: sys.executable)
    monkeypatch.setattr(
        "switchbay.kernel.harness_pi.pi_argv",
        lambda req, *, binary, ext: [sys.executable, str(script)],
    )
    from switchbay.kernel.harness_pi import PiHarness
    result = await PiHarness().run(NodeRequest(
        package_id=CURATOR_ID, system="", user="x", tools=[],
        provider_id="xai", model="grok-4.7", workspace=tmp_path,
        extra={"timeout_sec": 30},
    ))
    assert result.text == "Committed the wave."
    if error is None:
        assert result.error is None
    else:
        assert result.error is not None and error in result.error


def test_pi_prompt_adds_wave_plan_for_curator_only(tmp_path: Path):
    from switchbay.ce_protocol import CURATE_PI_PLAN
    from switchbay.kernel.harness_pi import prompt_message
    from switchbay.kernel.packages import RESEARCH_ID
    curator = prompt_message(NodeRequest(
        package_id=CURATOR_ID, system="SYS", user="TASK", tools=[], provider_id="xai", model="grok-4.7", workspace=tmp_path))
    assert curator == "SYS\n\n" + CURATE_PI_PLAN.strip() + "\n\nTASK"
    research = prompt_message(NodeRequest(
        package_id=RESEARCH_ID, system="SYS", user="TASK", tools=[], provider_id="xai", model="grok-4.7", workspace=tmp_path))
    assert research == "SYS\n\nTASK"


def test_spawn_env_passes_tool_call_budget(tmp_path: Path):
    from switchbay.kernel.harness_pi import spawn_env
    req = NodeRequest(package_id=CURATOR_ID, system="", user="", tools=[], provider_id="xai", model="grok-4.7", workspace=tmp_path)
    assert spawn_env(req)["SWITCHBAY_PI_MAX_TOOL_CALLS"] == "120"
    req = NodeRequest(package_id=CURATOR_ID, system="", user="", tools=[], provider_id="xai", model="grok-4.7", workspace=tmp_path,
                      extra={"max_tool_calls": 40})
    assert spawn_env(req)["SWITCHBAY_PI_MAX_TOOL_CALLS"] == "40"


def test_curator_package_offers_wave_finish():
    from switchbay.agents.orchestration import CURATE_SYNTH_TOOLS
    from switchbay.ce_tools import CE_TOOL_NAMES
    from switchbay.kernel.packages import CURATOR_TOOLS
    assert "ce_wave_finish" in CURATOR_TOOLS
    assert "ce_wave_finish" in CURATE_SYNTH_TOOLS
    assert "ce_wave_finish" in CE_TOOL_NAMES
    pack = (PACK_ROOT / "curator" / "index.ts").read_text(encoding="utf-8")
    assert 'name: "ce_wave_finish"' in pack



def test_spawn_env_carries_the_tool_call_record(tmp_path: Path, monkeypatch):
    from switchbay.kernel.harness_pi import spawn_env
    monkeypatch.setenv("CSWY_ATTEMPT_ID", "stale")
    req = NodeRequest(
        package_id=CURATOR_ID, system="", user="x", tools=[],
        provider_id="xai", model="grok-4.5", workspace=tmp_path,
        run_id="orch-1-w0", attempt_id="att-9", thread_id="th",
    )
    env = spawn_env(req)
    assert env["CSWY_RUN_ID"] == "orch-1-w0"
    assert env["CSWY_ATTEMPT_ID"] == "att-9"
    assert env["CSWY_RECORD_THREAD"] == "th"
    bare = spawn_env(NodeRequest(
        package_id=CURATOR_ID, system="", user="x", tools=[],
        provider_id="xai", model="grok-4.5", workspace=tmp_path,
    ))
    assert "CSWY_ATTEMPT_ID" not in bare
