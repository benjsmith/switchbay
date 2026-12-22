"""Tailscale Serve plans: second preview port, no Funnel, no daemon forward."""

from __future__ import annotations

import pytest

from switchbay.tailscale_serve import (
    DEFAULT_PREVIEW_SERVE_PORT,
    DEFAULT_UI_SERVE_PORT,
    TailscaleFunnelRefused,
    TailscaleServeConfig,
    TailscaleServeError,
    activate_tailscale_serve,
    assert_serve_argv,
    assert_tailnet_only,
    config_from_environ,
    config_from_spec,
    normalize_magic_dns_host,
    serve_plan,
    validate_serve_target,
)

HOST = "switchbay.example.ts.net"


def _env(**extra: str) -> dict[str, str]:
    base = {
        "SWITCHBAY_TAILSCALE_SERVE": "1",
        "SWITCHBAY_TAILSCALE_HOST": HOST,
    }
    base.update(extra)
    return base


def test_default_plan_uses_two_tailnet_ports_and_never_funnel():
    config = TailscaleServeConfig(magic_dns_host=HOST)
    plan = serve_plan(config)
    assert plan == [
        ["tailscale", "serve", "--bg", "--https=8443", "http://127.0.0.1:8765"],
        ["tailscale", "serve", "--bg", "--https=8444", "http://127.0.0.1:8769"],
    ]
    assert config.ui_port == DEFAULT_UI_SERVE_PORT
    assert config.preview_serve_port == DEFAULT_PREVIEW_SERVE_PORT
    assert config.ui_origin == f"https://{HOST}:8443"
    assert config.preview_origin == f"https://{HOST}:8444"
    assert config.ui_origin != config.preview_origin
    blob = "\n".join(" ".join(command) for command in plan).lower()
    assert "funnel" not in blob
    assert plan[0][1] == "serve"
    assert plan[1][1] == "serve"
    assert plan[1][-1] == "http://127.0.0.1:8769"
    assert plan[1][-1] != "http://127.0.0.1:8765"


def test_ports_and_forward_targets_are_configurable():
    config = TailscaleServeConfig(
        magic_dns_host=HOST,
        ui_port=9443,
        preview_serve_port=9444,
        daemon_port=9000,
        local_preview_port=9010,
    )
    plan = serve_plan(config)
    assert plan[0] == ["tailscale", "serve", "--bg", "--https=9443", "http://127.0.0.1:9000"]
    assert plan[1] == ["tailscale", "serve", "--bg", "--https=9444", "http://127.0.0.1:9010"]
    assert "8765" not in plan[1][-1]
    assert config.preview_url("demo-abcd1234") == (
        "https://switchbay.example.ts.net:9444/demo-abcd1234/"
    )
    assert config.preview_url("demo-abcd1234", "telemetry") == (
        "https://switchbay.example.ts.net:9444/demo-abcd1234/_sb/telemetry/"
    )


def test_preview_serve_refuses_to_forward_to_the_daemon():
    with pytest.raises(TailscaleServeError, match="daemon"):
        TailscaleServeConfig(
            magic_dns_host=HOST,
            daemon_port=8765,
            local_preview_port=8765,
        )
    with pytest.raises(TailscaleServeError, match="daemon"):
        validate_serve_target(
            "http://127.0.0.1:8765",
            kind="preview",
            daemon_port=8765,
        )
    with pytest.raises(TailscaleServeError, match="127.0.0.1"):
        validate_serve_target(
            "http://100.64.0.1:8769",
            kind="preview",
            daemon_port=8765,
        )
    ui = validate_serve_target(
        "http://127.0.0.1:8765",
        kind="ui",
        daemon_port=8765,
    )
    assert ui == "http://127.0.0.1:8765"


def test_serve_ports_must_be_different_origins():
    with pytest.raises(TailscaleServeError, match="different browser origins"):
        TailscaleServeConfig(
            magic_dns_host=HOST,
            ui_port=8443,
            preview_serve_port=8443,
        )


def test_funnel_configuration_is_refused_before_any_command():
    calls: list[list[str]] = []

    def run(argv: list[str]) -> int:
        calls.append(argv)
        return 0

    with pytest.raises(TailscaleFunnelRefused):
        config_from_environ({"SWITCHBAY_TAILSCALE_FUNNEL": "1"})
    with pytest.raises(TailscaleFunnelRefused):
        config_from_environ({
            "SWITCHBAY_TAILSCALE_SERVE": "0",
            "SWITCHBAY_TAILSCALE_FUNNEL": "yes",
        })
    with pytest.raises(TailscaleFunnelRefused):
        config_from_spec({"host": HOST, "funnel": True})
    with pytest.raises(TailscaleFunnelRefused):
        config_from_spec({"host": HOST, "allow_funnel": "on"})
    with pytest.raises(TailscaleFunnelRefused):
        activate_tailscale_serve(
            daemon_port=8765,
            local_preview_port=8769,
            env=_env(SWITCHBAY_TAILSCALE_FUNNEL="true"),
            run=run,
            status_reader=lambda: {},
        )
    assert calls == []
    with pytest.raises(TailscaleFunnelRefused):
        assert_serve_argv(["tailscale", "funnel", "--bg", "8444"])
    with pytest.raises(TailscaleFunnelRefused):
        assert_serve_argv([
            "tailscale", "serve", "--bg", "--https=8444",
            "http://127.0.0.1:8769", "--funnel",
        ])
    with pytest.raises(TailscaleFunnelRefused):
        validate_serve_target(
            "http://127.0.0.1:8769",
            kind="funnel",
            daemon_port=8765,
        )


