"""CLI / local provider availability: signed-in, not merely installed."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from switchbay.llmgateway import claude_code, grok_build, llamacpp, muse_code, ollama, openai_codex


class _Status:
    """Stands in for `subprocess.run` of `<cli> auth status` / `login status`."""

    def __init__(self, code: int = 0, raises: Exception | None = None) -> None:
        self.code = code
        self.raises = raises
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), kw))
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(argv, self.code, b"", b"")


@pytest.fixture(autouse=True)
def _fresh_auth_cache():
    claude_code.forget_auth_cache()
    openai_codex.forget_auth_cache()
    yield
    claude_code.forget_auth_cache()
    openai_codex.forget_auth_cache()


@pytest.mark.parametrize("module,binary,argv_tail", [
    (claude_code, "claude", ["auth", "status"]),
    (openai_codex, "codex", ["login", "status"]),
])
def test_cli_sign_in_is_the_cli_exit_code(monkeypatch, module, binary, argv_tail) -> None:
    monkeypatch.setattr(module.shutil, "which", lambda _b: f"/usr/bin/{binary}")
    run = _Status(0)
    monkeypatch.setattr(module.subprocess, "run", run)
    assert module.has_key() is True
    assert run.calls[0][0] == [f"/usr/bin/{binary}", *argv_tail]
    module.forget_auth_cache()
    monkeypatch.setattr(module.subprocess, "run", _Status(1))
    assert module.has_key() is False


@pytest.mark.parametrize("module,binary", [(claude_code, "claude"), (openai_codex, "codex")])
def test_cli_sign_in_needs_the_binary(monkeypatch, module, binary) -> None:
    monkeypatch.setattr(module.shutil, "which", lambda _b: None)
    run = _Status(0)
    monkeypatch.setattr(module.subprocess, "run", run)
    assert module.has_key() is False
    assert run.calls == []


@pytest.mark.parametrize("module", [claude_code, openai_codex])
def test_cli_sign_in_is_asked_once_then_remembered(monkeypatch, module) -> None:
    monkeypatch.setattr(module.shutil, "which", lambda _b: "/usr/bin/cli")
    run = _Status(0)
    monkeypatch.setattr(module.subprocess, "run", run)
    assert module.has_key() and module.has_key() and module.has_key()
    assert len(run.calls) == 1
    module.forget_auth_cache()
    assert module.has_key()
    assert len(run.calls) == 2


@pytest.mark.parametrize("module", [claude_code, openai_codex])
@pytest.mark.parametrize("error", [OSError("gone"), subprocess.TimeoutExpired("cli", 15)])
def test_cli_sign_in_failure_to_ask_is_not_remembered(monkeypatch, module, error) -> None:
    monkeypatch.setattr(module.shutil, "which", lambda _b: "/usr/bin/cli")
    monkeypatch.setattr(module.subprocess, "run", _Status(raises=error))
    assert module.has_key() is False
    run = _Status(0)
    monkeypatch.setattr(module.subprocess, "run", run)
    assert module.has_key() is True and len(run.calls) == 1


@pytest.mark.parametrize("module,keys", [
    (claude_code, ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK",
                   "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")),
    (openai_codex, ("OPENAI_API_KEY", "CODEX_API_KEY")),
])
def test_cli_sign_in_is_asked_without_api_keys(monkeypatch, module, keys) -> None:
    """The check answers for the login the spawn will use: an API key or a
    cloud-provider switch in Switch Bay's environment must not make the
    subscription look signed in."""
    for k in keys:
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("KEEP_ME", "1")
    monkeypatch.setattr(module.shutil, "which", lambda _b: "/usr/bin/cli")
    run = _Status(1)
    monkeypatch.setattr(module.subprocess, "run", run)
    assert module.has_key() is False
    env = run.calls[0][1]["env"]
    assert not set(keys) & set(env)
    assert env["KEEP_ME"] == "1"
    assert run.calls[0][1]["stdin"] == subprocess.DEVNULL


def test_claude_help_names_the_current_login_command() -> None:
    assert "claude auth login" in claude_code.PROVIDER["auth_help"]


def test_grok_has_key_requires_auth_json(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(grok_build, "grok_binary", lambda: "/usr/bin/grok")
    monkeypatch.setattr(grok_build.Path, "home", classmethod(lambda cls: tmp_path))
    assert grok_build.has_key() is False
    d = tmp_path / ".grok"
    d.mkdir()
    (d / "auth.json").write_text(json.dumps({"https://auth.x.ai::id": {"tok": 1}}), encoding="utf-8")
    assert grok_build.has_key() is True


def test_muse_has_key_requires_auth_marker(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(muse_code, "muse_binary", lambda: "/usr/bin/muse")
    monkeypatch.delenv("META_API_KEY", raising=False)
    monkeypatch.setattr(muse_code.Path, "home", classmethod(lambda cls: tmp_path))
    assert muse_code.has_key() is False
    monkeypatch.setenv("META_API_KEY", "x")
    assert muse_code.has_key() is True


def test_llamacpp_has_key_ignores_mlx_only_config(monkeypatch) -> None:
    monkeypatch.setattr(llamacpp.localllm, "load_config", lambda: {"backend": "mlx"})
    monkeypatch.setattr(
        "switchbay.local_models.list_installed",
        lambda: [{"backend": "mlx", "id": "qwen"}],
    )
    assert llamacpp.has_key() is False
    monkeypatch.setattr(
        "switchbay.local_models.list_installed",
        lambda: [{"backend": "llamacpp", "id": "ornith"}],
    )
    assert llamacpp.has_key() is True


def test_ollama_has_key_false_when_unreachable(monkeypatch) -> None:
    import urllib.request

    def _boom(*_a, **_k):
        raise OSError("down")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    assert ollama.has_key() is False
