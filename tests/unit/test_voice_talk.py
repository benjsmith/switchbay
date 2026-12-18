"""Voice chat stays off the paid API unless xAI is selected on purpose.

The plan is pure. The socket opens the realtime channel only for that
plan. ``XAI_API_KEY`` is set in these tests and must not appear in a
status, a browser message, or an upstream tool result.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from switchbay import act_policy, daemon, voice_realtime, voice_talk


@pytest.fixture(autouse=True)
def _quiet_calls():
    voice_talk.clear()
    yield
    voice_talk.clear()


def test_a_spoken_line_only_targets_a_real_chat_thread(tmp_path: Path):
    from switchbay import conversations
    missing = voice_talk.accepted_thread(tmp_path, "no-such-thread")
    assert missing is None
    assert voice_talk.accepted_thread(tmp_path, "") is None
    assert voice_talk.accepted_thread(tmp_path, None) is None
    chat = conversations.new_thread(tmp_path, "chat")
    shell = conversations.new_thread(tmp_path, "shell", kind="interactive-pty")
    assert voice_talk.accepted_thread(tmp_path, chat) == chat
    assert voice_talk.accepted_thread(tmp_path, f"  {chat}  ") == chat
    assert voice_talk.accepted_thread(tmp_path, shell) is None


def test_environment_key_is_not_a_voice_credential(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-env-secret")
    monkeypatch.setattr("switchbay.secrets.get", lambda _provider: None)
    assert voice_talk.settings_key() is None
    built = voice_talk.plan(
        "grok-build", "grok-4.7", key_in_settings=True, warning=None,
    )
    assert built.path == "browser"
    assert built.bill == "none"
    assert "subscription" in built.status
    assert "Voice API" in built.status
    blob = json.dumps(built.public())
    assert "xai-env-secret" not in blob
    assert "XAI_API_KEY" not in blob

    missing = voice_talk.plan(
        "xai", "grok-4.7", key_in_settings=False, warning=None,
    )
    assert missing.path == "browser"
    assert "environment is not used" in missing.status

    native = voice_talk.plan(
        "xai", "grok-4.7", key_in_settings=True, warning=None,
    )
    assert native.path == "native"
    assert native.bill == "settings-key"
    assert native.realtime_model == "grok-voice-latest"
    assert "bills that key" in native.status
    assert "xai-env-secret" not in json.dumps(native.public())


def test_other_models_stay_on_the_browser():
    older = voice_talk.plan(
        "xai", "grok-4.5", key_in_settings=True, warning=None,
    )
    assert older.path == "browser"
    assert "no native voice channel" in older.status
    local = voice_talk.plan(
        "ollama", "llama3.2", key_in_settings=False, warning="warn",
    )
    assert local.path == "browser"
    assert local.warning == "warn"


def test_settings_key_ignores_the_environment(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-env-secret")
    monkeypatch.setattr(
        "switchbay.secrets.get",
        lambda provider: "from-settings" if provider == "xai" else None,
    )
    assert voice_talk.settings_key() == "from-settings"
    monkeypatch.setattr("switchbay.secrets.get", lambda _provider: None)
    assert voice_talk.settings_key() is None


def test_warning_names_each_selected_mode():
    voice = act_policy.warning_text(
        "ollama", "llama3.2", browser=False, computer=False, voice=True,
    )
    assert voice is not None
    assert "unlikely to handle the selected modes" in voice
    assert "(voice)" in voice
    both = act_policy.warning_text(
        "gemini", "gemini-2.5-pro", browser=True, computer=False, voice=True,
    )
    assert both is not None
    assert "voice and browser use" in both
    all_three = act_policy.warning_text(
        "ollama", "llama3.2", browser=True, computer=True, voice=True,
    )
    assert all_three is not None
    assert "voice, browser use, and computer use" in all_three
    assert act_policy.warning_text(
        "grok-build", "grok-4.7", browser=True, computer=True, voice=True,
    ) is None


def test_a_voice_call_does_not_change_the_prompt(tmp_path: Path):
    base = "BASE"
    voice_talk.set_active(tmp_path, None, True)
    prompt, warn, names = act_policy.prepare_turn(
        base, tmp_path, "ollama", "llama3.2", interactive=True,
    )
    assert prompt is base
    assert warn is not None and "(voice)" in warn
    assert names == ()
    prompt, fit, names = act_policy.prepare_turn(
        base, tmp_path, "grok-build", "grok-4.7", interactive=True,
    )
    assert prompt is base and fit is None and names == ()
    # A background turn still does not read the call.
    prompt, warn, names = act_policy.prepare_turn(
        base, tmp_path, "ollama", "llama3.2", interactive=False,
    )
    assert prompt is base and warn is None and names == ()


def test_ui_view_warns_only_while_the_call_is_up(tmp_path: Path, monkeypatch):
    def boom() -> str:
        raise AssertionError("resolved a provider while voice was off")

    monkeypatch.setattr(
        "switchbay.httpapi.llm_http._resolve_default_provider", boom,
    )
    assert act_policy.view_for_ui(tmp_path)["model_warning"] is None

    monkeypatch.setattr(
        "switchbay.httpapi.llm_http._resolve_default_provider",
        lambda: "ollama",
    )
    monkeypatch.setattr(
        "switchbay.httpapi.llm_http._effective_model",
        lambda _pid: "llama3.2",
    )
    voice_talk.set_active(tmp_path, "thread-1", True)
    quiet = act_policy.view_for_ui(tmp_path)
    assert quiet["model_warning"] is None
    warned = act_policy.view_for_ui(tmp_path, thread_id="thread-1")
    assert warned["model_warning"]
    assert "(voice)" in warned["model_warning"]


def test_session_update_has_no_key_and_uses_server_vad():
    payload = voice_realtime.session_update(
        voice_realtime.instructions_for(
            "grok-4.7", browser=True, computer=True,
        ),
    )
    blob = json.dumps(payload)
    assert "Authorization" not in blob
    assert "XAI_API_KEY" not in blob
    assert payload["session"]["turn_detection"]["type"] == "server_vad"
    assert payload["session"]["reasoning"]["effort"] == "none"
    names = [tool["name"] for tool in payload["session"]["tools"]]
    assert names == ["hand_off"]
    assert "Browser use and computer use are on" in payload["session"]["instructions"]


def test_handoff_is_queued_and_audio_is_forwarded():
    audio = voice_realtime.handle_upstream_event({
        "type": "response.output_audio.delta",
        "delta": "AAAA",
    })
    assert audio["to_browser"] == [{"type": "voice.audio", "pcm": "AAAA"}]
    assert audio["to_upstream"] == []

    routed = voice_realtime.handle_upstream_event({
        "type": "response.function_call_arguments.done",
        "name": "hand_off",
        "call_id": "call-1",
        "arguments": json.dumps({"task": "Open the receipts page"}),
    })
    assert routed["to_browser"] == [{
        "type": "voice.handoff",
        "task": "Open the receipts page",
    }]
    blob = json.dumps(routed["to_upstream"])
    assert "Queued" in blob
    assert "xai-" not in blob
    assert any(item["type"] == "response.create" for item in routed["to_upstream"])


def test_browser_audio_is_capped_and_inform_is_short():
    assert voice_realtime.handle_browser_event({"type": "audio", "pcm": ""}) == []
    assert voice_realtime.handle_browser_event(
        {"type": "audio", "pcm": "A" * (voice_realtime._MAX_PCM_CHARS + 1)},
    ) == []
    forwarded = voice_realtime.handle_browser_event({"type": "audio", "pcm": "AAAA"})
    assert forwarded == [{"type": "input_audio_buffer.append", "audio": "AAAA"}]
    long = "done " * 200
    informed = voice_realtime.handle_browser_event({
        "type": "inform",
        "text": long,
    })
    text = informed[0]["item"]["content"][0]["text"]
    assert text.count("done") == 200
    assert "XAI_API_KEY" not in text


class _Closer:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


class _Upstream:
    def __init__(self):
        self.sent: list[str] = []
        self.queue: asyncio.Queue[str | None] = asyncio.Queue()

    async def send_str(self, data: str) -> None:
        self.sent.append(data)

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        item = await self.queue.get()
        if item is None:
            raise StopAsyncIteration
        return item


def _app(workspace: Path):
    app = daemon.build_app(workspace)
    app.on_startup.clear()
    return app


@pytest.mark.asyncio
async def test_grok_build_socket_does_not_open_the_voice_api(tmp_path, monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-env-secret")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(voice_talk, "settings_key", lambda: "settings-secret")
    calls: list[object] = []

    async def connect(url, headers):
        calls.append((url, headers))
        raise AssertionError("upstream opened")

    monkeypatch.setattr(voice_realtime, "connect_upstream", connect)
    monkeypatch.setattr(
        "switchbay.httpapi.llm_http._resolve_default_provider",
        lambda: "grok-build",
    )
    monkeypatch.setattr(
        "switchbay.httpapi.llm_http._effective_model",
        lambda _pid: "grok-4.7",
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()
    app = _app(workspace)
    paths = {
        route.resource.canonical
        for route in app.router.routes()
        if route.resource is not None
    }
    assert "/api/voice/plan" not in paths
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/voice/session", json={"active": True})
        body = await resp.json()
        assert resp.status == 200
        assert body["path"] == "browser"
        ws = await client.ws_connect("/ws/voice")
        msg = await ws.receive_json()
        await ws.close()
    assert calls == []
    assert msg["type"] == "voice.status"
    assert msg["path"] == "browser"
    blob = json.dumps({"plan": body, "socket": msg})
    assert "xai-env-secret" not in blob
    assert "settings-secret" not in blob


@pytest.mark.asyncio
async def test_native_socket_uses_the_settings_key_only(tmp_path, monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-env-secret")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(voice_talk, "settings_key", lambda: "settings-secret")
    monkeypatch.setattr(
        "switchbay.httpapi.llm_http._resolve_default_provider",
        lambda: "xai",
    )
    monkeypatch.setattr(
        "switchbay.httpapi.llm_http._effective_model",
        lambda _pid: "grok-4.7",
    )
    upstream = _Upstream()
    seen: dict[str, object] = {}

    async def connect(url, headers):
        seen["url"] = url
        seen["headers"] = dict(headers)
        return _Closer(), upstream

    monkeypatch.setattr(voice_realtime, "connect_upstream", connect)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    async with TestClient(TestServer(_app(workspace))) as client:
        await client.post("/api/voice/session", json={"active": True})
        ws = await client.ws_connect("/ws/voice")
        ready = await ws.receive_json()
        assert ready["type"] == "voice.ready"
        assert ready["path"] == "native"
        assert upstream.sent, "session.update was not sent"
        first = json.loads(upstream.sent[0])
        assert first["type"] == "session.update"
        assert "settings-secret" not in upstream.sent[0]
        assert seen["headers"] == {"Authorization": "Bearer settings-secret"}
        assert "xai-env-secret" not in json.dumps(seen)

        await upstream.queue.put(json.dumps({
            "type": "response.output_audio.delta",
            "delta": "AAAA",
        }))
        audio = await ws.receive_json()
        assert audio == {"type": "voice.audio", "pcm": "AAAA"}

        await ws.send_json({"type": "audio", "pcm": "BBBB"})
        for _ in range(20):
            if any("input_audio_buffer.append" in item for item in upstream.sent):
                break
            await asyncio.sleep(0.01)
        assert any("BBBB" in item for item in upstream.sent)

        await upstream.queue.put(json.dumps({
            "type": "response.function_call_arguments.done",
            "name": "hand_off",
            "call_id": "call-9",
            "arguments": json.dumps({"task": "Check the invoice"}),
        }))
        handoff = await ws.receive_json()
        assert handoff == {"type": "voice.handoff", "task": "Check the invoice"}
        await ws.close()
    blob = json.dumps(upstream.sent)
    assert "settings-secret" not in blob
    assert "xai-env-secret" not in blob
    assert "Queued" in blob