def test_serve_status_with_funnel_on_either_port_is_refused():
    with pytest.raises(TailscaleFunnelRefused):
        assert_tailnet_only(
            {"AllowFunnel": {f"{HOST}:8444": True}},
            ui_port=8443,
            preview_port=8444,
        )
    with pytest.raises(TailscaleFunnelRefused):
        assert_tailnet_only(
            {"ServeConfig": {"AllowFunnel": {f"{HOST}:8443": True}}},
            ui_port=8443,
            preview_port=8444,
        )
    with pytest.raises(TailscaleFunnelRefused):
        assert_tailnet_only(
            {"AllowFunnel": {"not-a-port": True}},
            ui_port=8443,
            preview_port=8444,
        )
    assert_tailnet_only(
        {"AllowFunnel": {f"{HOST}:443": False}, "TCP": {"8444": {"HTTPS": True}}},
        ui_port=8443,
        preview_port=8444,
    )
    with pytest.raises(TailscaleFunnelRefused):
        assert_tailnet_only(
            {"AllowFunnel": {f"{HOST}:443": True}},
            ui_port=8443,
            preview_port=8444,
        )


def test_preview_status_must_not_proxy_to_the_daemon():
    status = {
        "Web": {
            f"{HOST}:8444": {
                "Handlers": {"/": {"Proxy": "http://127.0.0.1:8765"}},
            },
        },
    }
    with pytest.raises(TailscaleServeError, match="daemon"):
        assert_tailnet_only(
            status, ui_port=8443, preview_port=8444, daemon_port=8765,
        )
    assert_tailnet_only(
        {
            "Web": {
                f"{HOST}:8444": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:8769"}},
                },
            },
        },
        ui_port=8443,
        preview_port=8444,
        daemon_port=8765,
    )


def test_magic_dns_host_and_remote_preview_paths():
    assert normalize_magic_dns_host("Switchbay.Example.ts.net") == HOST
    with pytest.raises(TailscaleServeError):
        normalize_magic_dns_host("evil.com")
    with pytest.raises(TailscaleServeError):
        normalize_magic_dns_host("https://switchbay.example.ts.net")
    with pytest.raises(TailscaleServeError):
        normalize_magic_dns_host("switchbay.example.ts.net:8444")
    with pytest.raises(TailscaleServeError):
        normalize_magic_dns_host("switchbay.ts.net")
    config = config_from_environ(
        {
            "SWITCHBAY_TAILSCALE_SERVE": "on",
            "SWITCHBAY_TAILSCALE_HOSTNAME": "switchbay",
            "SWITCHBAY_TAILSCALE_TAILNET": "example",
            "SWITCHBAY_TAILSCALE_UI_PORT": "8443",
            "SWITCHBAY_TAILSCALE_PREVIEW_PORT": "8444",
        },
        daemon_port=8765,
        local_preview_port=8769,
    )
    assert config is not None
    assert config.magic_dns_host == HOST
    assert config.preview_url("demo-abcd1234") == (
        f"https://{HOST}:8444/demo-abcd1234/"
    )
    assert config.preview_url("demo-abcd1234", "default") == (
        f"https://{HOST}:8444/demo-abcd1234/"
    )
    assert config.preview_url("demo-abcd1234", "telemetry") == (
        f"https://{HOST}:8444/demo-abcd1234/_sb/telemetry/"
    )
    assert config_from_environ({"SWITCHBAY_TAILSCALE_SERVE": "0"}) is None
    with pytest.raises(TailscaleServeError):
        config_from_environ({
            "SWITCHBAY_TAILSCALE_SERVE": "1",
            "SWITCHBAY_TAILSCALE_UI_PORT": "nope",
        })
    with pytest.raises(TailscaleServeError, match="ephemeral port 0"):
        config_from_environ(
            _env(),
            daemon_port=8765,
            local_preview_port=0,
        )
    allowed = config_from_environ(
        _env(SWITCHBAY_TAILSCALE_USERS="ada@example.com, Grace@github"),
        daemon_port=8765,
        local_preview_port=8769,
    )
    assert allowed is not None
    assert allowed.allowed_users == ("ada@example.com", "grace@github")


def test_activate_applies_serve_and_stays_inactive_when_funnel_is_already_on():
    calls: list[list[str]] = []

    def run(argv: list[str]) -> int:
        assert_serve_argv(argv)
        calls.append(list(argv))
        return 0

    inactive = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env=_env(),
        run=run,
        status_reader=lambda: {"AllowFunnel": {f"{HOST}:8443": True}},
    )
    assert inactive is not None and inactive.active is False
    assert calls == []

    published = {"on": False}

    def status_after_apply():
        if published["on"]:
            return {"AllowFunnel": {f"{HOST}:8444": True}}
        return {}

    def run_and_publish(argv: list[str]) -> int:
        assert_serve_argv(argv)
        calls.append(list(argv))
        if argv[-1] != "off":
            published["on"] = True
        return 0

    torn_down = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env=_env(),
        run=run_and_publish,
        status_reader=status_after_apply,
    )
    assert torn_down is not None and torn_down.active is False
    assert calls[-2:] == [
        ["tailscale", "serve", "--https=8443", "off"],
        ["tailscale", "serve", "--https=8444", "off"],
    ]
    assert all("funnel" not in part.lower() for command in calls for part in command)

    active = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env=_env(),
        run=run,
        status_reader=lambda: {
            "TCP": {"8443": {"HTTPS": True}, "8444": {"HTTPS": True}},
            "Web": {
                f"{HOST}:8444": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:8769"}},
                },
            },
        },
    )
    assert active is not None and active.active is True
    assert active.preview_origin == f"https://{HOST}:8444"

    missing = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env=_env(),
        run=lambda _argv: 127,
        status_reader=lambda: {},
    )
    assert missing is not None and missing.active is False
