"""Local on-device voice: plan resolution, turn taking, models, socket."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from switchbay import admin_policy, app_settings, daemon, voice_talk
from switchbay.voice import models as voice_models
from switchbay.voice.manifest import FILES, ModelFile
from switchbay.voice.mock import MockSttProvider, MockTtsProvider
from switchbay.voice.protocols import SttEvent
from switchbay.voice.runtime import set_factories
from switchbay.voice.splitter import split_sentences, split_speakable
from switchbay.voice.turn import (
    BargeInMachine,
    barge_intent,
    looks_incomplete,
    route_barge_in,
    silence_window_ms,
    utterance_ready,
)


@pytest.fixture(autouse=True)
def _reset_voice(tmp_path, monkeypatch):
    monkeypatch.setenv("SWITCHBAY_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path))
    voice_talk.clear()
    set_factories()
    admin_policy.reset_cache()
    yield
    set_factories()
    voice_talk.clear()
    admin_policy.reset_cache()


def test_auto_prefers_native_then_local_then_browser():
    native = voice_talk.plan(
        "xai", "grok-4.7", key_in_settings=True, warning=None,
        engine="auto", local_ready=True,
    )
    assert native.path == "native"
    assert native.bill == "settings-key"
    local = voice_talk.plan(
        "ollama", "llama3.2", key_in_settings=False, warning=None,
        engine="auto", local_ready=True,
    )
    assert local.path == "local"
    assert local.bill == "none"
    browser = voice_talk.plan(
        "ollama", "llama3.2", key_in_settings=False, warning=None,
        engine="auto", local_ready=False,
    )
    assert browser.path == "browser"


def test_engine_overrides_and_missing_local_falls_back():
    forced_local = voice_talk.plan(
        "xai", "grok-4.7", key_in_settings=True, warning=None,
        engine="local", local_ready=True,
    )
    assert forced_local.path == "local"
    missing = voice_talk.plan(
        "ollama", "llama3.2", key_in_settings=False, warning=None,
        engine="local", local_ready=False,
    )
    assert missing.path == "browser"
    assert "voice extra" in missing.status
    browser = voice_talk.plan(
        "xai", "grok-4.7", key_in_settings=True, warning=None,
        engine="browser", local_ready=True,
    )
    assert browser.path == "browser"
    native = voice_talk.plan(
        "xai", "grok-4.7", key_in_settings=True, warning=None,
        engine="native", local_ready=True,
    )
    assert native.path == "native"
    no_key = voice_talk.plan(
        "xai", "grok-4.7", key_in_settings=False, warning=None,
        engine="native", local_ready=True,
    )
    assert no_key.path == "browser"


def test_complete_and_incomplete_silence_windows():
    assert looks_incomplete("Open the invoice.") is False
    assert silence_window_ms("Open the invoice.") == 1100
    assert utterance_ready(
        text="Open the invoice.", last_voice_at=1.0, now=2.2,
    ) == "Open the invoice."
    assert looks_incomplete("check the form and") is True
    assert silence_window_ms("check the form and") == 2300
    assert utterance_ready(
        text="check the form and", last_voice_at=1.0, now=2.2,
    ) is None
    assert utterance_ready(
        text="um", last_voice_at=1.0, now=3.4,
    ) == "um"
    assert utterance_ready(
        text="send this", last_voice_at=1.0, now=1.01, instant=True,
    ) == "send this"


def test_barge_in_routes_stop_additive_and_ambiguous():
    assert barge_intent("stop") == "stop"
    assert barge_intent("never mind") == "stop"
    assert barge_intent("scratch that") == "stop"
    assert barge_intent("also check the total") == "additive"
    assert barge_intent("by the way") == "additive"
    assert route_barge_in("what time is it") == "queue"
    machine = BargeInMachine()
    machine.start_speaking(["Hello.", "More."])
    assert machine.note_vad(True, 100) is False
    assert machine.note_vad(True, 100) is False
    assert machine.note_vad(True, 100) is True
    queued = machine.commit("what about Tuesday")
    assert queued["action"] == "queue"
    assert queued["resume_tts"] == ["Hello.", "More."]
    machine.start_speaking(["Hello."])
    machine.note_vad(True, 300)
    pivoted = machine.commit("cancel")
    assert pivoted["action"] == "pivot"
    assert pivoted["resume_tts"] == []
    machine.start_speaking(["Hello."])
    machine.paused = True
    override = machine.commit("also later", override="pivot")
    assert override["action"] == "pivot"
    machine.start_speaking(["Hello."])
    machine.paused = True
    resume = machine.commit("stop", override="resume")
    assert resume["action"] == "queue"


def test_sentence_splitter_keeps_abbreviations_urls_code_and_lists():
    text = (
        "See Dr. Smith at https://example.com/a. Then e.g. page 2. "
        "Use `x.y`.\n- first item\n- second item\n"
        "```\ncode.block\n```\nDone."
    )
    parts = split_sentences(text)
    joined = " ".join(parts)
    assert "Dr. Smith" in joined
    assert "https://example.com/a." in joined or "https://example.com/a" in joined
    assert any("e.g." in p or "e.g" in p for p in parts)
    ready, rest = split_speakable("Hello there. Still going")
    assert ready == ["Hello there."]
    assert "Still going" in rest


def test_manifest_verify_and_download_gate(tmp_path, monkeypatch):
    blob = b"voice-model-bytes"
    digest = hashlib.sha256(blob).hexdigest()
    item = ModelFile(
        key="tiny",
        filename="tiny.bin",
        url="https://example.invalid/tiny.bin",
        sha256=digest,
        size=len(blob),
        role="stt",
    )
    path = voice_models.models_dir() / item.filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(blob)
    assert voice_models.verify_file(item, path) is True
    path.write_bytes(blob + b"x")
    assert voice_models.verify_file(item, path) is False

    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    admin_policy.reset_cache()
    assert admin_policy.feature_enabled("local_voice_download") is False
    assert voice_models.download_allowed() is False
    with pytest.raises(PermissionError):
        voice_models.ensure_models()


def test_open_profile_allows_voice_download(monkeypatch):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    admin_policy.reset_cache()
    assert admin_policy.feature_enabled("local_voice_download") is True
    assert admin_policy.egress_allowed("https://download.moonshine.ai/tts/kokoro/config.json")


def test_enterprise_download_host_blocked_until_flag(monkeypatch, tmp_path):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    admin_policy.reset_cache()
    assert admin_policy.egress_allowed("https://download.moonshine.ai/tts/x") is False
    policy = tmp_path / "admin.json"
    policy.write_text(json.dumps({
        "profile": "enterprise",
        "features": {"local_voice_download": True},
    }), encoding="utf-8")
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(policy))
    admin_policy.reset_cache()
    assert admin_policy.feature_enabled("local_voice_download") is True
    assert admin_policy.egress_allowed("https://download.moonshine.ai/tts/x") is True
    assert admin_policy.egress_allowed(
        "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base-q5_1.bin"
    )


def _app(workspace: Path):
    app = daemon.build_app(workspace)
    app.on_startup.clear()
    return app


@pytest.mark.asyncio
async def test_local_socket_with_mock_providers(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "switchbay.httpapi.llm_http._resolve_default_provider",
        lambda: "ollama",
    )
    monkeypatch.setattr(
        "switchbay.httpapi.llm_http._effective_model",
        lambda _pid: "llama3.2",
    )
    stt = MockSttProvider([
        SttEvent(kind="vad", speech=True),
        SttEvent(kind="partial", text="open the"),
        SttEvent(kind="final", text="open the page"),
    ])
    tts = MockTtsProvider(pcm=b"\x01\x00" * 16)
    set_factories(stt=lambda: stt, tts=lambda: tts)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    async with TestClient(TestServer(_app(workspace))) as client:
        posted = await client.post("/api/voice/session", json={"active": True})
        plan = await posted.json()
        assert plan["path"] == "local"
        assert plan["bill"] == "none"
        ws = await client.ws_connect("/ws/voice")
        ready = await ws.receive_json()
        assert ready["type"] == "voice.ready"
        assert ready["path"] == "local"
        for _ in range(3):
            await ws.send_bytes(b"\x00\x10" * 32)
        kinds = []
        for _ in range(3):
            msg = await ws.receive_json()
            kinds.append(msg["type"])
        assert "voice.vad" in kinds
        assert "voice.partial" in kinds or "voice.final" in kinds
        await ws.send_json({"type": "speak", "text": "Hello there."})
        start = await ws.receive_json()
        assert start["type"] == "voice.tts.start"
        audio = await ws.receive()
        assert audio.data == b"\x01\x00" * 16
        end = await ws.receive_json()
        assert end["type"] == "voice.tts.end"
        await ws.close()
    assert tts.spoken == ["Hello there."]


@pytest.mark.asyncio
async def test_download_endpoint_honours_enterprise_flag(tmp_path, monkeypatch):
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    admin_policy.reset_cache()
    workspace = tmp_path / "ws"
    workspace.mkdir()
    async with TestClient(TestServer(_app(workspace))) as client:
        resp = await client.post("/api/voice/models/download", json={})
        assert resp.status == 403
        body = await resp.json()
        assert "local_voice_download" in body["error"]
        status = await client.get("/api/voice/models")
        payload = await status.json()
        assert payload["download_allowed"] is False
        assert payload["local_ready"] is False


def test_settings_voice_engine_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert app_settings.get_voice_engine() == "auto"
    assert app_settings.set_voice_engine("local") == "local"
    assert app_settings.get_voice_engine() == "local"
    with pytest.raises(ValueError):
        app_settings.set_voice_engine("cloud")
    assert app_settings.set_voice_stt_model("base-q5_1") == "base-q5_1"


def test_pinned_manifest_entries_have_hashes():
    assert FILES
    for item in FILES:
        assert len(item.sha256) == 64
        assert item.size > 0
        assert item.url.startswith("https://")
