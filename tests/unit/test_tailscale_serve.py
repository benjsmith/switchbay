"""Tailscale Serve plans: sync and preview, no UI, no Funnel."""

from __future__ import annotations

import pytest

from switchbay.preview_labels import DEFAULT_DAEMON_PORT, DEFAULT_PREVIEW_PORT, DEFAULT_SYNC_PORT
from switchbay.tailscale_serve import (
    DEFAULT_PREVIEW_SERVE_PORT,
    DEFAULT_SYNC_SERVE_PORT,
    LEGACY_PREVIEW_SERVE_PORT,
    PREVIEW_PORT_MIGRATION_NOTICE,
    preview_port_migration_notice,
    TailscaleFunnelRefused,
    TailscaleServeConfig,
    TailscaleServeError,
    activate_tailscale_serve,
    assert_serve_argv,
    assert_tailnet_only,
    config_from_environ,
    config_from_spec,
    deactivate_tailscale_serve,
    normalize_magic_dns_host,
    serve_plan,
    validate_serve_target,
)

HOST = "switchbay.example.ts.net"
SHARING_URL = f"https://{HOST}:8443"


def _env(**extra: str) -> dict[str, str]:
    base = {
        "SWITCHBAY_TAILSCALE_SERVE": "1",
        "SWITCHBAY_TAILSCALE_HOST": HOST,
    }
    base.update(extra)
    return base


def test_three_local_ports_are_distinct_and_preview_uses_8769():
    assert DEFAULT_DAEMON_PORT == 8765
    assert DEFAULT_SYNC_PORT == 8443
    assert DEFAULT_PREVIEW_PORT == 8769
    assert DEFAULT_PREVIEW_SERVE_PORT == 8769
    assert DEFAULT_SYNC_SERVE_PORT == 8443
    assert LEGACY_PREVIEW_SERVE_PORT == 8444
    assert len({DEFAULT_DAEMON_PORT, DEFAULT_SYNC_PORT, DEFAULT_PREVIEW_PORT}) == 3
    config = TailscaleServeConfig(magic_dns_host=HOST)
    plan = serve_plan(config)
    assert plan == [
        ["tailscale", "serve", "--bg", "--https=8769", "http://127.0.0.1:8769"],
    ]
    assert config.sync_serve_port == DEFAULT_SYNC_SERVE_PORT
    assert config.preview_serve_port == DEFAULT_PREVIEW_SERVE_PORT
    assert config.sync_origin == f"https://{HOST}:8443"
    assert config.preview_origin == f"https://{HOST}:8769"
    assert config.sync_origin != config.preview_origin
    blob = "\n".join(" ".join(command) for command in plan).lower()
    assert "funnel" not in blob
    assert "8765" not in blob
    assert "8443" not in blob
    assert "8444" not in blob
    assert plan[0][1] == "serve"
    assert plan[0][-1] == "http://127.0.0.1:8769"
    assert plan[0][-1] != "http://127.0.0.1:8765"


def test_sync_is_published_on_tailnet_8443_when_sharing_is_configured():
    config = TailscaleServeConfig(
        magic_dns_host=HOST,
        publish_preview=False,
        publish_sync=True,
    )
    plan = serve_plan(config)
    assert plan == [
        ["tailscale", "serve", "--bg", "--https=8443", "http://127.0.0.1:8443"],
    ]
    blob = "\n".join(" ".join(command) for command in plan)
    assert "8765" not in blob
    assert "8444" not in blob


def test_ports_and_forward_targets_are_configurable():
    config = TailscaleServeConfig(
        magic_dns_host=HOST,
        preview_serve_port=9444,
        sync_serve_port=9443,
        daemon_port=9000,
        local_preview_port=9010,
        local_sync_port=9011,
        publish_sync=True,
    )
    plan = serve_plan(config)
    assert plan == [
        ["tailscale", "serve", "--bg", "--https=9443", "http://127.0.0.1:9011"],
        ["tailscale", "serve", "--bg", "--https=9444", "http://127.0.0.1:9010"],
    ]
    assert "8765" not in plan[0][-1]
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
    with pytest.raises(TailscaleServeError, match="never published"):
        validate_serve_target(
            "http://127.0.0.1:8765",
            kind="ui",
            daemon_port=8765,
        )


