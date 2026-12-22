"""Keep the CE HTML viewer alive for Switchbay proxied Graph embeds.

When ``proxied_skill_embeds`` is on, Graph loads CE through ``/embed/ce/*``.
That requires a long-lived CE ``viewer.sh serve`` on loopback. This module
starts it, health-checks it, and restarts it if it dies. Optional wiki
mtime polling triggers ``viewer.sh build`` so the served bundle tracks
wiki edits (reload still needed in the Phase 4a HTML panel).

The viewer is bound to one workspace at a time. ``start(workspace)``
retargets (stop + serve) when healthy but bound to a different tip so
``/embed/ce/`` always follows the active workspace.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import urlopen

from . import app_settings, cebridge, embed_proxy

log = logging.getLogger("switchbay.ce_viewer_supervisor")

_PID_NAME = "ce-viewer.pid"
_LOG_NAME = "ce-viewer.log"
_WS_NAME = "ce-viewer.workspace"
_HEALTH_PATH = "/"
_POLL_SEC = 5.0
_WIKI_POLL_SEC = 3.0

# Contract C1 wiki_build + CE state (module-level; supervisor updates).
_CE_STATE: dict[str, str] = {"state": "stopped", "detail": ""}
_WIKI_BUILD: dict[str, object] = {
    "state": "idle",  # idle|building|failed
    "pages": None,
    "detail": "",
}

_start_lock = threading.Lock()


def _set_ce_state(state: str, detail: str = "") -> None:
    _CE_STATE["state"] = state
    _CE_STATE["detail"] = detail


def _set_wiki_build(state: str, *, pages=None, detail: str = "") -> None:
    _WIKI_BUILD["state"] = state
    _WIKI_BUILD["pages"] = pages
    _WIKI_BUILD["detail"] = detail


def contract_slice(workspace: Path | None = None) -> dict[str, Any]:
    """C1 status slice for CE."""
    healthy = is_healthy()
    pid = _read_pid()
    if healthy:
        state = "healthy"
        detail = _CE_STATE.get("detail") or "up"
    elif _CE_STATE.get("state") == "starting":
        state = "starting"
        detail = _CE_STATE.get("detail") or "starting"
    elif pid and _pid_alive(pid):
        state = "unhealthy"
        detail = _CE_STATE.get("detail") or "process up but health failing"
    elif _CE_STATE.get("state") == "unhealthy":
        state = "unhealthy"
        detail = _CE_STATE.get("detail") or "unhealthy"
    else:
        state = "stopped"
        detail = _CE_STATE.get("detail") or "stopped"
    return {"state": state, "url": upstream_base(), "detail": detail}


def wiki_build_slice() -> dict[str, Any]:
    """C1 wiki_build slice."""
    return {
        "state": str(_WIKI_BUILD.get("state") or "idle"),
        "pages": _WIKI_BUILD.get("pages"),
        "detail": str(_WIKI_BUILD.get("detail") or ""),
    }



def _state_dir() -> Path:
    """Where the pid, log and bound-workspace files live. Pure: status
    reads must not create it; the code that writes there calls
    _ensure_state_dir first."""
    return Path.home() / ".local" / "state" / "switchbay"


def _ensure_state_dir() -> Path:
    d = _state_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def pid_path() -> Path:
    return _state_dir() / _PID_NAME


def log_path() -> Path:
    return _state_dir() / _LOG_NAME


def workspace_state_path() -> Path:
    return _state_dir() / _WS_NAME


def bound_workspace() -> Path | None:
    """Workspace the running CE viewer was last successfully started for."""
    p = workspace_state_path()
    if not p.is_file():
        return None
    try:
        raw = p.read_text(encoding="utf-8").strip()
        return Path(raw).expanduser().resolve() if raw else None
    except OSError:
        return None


def _set_bound_workspace(workspace: Path | None) -> None:
    p = workspace_state_path()
    if workspace is None:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
        return
    try:
        _ensure_state_dir()
        p.write_text(
            str(Path(workspace).expanduser().resolve()) + "\n",
            encoding="utf-8",
        )
    except OSError as e:
        log.warning("could not write ce-viewer workspace: %s", e)


def upstream_base() -> str:
    return embed_proxy.ce_upstream()


def upstream_port() -> int:
    u = urlparse(upstream_base())
    if u.port:
        return int(u.port)
    return 443 if u.scheme == "https" else 80


def health_url() -> str:
    return upstream_base().rstrip("/") + _HEALTH_PATH


def is_healthy(*, timeout: float = 2.0) -> bool:
    try:
        with urlopen(health_url(), timeout=timeout) as resp:  # noqa: S310 — loopback only
            return 200 <= int(getattr(resp, "status", 200)) < 500
    except (URLError, OSError, TimeoutError, ValueError):
        return False


def _read_pid() -> int | None:
    p = pid_path()
    if not p.is_file():
        return None
    try:
        raw = p.read_text(encoding="utf-8").strip()
        return int(raw) if raw else None
    except (OSError, ValueError):
        return None


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _public_base() -> str:
    # Match embed proxy prefix so asset URLs work under /embed/ce/.
    return (os.environ.get("CE_PUBLIC_BASE") or "/embed/ce").rstrip("/") or "/embed/ce"


def bundle_ready(workspace: Path) -> bool:
    """True when the wiki-view cache can be served as is, without a build.

    The bundle must also be at least as new as the wiki: a workspace that
    changed while another one was active would otherwise come back with a
    stale Graph after a switch.
    """
    out = cebridge.output_dir(Path(workspace))
    data = out / "data.json"
    if not ((out / "index.html").is_file() and data.is_file()):
        return False
    try:
        built = data.stat().st_mtime
    except OSError:
        return False
    return _wiki_mtime(Path(workspace)) <= built


def _spawn_argv(workspace: Path, port: int) -> tuple[list[str], str]:
    """Return (argv, mode) for CE serve. Prefer serve-only when cache exists."""
    script_dir = cebridge.ce_root() / "scripts"
    if bundle_ready(workspace):
        server = script_dir / "viewer_server.py"
        bundle = cebridge.output_dir(workspace)
        # Match viewer.sh: uv run --no-project python3 viewer_server.py …
        return (
            [
                "uv",
                "run",
                "--no-project",
                "python3",
                str(server),
                str(bundle),
                str(workspace),
                str(port),
            ],
            "serve_only",
        )
    script = script_dir / "viewer.sh"
    return (["bash", str(script), "serve", str(port)], "build_and_serve")


def start(workspace: Path) -> dict[str, Any]:
    """Start CE viewer for ``workspace``. Retargets if healthy but mistargeted."""
    from . import project_kg
    workspace = Path(workspace).expanduser().resolve()
    try:
        workspace = project_kg.ce_workspace(workspace)
    except project_kg.ProjectKgError:
        pass
    with _start_lock:
        return _start_unlocked(workspace)


def _start_unlocked(workspace: Path) -> dict[str, Any]:
    retargeted = False
    if is_healthy():
        bound = bound_workspace()
        if bound is not None and bound == workspace:
            _set_ce_state("healthy", "already running")
            return {
                "ok": True,
                "already_running": True,
                "retargeted": False,
                "healthy": True,
                "url": upstream_base(),
                "port": upstream_port(),
                "pid": _read_pid(),
                "workspace": str(workspace),
            }
        # Healthy but bound elsewhere (or unknown) — stop then re-serve.
        log.info(
            "CE viewer retarget %s → %s",
            bound if bound is not None else "(unknown)",
            workspace,
        )
        stop()
        retargeted = True
        # Brief pause so the port is free before re-bind.
        time.sleep(0.3)

    if not cebridge.has_wiki(workspace):
        return {
            "ok": False,
            "error": f"no wiki/ under workspace {workspace}",
            "hint": "Open a CE wiki workspace or run curiosity-engine setup.",
        }

    script = cebridge.ce_root() / "scripts" / "viewer.sh"
    if not script.is_file():
        return {
            "ok": False,
            "error": f"viewer.sh not found under {cebridge.ce_root()}",
            "hint": "Install CE skill or set SWITCHBAY_CE_ROOT.",
        }
    server_py = cebridge.ce_root() / "scripts" / "viewer_server.py"
    if not server_py.is_file():
        return {
            "ok": False,
            "error": f"viewer_server.py not found under {cebridge.ce_root()}",
            "hint": "Install CE skill or set SWITCHBAY_CE_ROOT.",
        }

    port = upstream_port()
    # Drop stale pid if process is gone.
    old = _read_pid()
    if old and not _pid_alive(old):
        try:
            pid_path().unlink(missing_ok=True)
        except OSError:
            pass

    argv, mode = _spawn_argv(workspace, port)
    _set_ce_state("starting", f"spawning CE viewer ({mode})")
    env = os.environ.copy()
    env["CE_PUBLIC_BASE"] = _public_base()
    # Prefer the same CE root Switchbay already resolved.
    env.setdefault("SWITCHBAY_CE_ROOT", str(cebridge.ce_root()))

    _ensure_state_dir()
    logf = log_path().open("a", encoding="utf-8")
    try:
        proc = subprocess.Popen(  # noqa: S603
            argv,
            cwd=str(workspace),
            env=env,
            stdout=logf,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as e:
        logf.close()
        return {"ok": False, "error": f"failed to spawn viewer: {e}"}

    try:
        pid_path().write_text(str(proc.pid) + "\n", encoding="utf-8")
    except OSError as e:
        log.warning("could not write ce-viewer pid: %s", e)

    # Wait briefly for bind.
    deadline = time.time() + 12.0
    while time.time() < deadline:
        if is_healthy():
            _set_bound_workspace(workspace)
            _set_ce_state("healthy", f"up ({mode})")
            return {
                "ok": True,
                "already_running": False,
                "retargeted": retargeted,
                "healthy": True,
                "url": upstream_base(),
                "port": port,
                "pid": proc.pid,
                "workspace": str(workspace),
                "mode": mode,
                "log": str(log_path()),
            }
        if proc.poll() is not None:
            return {
                "ok": False,
                "error": f"viewer exited early code={proc.returncode}",
                "log": str(log_path()),
                "mode": mode,
            }
        time.sleep(0.4)

    return {
        "ok": False,
        "error": "viewer started but health check timed out",
        "pid": proc.pid,
        "log": str(log_path()),
        "url": upstream_base(),
        "mode": mode,
    }


def stop() -> dict[str, Any]:
    pid = _read_pid()
    if not pid:
        _set_bound_workspace(None)
        return {"ok": True, "stopped": False, "note": "no pid file"}
    # Spawn used start_new_session=True → pid is session/pgid leader.
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError as e:
            pid_path().unlink(missing_ok=True)
            _set_bound_workspace(None)
            return {"ok": True, "stopped": False, "note": f"pid gone: {e}"}
    deadline = time.time() + 5.0
    while time.time() < deadline and _pid_alive(pid):
        time.sleep(0.2)
    if _pid_alive(pid):
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    pid_path().unlink(missing_ok=True)
    _set_bound_workspace(None)
    _set_ce_state("stopped", "stopped")
    return {"ok": True, "stopped": True, "pid": pid}


def status(workspace: Path | None = None) -> dict[str, Any]:
    pid = _read_pid()
    bound = bound_workspace()
    return {
        "ok": True,
        "healthy": is_healthy(),
        "url": upstream_base(),
        "port": upstream_port(),
        "pid": pid,
        "pid_alive": _pid_alive(pid) if pid else False,
        "public_base": _public_base(),
        "ce_root": str(cebridge.ce_root()),
        "workspace": str(workspace) if workspace else None,
        "bound_workspace": str(bound) if bound else None,
        "proxied_skill_embeds": app_settings.get_proxied_skill_embeds(),
        "log": str(log_path()),
    }


def rebuild_bundle(workspace: Path) -> dict[str, Any]:
    """Run viewer.sh build so the served bundle picks up wiki edits."""
    from . import project_kg
    workspace = Path(workspace).expanduser().resolve()
    try:
        workspace = project_kg.ce_workspace(workspace)
    except project_kg.ProjectKgError:
        pass
    if not cebridge.has_wiki(workspace):
        _set_wiki_build("failed", detail="no wiki/")
        return {"ok": False, "error": "no wiki/"}
    script = cebridge.ce_root() / "scripts" / "viewer.sh"
    if not script.is_file():
        _set_wiki_build("failed", detail=f"viewer.sh missing under {cebridge.ce_root()}")
        return {"ok": False, "error": f"viewer.sh missing under {cebridge.ce_root()}"}
    env = os.environ.copy()
    env["CE_PUBLIC_BASE"] = _public_base()
    _set_wiki_build("building", detail="viewer.sh build")
    try:
        proc = subprocess.run(  # noqa: S603
            ["bash", str(script), "build"],
            cwd=str(workspace),
            env=env,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        _set_wiki_build("failed", detail=str(e))
        return {"ok": False, "error": str(e)}
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-800:]
        _set_wiki_build("failed", detail=f"build exit {proc.returncode}")
        return {"ok": False, "error": f"build exit {proc.returncode}", "detail": tail}
    _set_wiki_build("idle", detail="rebuilt")
    return {"ok": True, "rebuilt": True}


def _wiki_mtime(workspace: Path) -> float:
    wiki = Path(workspace) / "wiki"
    if not wiki.is_dir():
        return 0.0
    # Directories count too: deleting or renaming a page only touches
    # its folder's mtime.
    try:
        newest = wiki.stat().st_mtime
    except OSError:
        newest = 0.0
    try:
        for p in wiki.rglob("*"):
            try:
                newest = max(newest, p.stat().st_mtime)
            except OSError:
                continue
    except OSError:
        return newest
    return newest



async def _broadcast_files_changed(app: Any) -> None:
    """Notify connected clients (proxied panel listens via App → CustomEvent)."""
    from . import protocol

    # Prefer the daemon's own _broadcast if the app stored a bound helper.
    bc = app.get("_broadcast_fn")
    if callable(bc):
        await bc(app, protocol.files_changed())
        return
    # Fallback: import daemon._broadcast (circular-import safe at call time).
    from . import daemon as _daemon

    await _daemon._broadcast(app, protocol.files_changed())


async def run_supervisor(app: Any) -> None:
    """Background task: always keep CE up (core experience; Ben lock).

    Proxied-embeds flag still chooses the Graph UI panel; supervisors bring
    the skill up regardless so status is never an empty Graph. Retargets
    when ``app["workspace"]`` diverges from the bound CE viewer workspace.
    """
    last_wiki_mtime = 0.0
    last_rebuild = 0.0
    while True:
        try:
            ws = Path(app["workspace"]).expanduser().resolve()
            if not is_healthy():
                log.info("CE viewer unhealthy — starting for %s", ws)
                _set_ce_state("starting", "supervisor restart")
                out = await asyncio.to_thread(start, ws)
                if not out.get("ok"):
                    _set_ce_state("unhealthy", str(out.get("error") or "start failed"))
                    log.warning("CE viewer start failed: %s", out.get("error"))
                else:
                    _set_ce_state("healthy", "supervisor")
                    last_wiki_mtime = 0.0
            else:
                bound = bound_workspace()
                if bound is None or bound != ws:
                    log.info(
                        "CE viewer mistargeted (%s) — retargeting to %s",
                        bound if bound is not None else "(unknown)",
                        ws,
                    )
                    out = await asyncio.to_thread(start, ws)
                    if not out.get("ok"):
                        _set_ce_state(
                            "unhealthy",
                            str(out.get("error") or "retarget failed"),
                        )
                        log.warning(
                            "CE viewer retarget failed: %s", out.get("error")
                        )
                    else:
                        _set_ce_state("healthy", "supervisor retarget")
                        last_wiki_mtime = 0.0
                else:
                    _set_ce_state("healthy", "supervisor")
                    # Rebuild static bundle when wiki changes (Phase 4a panel
                    # still needs a browser reload; keep-alive is the hard part).
                    mtime = await asyncio.to_thread(_wiki_mtime, ws)
                    now = time.time()
                    if (
                        mtime > last_wiki_mtime
                        and last_wiki_mtime > 0.0
                        and (now - last_rebuild) > _WIKI_POLL_SEC
                    ):
                        last_rebuild = now
                        last_wiki_mtime = mtime
                        reb = await asyncio.to_thread(rebuild_bundle, ws)
                        log.info("CE viewer rebuild after wiki change: %s", reb)
                        if reb.get("ok"):
                            # Tell proxied Graph panels to soft-refetch /embed/ce.
                            try:
                                await _broadcast_files_changed(app)
                            except Exception:  # noqa: BLE001
                                log.exception(
                                    "files_changed after CE rebuild failed"
                                )
                    elif last_wiki_mtime == 0.0:
                        last_wiki_mtime = mtime
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("CE viewer supervisor loop error")
            _set_ce_state("unhealthy", "supervisor loop error")
        await asyncio.sleep(_POLL_SEC)
