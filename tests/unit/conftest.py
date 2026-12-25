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

import atexit
import subprocess
import sys
from pathlib import Path

import pytest

_UNIT_DIR = str(Path(__file__).resolve().parent)
if _UNIT_DIR not in sys.path:
    sys.path.insert(0, _UNIT_DIR)

import skill_process_cleanup  # noqa: E402

atexit.register(skill_process_cleanup.reap_tracked_skill_processes)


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
        "SWITCHBAY_SYNC_PORT",
    ):
        monkeypatch.delenv(key, raising=False)
    # Keep the unit suite from reading or changing a live Tailscale Serve
    # configuration. Tests that exercise Serve inject their own runner.
    monkeypatch.setattr("switchbay.tailscale_serve._read_serve_status", lambda: None)
    monkeypatch.setattr("switchbay.tailscale_serve._read_self_magic_dns_host", lambda: None)
    monkeypatch.setattr("switchbay.tailscale_serve._run_argv", lambda _argv: 127)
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


def pytest_configure(config):  # noqa: ARG001
    """Track skill spawns for the whole session.

    A per-test monkeypatch is undone before the next test, and a
    supervisor thread can still spawn after that. Session tracking
    stays installed until session-end cleanup. Killing the servers
    after every test made the next Windows health check hit a closed
    port and stall the event loop.
    """
    _install_session_tracking()


def pytest_sessionfinish(session, exitstatus):  # noqa: ARG001
    skill_process_cleanup.reap_tracked_skill_processes()


def _install_session_tracking() -> None:
    from switchbay import ce_viewer_supervisor, okstratr_supervisor

    real_ce_start = ce_viewer_supervisor.start
    real_oks_start = okstratr_supervisor.start

    def tracking_ce_start(workspace):
        skill_process_cleanup.begin_start()
        try:
            return real_ce_start(workspace)
        finally:
            skill_process_cleanup.end_start()

    def tracking_oks_start(workspace=None):
        skill_process_cleanup.begin_start()
        try:
            return real_oks_start(workspace)
        finally:
            skill_process_cleanup.end_start()

    class TrackingPopen(skill_process_cleanup.REAL_POPEN):
        def __init__(self, args, *a, **kw):
            super().__init__(args, *a, **kw)
            if _is_skill_argv(args):
                skill_process_cleanup.track_pid(self.pid)

    ce_viewer_supervisor.start = tracking_ce_start
    okstratr_supervisor.start = tracking_oks_start
    subprocess.Popen = TrackingPopen


def _is_skill_argv(argv) -> bool:
    if not argv or isinstance(argv, (str, bytes)):
        return False
    try:
        text = " ".join(str(part) for part in argv)
    except TypeError:
        return False
    return (
        "viewer_server.py" in text
        or "viewer.sh" in text
        or "okstratr" in text
    )