def test_preview_serve_port_must_not_clash_with_sync():
    with pytest.raises(TailscaleServeError, match="sync Serve port"):
        TailscaleServeConfig(
            magic_dns_host=HOST,
            preview_serve_port=8443,
            sync_serve_port=8443,
        )


def test_local_ui_sync_and_preview_ports_must_stay_distinct():
    with pytest.raises(TailscaleServeError, match="daemon"):
        TailscaleServeConfig(
            magic_dns_host=HOST,
            local_sync_port=8765,
        )
    with pytest.raises(TailscaleServeError, match="preview listener"):
        TailscaleServeConfig(
            magic_dns_host=HOST,
            local_sync_port=8769,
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
            sharing_url="",
        )
    assert calls == []
    with pytest.raises(TailscaleFunnelRefused):
        assert_serve_argv(["tailscale", "funnel", "--bg", "8769"])
    with pytest.raises(TailscaleFunnelRefused):
        assert_serve_argv([
            "tailscale", "serve", "--bg", "--https=8769",
            "http://127.0.0.1:8769", "--funnel",
        ])
    with pytest.raises(TailscaleFunnelRefused):
        validate_serve_target(
            "http://127.0.0.1:8769",
            kind="funnel",
            daemon_port=8765,
        )


def test_serve_status_with_funnel_on_any_port_is_refused():
    with pytest.raises(TailscaleFunnelRefused):
        assert_tailnet_only(
            {"AllowFunnel": {f"{HOST}:8769": True}},
            preview_port=8769,
        )
    with pytest.raises(TailscaleFunnelRefused):
        assert_tailnet_only(
            {"ServeConfig": {"AllowFunnel": {f"{HOST}:8443": True}}},
            preview_port=8769,
        )
    with pytest.raises(TailscaleFunnelRefused):
        assert_tailnet_only(
            {"AllowFunnel": {"not-a-port": True}},
            preview_port=8769,
        )
    assert_tailnet_only(
        {"AllowFunnel": {f"{HOST}:443": False}, "TCP": {"8769": {"HTTPS": True}}},
        preview_port=8769,
    )
    with pytest.raises(TailscaleFunnelRefused):
        assert_tailnet_only(
            {"AllowFunnel": {f"{HOST}:443": True}},
            preview_port=8769,
        )


def test_preview_status_must_not_proxy_to_the_daemon():
    status = {
        "Web": {
            f"{HOST}:8769": {
                "Handlers": {"/": {"Proxy": "http://127.0.0.1:8765"}},
            },
        },
    }
    with pytest.raises(TailscaleServeError, match="daemon"):
        assert_tailnet_only(
            status, preview_port=8769, daemon_port=8765,
        )
    assert_tailnet_only(
        {
            "Web": {
                f"{HOST}:8769": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:8769"}},
                },
            },
        },
        preview_port=8769,
        daemon_port=8765,
    )


