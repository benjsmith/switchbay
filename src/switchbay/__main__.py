"""CLI entrypoint: `switchbay serve [--workspace PATH] [--port N]`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    else:
        argv = list(argv)

    # `sync-server` owns its own flags (`--http`, `--host`, `--help`, …).
    # argparse cannot forward those through a subparser: `nargs=REMAINDER`
    # still treats option-looking tokens as unknown arguments of this
    # parser, and a leading `--` is then rejected by the nested parser.
    # Hand the rest of argv to the nested CLI before this parser runs.
    if argv[:1] == ["sync-server"]:
        from .syncserver.cli import main as sync_main
        return sync_main(argv[1:])
    if argv[:1] == ["preview"]:
        from .preview_cli import main as preview_main
        return preview_main(argv[1:])

    parser = argparse.ArgumentParser(prog="switchbay")
    sub = parser.add_subparsers(dest="cmd", required=True)

    serve = sub.add_parser("serve", help="Run the local daemon.")
    serve.add_argument(
        "--workspace",
        type=Path,
        default=Path.cwd(),
        help="Workspace folder (default: cwd).",
    )
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument(
        "--preview-port",
        type=int,
        default=None,
        help="Live Preview listener port (default: SWITCHBAY_PREVIEW_PORT or 8769).",
    )

    svc = sub.add_parser(
        "service",
        help="Manage the always-on per-user OS service (launchd / "
             "systemd --user / Windows Scheduled Task).",
    )
    svc.add_argument(
        "action",
        choices=("install", "uninstall", "start", "stop", "restart", "status"),
    )
    svc.add_argument(
        "--enterprise-user",
        action="store_true",
        help="On install, write <repo>/admin.json from the enterprise "
             "template (no /Library or ProgramData). For testers.",
    )
    svc.add_argument(
        "--no-browser",
        action="store_true",
        help="On install, skip Playwright CLI, its agent skill, and "
             "the browsers that CLI needs.",
    )

    sub.add_parser(
        "sync-server",
        help="Run the self-hosted end-to-end encrypted sync server.",
    )

    sub.add_parser(
        "preview",
        help="Print or control the Live Preview URL for a workspace.",
    )

    args = parser.parse_args(argv)

    if args.cmd == "sync-server":
        from .syncserver.cli import main as sync_main
        return sync_main([])

    if args.cmd == "serve":
        from . import admin_policy
        from . import daemon
        host, port = args.host, args.port
        if admin_policy.profile() == "enterprise":
            host = admin_policy.bind_host() or host
            p = admin_policy.bind_port()
            if p:
                port = p
            if host not in ("127.0.0.1", "::1"):
                print("enterprise policy forbids non-loopback bind")
                return 2
        return daemon.run(
            workspace=args.workspace.resolve(),
            host=host,
            port=port,
            preview_port=args.preview_port,
        )
    if args.cmd == "service":
        from . import service
        return service.run(
            args.action,
            enterprise_user=bool(getattr(args, "enterprise_user", False)),
            skip_browser=bool(getattr(args, "no_browser", False)),
        )

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
