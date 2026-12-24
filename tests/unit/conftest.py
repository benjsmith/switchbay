"""Hermetic-suite isolation from the developer's own machine state.

Several modules resolve user-global paths lazily at call time —
`workspaces.config_dir()` (→ `~/.config/switchbay/settings.json`) and
`statedir.state_root()` (→ `~/Library/Application Support/switchbay` on
macOS). Anything reading or writing *global* scope therefore reached the
real files when the suite ran, which broke isolation in both directions:

  * **Reads leaked in.** `test_micro_model_decoupled_from_ce_ladder`
    asserted an unset rung resolves to `(None, None)`, but
    `micro_model_for_rung` falls through workspace → global, so a
    developer who had ever picked a micro-edit model failed the test on
    their own machine while CI stayed green.
  * **Writes leaked out.** `set_rung("global", ...)` in
    `test_rung_precedence` wrote straight into the developer's real
    `settings.json`. A test run mutated their preferences.

Both roots honour an environment override, so redirecting those two
vars per-test isolates every module that goes through them — no
per-module monkeypatching, and new tests get it for free. Tests that
patch `config_dir` themselves still win; this only changes where the
unpatched default points.
"""

from __future__ import annotations

import pytest


_KEY_ENV = (
    "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "XAI_API_KEY",
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "MODEL_API_KEY", "META_API_KEY",
)


@pytest.fixture(autouse=True)
def _isolate_user_state(tmp_path_factory, monkeypatch):
    """Point user-global config + state at throwaway dirs."""
    base = tmp_path_factory.mktemp("userstate")
    config = base / "config"
    state = base / "state"
    config.mkdir()
    state.mkdir()
    # workspaces.config_dir() → $XDG_CONFIG_HOME/switchbay
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    # statedir.state_root() → $SWITCHBAY_STATE_DIR
    monkeypatch.setenv("SWITCHBAY_STATE_DIR", str(state))
    # daemonlog.log_path() → $SWITCHBAY_DAEMON_LOG (never the real
    # ~/Library/Logs/switchbay-daemon.log during the suite)
    monkeypatch.setenv("SWITCHBAY_DAEMON_LOG", str(base / "daemon.log"))
    # Pin open so a developer with SWITCHBAY_PROFILE=enterprise in the
    # shell doesn't flip the whole suite. Policy tests opt in.
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    # Bind an ephemeral preview listener so the unit suite never
    # collides with a live daemon on :8769.
    monkeypatch.setenv("SWITCHBAY_PREVIEW_PORT", "0")
    # Codex keeps its login, sessions and per-launch profiles here.
    monkeypatch.setenv("CODEX_HOME", str(base / "codex-home"))
    monkeypatch.delenv("SWITCHBAY_ADMIN_POLICY", raising=False)
    for key in (
        "SWITCHBAY_TAILSCALE_SERVE",
        "SWITCHBAY_TAILSCALE_FUNNEL",
        "SWITCHBAY_TAILSCALE_HOST",
        "SWITCHBAY_TAILSCALE_HOSTNAME",
        "SWITCHBAY_TAILSCALE_TAILNET",
        "SWITCHBAY_TAILSCALE_UI_PORT",
        "SWITCHBAY_TAILSCALE_SYNC_PORT",
        "SWITCHBAY_TAILSCALE_PREVIEW_PORT",
        "SWITCHBAY_TAILSCALE_USERS",
    ):
        monkeypatch.delenv(key, raising=False)
    for key in _KEY_ENV:
        monkeypatch.delenv(key, raising=False)
    from switchbay import admin_policy
    admin_policy.reset_cache()
    return {"config": config, "state": state}


@pytest.fixture(autouse=True)
def _isolate_provider_discovery(monkeypatch):
    """No live keychain, CLI login, or local-server probes in the suite."""
    monkeypatch.setattr("switchbay.secrets.has", lambda *_a, **_k: False)
    monkeypatch.setattr("switchbay.secrets.get", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "switchbay.agents.orchestration_policy.list_keyed_providers",
        lambda **_k: [],
    )
    monkeypatch.setattr(
        "switchbay.llmgateway.ollama.has_key", lambda: False,
    )
    # HF cache / Ollama tag walks hang the suite when list_providers()
    # or mlx/llamacpp.has_key run. Tests that need installed weights
    # patch this symbol themselves.
    monkeypatch.setattr("switchbay.local_models.list_installed", lambda: [])
    from switchbay.agents import desk_admission as seats
    from switchbay.agents import orchestration as orch
    monkeypatch.setattr(orch, "WAIT_POLL_SEC", 0.05)
    monkeypatch.setattr(orch, "IDLE_WAIT_SEC", 0.05)
    monkeypatch.setattr(orch, "SNAPSHOT_INTERVAL_SEC", 0.05)
    monkeypatch.setattr(orch, "cleanup_retire_tasks", True)
    monkeypatch.setattr(seats, "ACQUIRE_WAIT_TIMEOUT", 0.05)
    monkeypatch.setattr("switchbay.agents.fast_lookup.lookup_retire_tasks", False)