def test_magic_dns_host_and_remote_preview_paths():
    assert normalize_magic_dns_host("Switchbay.Example.ts.net") == HOST
    with pytest.raises(TailscaleServeError):
        normalize_magic_dns_host("evil.com")
    with pytest.raises(TailscaleServeError):
        normalize_magic_dns_host("https://switchbay.example.ts.net")
    with pytest.raises(TailscaleServeError):
        normalize_magic_dns_host("switchbay.example.ts.net:8769")
    with pytest.raises(TailscaleServeError):
        normalize_magic_dns_host("switchbay.ts.net")
    config = config_from_environ(
        {
            "SWITCHBAY_TAILSCALE_SERVE": "on",
            "SWITCHBAY_TAILSCALE_HOSTNAME": "switchbay",
            "SWITCHBAY_TAILSCALE_TAILNET": "example",
            "SWITCHBAY_TAILSCALE_UI_PORT": "8443",
            "SWITCHBAY_TAILSCALE_PREVIEW_PORT": "8769",
        },
        daemon_port=8765,
        local_preview_port=8769,
    )
    assert config is not None
    assert config.magic_dns_host == HOST
    assert config.preview_url("demo-abcd1234") == (
        f"https://{HOST}:8769/demo-abcd1234/"
    )
    assert config.preview_url("demo-abcd1234", "default") == (
        f"https://{HOST}:8769/demo-abcd1234/"
    )
    assert config.preview_url("demo-abcd1234", "telemetry") == (
        f"https://{HOST}:8769/demo-abcd1234/_sb/telemetry/"
    )
    assert config_from_environ({"SWITCHBAY_TAILSCALE_SERVE": "0"}) is None
    with pytest.raises(TailscaleServeError):
        config_from_environ({
            "SWITCHBAY_TAILSCALE_SERVE": "1",
            "SWITCHBAY_TAILSCALE_PREVIEW_PORT": "nope",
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


def test_activate_publishes_preview_and_does_not_publish_sync_without_sharing():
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
        sharing_url="",
    )
    assert inactive is not None and inactive.active is False
    assert calls == []

    published = {"on": False}

    def status_after_apply():
        if published["on"]:
            return {"AllowFunnel": {f"{HOST}:8769": True}}
        return {
            "Web": {
                f"{HOST}:8443": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:8443"}},
                },
            },
        }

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
        sharing_url="",
    )
    assert torn_down is not None and torn_down.active is False
    assert calls[-1] == ["tailscale", "serve", "--https=8769", "off"]
    assert all("--https=8443" not in command for command in calls)
    assert all("funnel" not in part.lower() for command in calls for part in command)

    calls.clear()
    active = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env=_env(),
        run=run,
        status_reader=lambda: {
            "TCP": {"8443": {"HTTPS": True}, "8769": {"HTTPS": True}},
            "Web": {
                f"{HOST}:8443": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:8443"}},
                },
                f"{HOST}:8769": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:8769"}},
                },
            },
        },
        sharing_url="",
    )
    assert active is not None and active.active is True
    assert active.sync_published is False
    assert active.preview_origin == f"https://{HOST}:8769"
    assert calls == [
        ["tailscale", "serve", "--bg", "--https=8769", "http://127.0.0.1:8769"],
    ]
    assert all("8765" not in command[-1] for command in calls)

    missing = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env=_env(),
        run=lambda _argv: 127,
        status_reader=lambda: {},
        sharing_url="",
    )
    assert missing is not None and missing.active is False


def test_activate_publishes_sync_only_when_sharing_is_configured():
    calls: list[list[str]] = []

    def run(argv: list[str]) -> int:
        assert_serve_argv(argv)
        calls.append(list(argv))
        return 0

    unpublished = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env={"SWITCHBAY_TAILSCALE_HOST": HOST},
        run=run,
        status_reader=lambda: {},
        sharing_url="",
    )
    assert unpublished is None
    assert calls == []

    published = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env={"SWITCHBAY_TAILSCALE_HOST": HOST},
        run=run,
        status_reader=lambda: {
            "Web": {
                f"{HOST}:8443": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:8443"}},
                },
            },
        },
        sharing_url=SHARING_URL,
    )
    assert published is not None and published.sync_published is True
    assert published.active is False
    assert calls == [
        ["tailscale", "serve", "--bg", "--https=8443", "http://127.0.0.1:8443"],
    ]
    assert all("8765" not in " ".join(command) for command in calls)

    calls.clear()
    ephemeral_preview = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=0,
        env={"SWITCHBAY_TAILSCALE_HOST": HOST},
        run=run,
        status_reader=lambda: {
            "Web": {
                f"{HOST}:8443": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:8443"}},
                },
            },
        },
        sharing_url=SHARING_URL,
    )
    assert ephemeral_preview is not None and ephemeral_preview.sync_published is True
    assert ephemeral_preview.active is False

    calls.clear()
    other_host = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env={"SWITCHBAY_TAILSCALE_HOST": HOST},
        run=run,
        status_reader=lambda: {},
        sharing_url="https://other.example.ts.net:8443",
    )
    assert other_host is None
    assert calls == []

    calls.clear()
    unknown_host = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env={},
        run=run,
        status_reader=lambda: {},
        sharing_url="https://other.example.ts.net:8443",
        self_host_reader=lambda: None,
    )
    assert unknown_host is None
    assert calls == []


def test_own_tailnet_sharing_url_publishes_without_host_variable():
    calls: list[list[str]] = []
    published = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env={},
        run=lambda argv: calls.append(list(argv)) or 0,
        status_reader=lambda: {
            "Web": {
                f"{HOST}:8443": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:8443"}},
                },
            },
        },
        sharing_url=SHARING_URL,
        self_host_reader=lambda: HOST,
    )
    assert published is not None and published.sync_published is True
    assert published.active is False
    assert calls == [
        ["tailscale", "serve", "--bg", "--https=8443", "http://127.0.0.1:8443"],
    ]
    assert all("8765" not in " ".join(command) for command in calls)


def test_another_machines_tailnet_sharing_url_does_not_publish_local_sync():
    calls: list[list[str]] = []
    result = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env={},
        run=lambda argv: calls.append(list(argv)) or 0,
        status_reader=lambda: {},
        sharing_url="https://other.example.ts.net:8443",
        self_host_reader=lambda: HOST,
    )
    assert result is None
    assert calls == []


def test_locally_saved_loopback_sharing_url_publishes_when_this_machine_knows_its_name():
    for sharing_url in (
        "http://127.0.0.1:8443",
        "http://localhost:8443",
        "http://[::1]:8443",
    ):
        calls: list[list[str]] = []
        result = activate_tailscale_serve(
            daemon_port=8765,
            local_preview_port=8769,
            env={},
            run=lambda argv, calls=calls: calls.append(list(argv)) or 0,
            status_reader=lambda: {
                "Web": {
                    f"{HOST}:8443": {
                        "Handlers": {"/": {"Proxy": "http://127.0.0.1:8443"}},
                    },
                },
            },
            sharing_url=sharing_url,
            sharing_origin="settings",
            self_host_reader=lambda: HOST,
        )
        assert result is not None and result.sync_published is True
        assert calls == [
            ["tailscale", "serve", "--bg", "--https=8443", "http://127.0.0.1:8443"],
        ]


def test_invite_loopback_sharing_url_does_not_publish_even_when_this_machine_knows_its_name():
    for sharing_url in (
        "http://127.0.0.1:8443",
        "http://localhost:8443",
        "http://[::1]:8443",
    ):
        calls: list[list[str]] = []
        result = activate_tailscale_serve(
            daemon_port=8765,
            local_preview_port=8769,
            env={},
            run=lambda argv, calls=calls: calls.append(list(argv)) or 0,
            status_reader=lambda: {},
            sharing_url=sharing_url,
            sharing_origin="invite",
            self_host_reader=lambda: HOST,
        )
        assert result is None
        assert calls == []
        assert all("--bg" not in command for command in calls)

    calls = []
    unpublished = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env={},
        run=lambda argv: calls.append(list(argv)) or 0,
        status_reader=lambda: {},
        sharing_url="http://127.0.0.1:8443",
        sharing_origin="settings",
        self_host_reader=lambda: None,
    )
    assert unpublished is None
    assert calls == []


def test_activate_refuses_to_replace_a_foreign_preview_mapping():
    calls: list[list[str]] = []
    refused = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env=_env(),
        run=lambda argv: calls.append(list(argv)) or 0,
        status_reader=lambda: {
            "Web": {
                f"{HOST}:8769": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:9999"}},
                },
            },
        },
        sharing_url="",
    )
    assert refused is not None and refused.active is False
    assert calls == []


def test_leftover_ui_mapping_on_8443_is_replaced_with_sync_when_sharing():
    calls: list[list[str]] = []
    status = {
        "Web": {
            f"{HOST}:8443": {
                "Handlers": {"/": {"Proxy": "http://127.0.0.1:8765"}},
            },
        },
    }

    def run(argv: list[str]) -> int:
        calls.append(list(argv))
        if argv[-1] != "off":
            status["Web"][f"{HOST}:8443"] = {
                "Handlers": {"/": {"Proxy": argv[-1]}},
            }
        return 0

    published = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env={"SWITCHBAY_TAILSCALE_HOST": HOST},
        run=run,
        status_reader=lambda: status,
        sharing_url=SHARING_URL,
    )
    assert published is not None and published.sync_published is True
    assert ["tailscale", "serve", "--bg", "--https=8443", "http://127.0.0.1:8443"] in calls
    assert all(command[-1] != "http://127.0.0.1:8765" for command in calls)


def test_leftover_ui_mapping_on_8443_is_turned_off_when_sharing_is_off():
    calls: list[list[str]] = []
    activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env={},
        run=lambda argv: calls.append(list(argv)) or 0,
        status_reader=lambda: {
            "Web": {
                f"{HOST}:8443": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:8765"}},
                },
            },
        },
        sharing_url="",
    )
    assert calls == [["tailscale", "serve", "--https=8443", "off"]]


def test_existing_sync_mapping_on_8443_is_left_alone():
    calls: list[list[str]] = []
    published = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env={"SWITCHBAY_TAILSCALE_HOST": HOST},
        run=lambda argv: calls.append(list(argv)) or 0,
        status_reader=lambda: {
            "Web": {
                f"{HOST}:8443": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:8443"}},
                },
            },
        },
        sharing_url=SHARING_URL,
    )
    assert published is not None and published.sync_published is True
    assert calls == [
        ["tailscale", "serve", "--bg", "--https=8443", "http://127.0.0.1:8443"],
    ]


def test_foreign_mapping_on_8443_is_refused():
    calls: list[list[str]] = []
    refused = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env={"SWITCHBAY_TAILSCALE_HOST": HOST},
        run=lambda argv: calls.append(list(argv)) or 0,
        status_reader=lambda: {
            "Web": {
                f"{HOST}:8443": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:9999"}},
                },
            },
        },
        sharing_url=SHARING_URL,
    )
    assert refused is not None and refused.sync_published is False
    assert calls == []


def test_leftover_ui_mapping_on_custom_ui_port_is_turned_off():
    calls: list[list[str]] = []
    activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env={"SWITCHBAY_TAILSCALE_UI_PORT": "9443"},
        run=lambda argv: calls.append(list(argv)) or 0,
        status_reader=lambda: {
            "Web": {
                f"{HOST}:9443": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:8765"}},
                },
            },
        },
        sharing_url="",
    )
    assert calls == [["tailscale", "serve", "--https=9443", "off"]]


def test_legacy_preview_mapping_on_8444_is_migrated_and_noticed():
    calls: list[list[str]] = []
    status = {
        "Web": {
            f"{HOST}:8444": {
                "Handlers": {"/": {"Proxy": "http://127.0.0.1:8769"}},
            },
        },
    }

    def run(argv: list[str]) -> int:
        calls.append(list(argv))
        if argv[-1] == "off" and "--https=8444" in argv:
            status["Web"].pop(f"{HOST}:8444", None)
        elif argv[-1] != "off":
            port = argv[3].split("=", 1)[1]
            status["Web"][f"{HOST}:{port}"] = {
                "Handlers": {"/": {"Proxy": argv[-1]}},
            }
        return 0

    published = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env=_env(),
        run=run,
        status_reader=lambda: status,
        sharing_url="",
    )
    assert published is not None and published.active is True
    assert published.preview_origin == f"https://{HOST}:8769"
    assert ["tailscale", "serve", "--bg", "--https=8769", "http://127.0.0.1:8769"] in calls
    assert ["tailscale", "serve", "--https=8444", "off"] in calls
    assert published.notices == (PREVIEW_PORT_MIGRATION_NOTICE,)
    assert "8769" in PREVIEW_PORT_MIGRATION_NOTICE
    assert "8444" in PREVIEW_PORT_MIGRATION_NOTICE


def test_foreign_8444_mapping_is_not_removed_during_preview_publish():
    calls: list[list[str]] = []
    published = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env=_env(),
        run=lambda argv: calls.append(list(argv)) or 0,
        status_reader=lambda: {
            "Web": {
                f"{HOST}:8444": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:9999"}},
                },
                f"{HOST}:8769": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:8769"}},
                },
            },
        },
        sharing_url="",
    )
    assert published is not None and published.active is True
    assert all("--https=8444" not in command for command in calls)
    assert published.notices == ()


def test_deactivate_does_not_turn_off_a_foreign_mapping():
    calls: list[list[str]] = []
    deactivate_tailscale_serve(
        TailscaleServeConfig(
            magic_dns_host=HOST,
            active=True,
            sync_published=True,
        ),
        run=lambda argv: calls.append(list(argv)) or 0,
        status_reader=lambda: {
            "Web": {
                f"{HOST}:8769": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:9999"}},
                },
                f"{HOST}:8443": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:8888"}},
                },
            },
        },
    )
    assert calls == []


def _funnel_ui_status(port: int) -> dict:
    return {
        "AllowFunnel": {f"{HOST}:{port}": True},
        "Web": {
            f"{HOST}:{port}": {
                "Handlers": {"/": {"Proxy": "http://127.0.0.1:8765"}},
            },
        },
    }


def test_funnel_still_turns_off_leftover_ui_mappings():
    cases = [
        ({}, "", 8443),
        ({"SWITCHBAY_TAILSCALE_HOST": HOST}, SHARING_URL, 8443),
        (_env(), "", 8444),
        ({"SWITCHBAY_TAILSCALE_UI_PORT": "9443"}, "", 9443),
        (_env(), SHARING_URL, 8443),
    ]
    for env, sharing_url, port in cases:
        calls: list[list[str]] = []
        result = activate_tailscale_serve(
            daemon_port=8765,
            local_preview_port=8769,
            env=env,
            run=lambda argv, calls=calls: calls.append(list(argv)) or 0,
            status_reader=lambda port=port: _funnel_ui_status(port),
            sharing_url=sharing_url,
        )
        if sharing_url or env.get("SWITCHBAY_TAILSCALE_SERVE"):
            assert result is not None and result.active is False
            assert result.sync_published is False
        else:
            assert result is None
        assert calls == [["tailscale", "serve", f"--https={port}", "off"]]
        assert all("--bg" not in command for command in calls)
        assert all("funnel" not in part.lower() for command in calls for part in command)
        assert all(command[-1] != "http://127.0.0.1:8765" for command in calls)


def test_leftover_ui_is_turned_off_before_a_foreign_preview_refuse():
    calls: list[list[str]] = []
    refused = activate_tailscale_serve(
        daemon_port=8765,
        local_preview_port=8769,
        env=_env(),
        run=lambda argv: calls.append(list(argv)) or 0,
        status_reader=lambda: {
            "Web": {
                f"{HOST}:8443": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:8765"}},
                },
                f"{HOST}:8769": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:9999"}},
                },
            },
        },
        sharing_url=SHARING_URL,
    )
    assert refused is not None and refused.active is False
    assert refused.sync_published is False
    assert ["tailscale", "serve", "--https=8443", "off"] in calls
    assert all("--bg" not in command for command in calls)


def test_deactivate_leaves_mappings_alone_when_status_cannot_be_read():
    calls: list[list[str]] = []
    deactivate_tailscale_serve(
        TailscaleServeConfig(
            magic_dns_host=HOST,
            active=True,
            sync_published=True,
        ),
        run=lambda argv: calls.append(list(argv)) or 0,
        status_reader=lambda: None,
    )
    assert calls == []


def test_migration_notice_uses_the_configured_preview_port():
    notice = preview_port_migration_notice(8444, 9444)
    assert "8444" in notice
    assert "9444" in notice
    assert "8769" not in notice
