"""Trust Tailscale identity headers only from the local Serve proxy.

``tailscale serve`` adds ``Tailscale-User-Login`` and related headers
when it forwards a tailnet request to loopback. Any other caller can
set the same headers. Switch Bay trusts them only when the accepted
TCP connection is owned by ``tailscaled`` (or the ``tailscale``
process). Direct requests that carry those headers are rejected, which
includes a client that spoofs both the headers and the tailnet Host.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

TAILSCALE_USER_LOGIN = "Tailscale-User-Login"
TAILSCALE_USER_NAME = "Tailscale-User-Name"
TAILSCALE_USER_PROFILE_PIC = "Tailscale-User-Profile-Pic"
TAILSCALE_HEADERS_INFO = "Tailscale-Headers-Info"

TAILSCALE_HEADER_NAMES = (
    TAILSCALE_USER_LOGIN,
    TAILSCALE_USER_NAME,
    TAILSCALE_USER_PROFILE_PIC,
    TAILSCALE_HEADERS_INFO,
)

_TAILSCALE_PROCESS_NAMES = frozenset({"tailscaled", "tailscale"})
_MAX_LOGIN = 254


@dataclass(frozen=True)
class IdentityDecision:
    """``none`` means no Tailscale claim. Every other kind is a decision.

    ``trusted`` is the only kind whose ``login`` may be used.
    ``spoofed`` is a direct request that presented Tailscale headers.
    ``untrusted`` is a tailnet Host that did not come from the Serve proxy.
    ``missing`` is the Serve proxy without a usable login.
    """

    kind: str
    login: str = ""


def identity_headers_present(headers: Mapping[str, str]) -> bool:
    """True when any Tailscale identity header is non-empty."""
    for name in TAILSCALE_HEADER_NAMES:
        value = headers.get(name)
        if value is not None and str(value).strip():
            return True
    return False


def valid_login(value: str) -> bool:
    """Tailscale login, ``user@domain`` (``user@github`` has no dot)."""
    raw = value or ""
    if any(ord(ch) < 32 for ch in raw):
        return False
    login = raw.strip()
    if not login or len(login) > _MAX_LOGIN or login.count("@") != 1:
        return False
    if any(ch in login for ch in " <>\"'\\"):
        return False
    user, domain = login.split("@", 1)
    if not user or not domain:
        return False
    if domain.startswith(".") or domain.endswith(".") or ".." in domain:
        return False
    return True


def decide_identity(
    headers: Mapping[str, str],
    *,
    remote_request: bool,
    via_trusted_proxy: bool,
) -> IdentityDecision:
    """Decide whether Tailscale identity headers may be trusted.

    A remote request is one whose Host is the configured tailnet Serve
    name. Headers on any other request are spoofed, even when the peer
    happens to be loopback.
    """
    present = identity_headers_present(headers)
    login = str(headers.get(TAILSCALE_USER_LOGIN) or "").strip()
    if remote_request:
        if not via_trusted_proxy:
            return IdentityDecision("untrusted")
        if not valid_login(login):
            return IdentityDecision("missing")
        return IdentityDecision("trusted", login=login)
    if present:
        return IdentityDecision("spoofed")
    return IdentityDecision("none")


def request_via_trusted_proxy(
    request: object,
    checker: Callable[[object], bool] | None,
) -> bool:
    """True only for the configured local Tailscale Serve proxy.

    *checker* is a test seam. Production passes ``None`` and identifies
    the connecting process. A client header is never enough.
    """
    if checker is not None:
        return bool(checker(request))
    return peer_is_tailscale_serve(request)


def peer_is_tailscale_serve(request: object) -> bool:
    """True when this TCP connection's client process is tailscaled."""
    transport = getattr(request, "transport", None)
    if transport is None:
        return False
    get_extra = getattr(transport, "get_extra_info", None)
    if not callable(get_extra):
        return False
    peer = get_extra("peername")
    if not peer or not _is_loopback(str(peer[0])):
        return False
    sock = get_extra("socket")
    if sock is None:
        return False
    pid = client_pid_of_socket(sock)
    if pid is None:
        return False
    return _is_tailscale_process(pid)


def client_pid_of_socket(sock: socket.socket) -> int | None:
    """PID that owns the other end of a loopback TCP socket.

    ``SO_PEERCRED`` does not apply to TCP. The peer is found from the
    kernel connection table and that process's socket inodes.
    """
    try:
        server_ip, server_port = sock.getsockname()[:2]
        client_ip, client_port = sock.getpeername()[:2]
    except OSError:
        return None
    if not _is_loopback(str(client_ip)) or not _is_loopback(str(server_ip)):
        return None
    if Path("/proc/net/tcp").exists():
        return _linux_client_pid(
            str(client_ip), int(client_port), str(server_ip), int(server_port),
        )
    if sys.platform == "darwin":
        return _darwin_client_pid(int(client_port), int(server_port))
    if sys.platform == "win32":
        return _windows_client_pid(
            str(client_ip), int(client_port), str(server_ip), int(server_port),
        )
    return None


def _is_loopback(host: str) -> bool:
    text = (host or "").strip().lower()
    if text.startswith("::ffff:"):
        text = text.split("::ffff:", 1)[1]
    if text in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False


def _is_tailscale_process(pid: int) -> bool:
    if pid <= 0 or pid == os.getpid():
        return False
    return _process_basename(pid) in _TAILSCALE_PROCESS_NAMES


def _process_basename(pid: int) -> str:
    comm = _linux_comm(pid)
    if not comm and sys.platform == "darwin":
        comm = _ps_comm(pid)
    if not comm and sys.platform == "win32":
        comm = _windows_image(pid)
    base = comm.replace("\\", "/").rsplit("/", 1)[-1].strip().lower()
    if base.endswith(".exe"):
        base = base[:-4]
    return base


def _linux_comm(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _ps_comm(pid: int) -> str:
    try:
        completed = subprocess.run(
            ["ps", "-p", str(pid), "-o", "comm="],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if completed.returncode != 0:
        return ""
    return (completed.stdout or "").strip()


def format_proc_address(ip: str, port: int) -> str:
    """``/proc/net/tcp`` address, little-endian hex ``ADDR:PORT``."""
    host = ip.split("%", 1)[0]
    if host.startswith("::ffff:"):
        host = host.split("::ffff:", 1)[1]
    addr = ipaddress.ip_address(host)
    if isinstance(addr, ipaddress.IPv4Address):
        text = addr.packed[::-1].hex()
    else:
        raw = addr.packed
        text = "".join(raw[index:index + 4][::-1].hex() for index in range(0, 16, 4))
    return f"{text.upper()}:{int(port):04X}"


def inode_from_proc_net(
    text: str,
    client_ip: str,
    client_port: int,
    server_ip: str,
    server_port: int,
) -> str | None:
    """Inode of the client socket (local = client, remote = server)."""
    local = format_proc_address(client_ip, client_port)
    remote = format_proc_address(server_ip, server_port)
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 10 or not parts[0].endswith(":"):
            continue
        if parts[1].upper() != local or parts[2].upper() != remote:
            continue
        if parts[3] != "01":
            continue
        inode = parts[9]
        if inode.isdigit():
            return inode
    return None


def _linux_client_pid(
    client_ip: str,
    client_port: int,
    server_ip: str,
    server_port: int,
) -> int | None:
    tables = []
    for name in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            tables.append(Path(name).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    inode = None
    for table in tables:
        inode = inode_from_proc_net(
            table, client_ip, client_port, server_ip, server_port,
        )
        if inode:
            break
    if not inode:
        return None
    return _pid_for_socket_inode(inode)


def _pid_for_socket_inode(inode: str) -> int | None:
    needle = f"socket:[{inode}]"
    try:
        proc_entries = os.scandir("/proc")
    except OSError:
        return None
    with proc_entries:
        for entry in proc_entries:
            if not entry.name.isdigit():
                continue
            fd_path = f"/proc/{entry.name}/fd"
            try:
                fds = os.scandir(fd_path)
            except OSError:
                continue
            with fds:
                for fd in fds:
                    try:
                        if os.readlink(fd.path) == needle:
                            return int(entry.name)
                    except OSError:
                        continue
    return None


def parse_lsof_pid(text: str, *, client_port: int, server_port: int) -> int | None:
    """PID from ``lsof -F pcn`` output for one loopback 4-tuple."""
    pid: int | None = None
    for line in text.splitlines():
        if not line:
            continue
        tag, value = line[0], line[1:]
        if tag == "p":
            pid = int(value) if value.isdigit() else None
            continue
        if tag != "n" or pid is None:
            continue
        if _lsof_endpoint(value, client_port, server_port):
            return pid
    return None


def _lsof_endpoint(value: str, client_port: int, server_port: int) -> bool:
    # 127.0.0.1:54321->127.0.0.1:8769
    if "->" not in value:
        return False
    left, right = value.split("->", 1)
    return left.rsplit(":", 1)[-1] == str(client_port) and (
        right.rsplit(":", 1)[-1] == str(server_port)
    )


def _darwin_client_pid(client_port: int, server_port: int) -> int | None:
    try:
        completed = subprocess.run(
            ["lsof", "-nP", "-iTCP", "-sTCP:ESTABLISHED", "-F", "pcn"],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode not in {0, 1}:
        return None
    return parse_lsof_pid(
        completed.stdout or "",
        client_port=client_port,
        server_port=server_port,
    )


def parse_netstat_pid(
    text: str,
    *,
    client_ip: str,
    client_port: int,
    server_ip: str,
    server_port: int,
) -> int | None:
    """PID from Windows ``netstat -ano`` for one established 4-tuple."""
    client = _endpoint_key(client_ip, client_port)
    server = _endpoint_key(server_ip, server_port)
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        if parts[3].upper() != "ESTABLISHED" or not parts[4].isdigit():
            continue
        if _endpoint_key_from_text(parts[1]) == client and (
            _endpoint_key_from_text(parts[2]) == server
        ):
            return int(parts[4])
    return None


def _endpoint_key(ip: str, port: int) -> tuple[str, int]:
    host = ip.split("%", 1)[0].lower()
    if host.startswith("::ffff:"):
        host = host.split("::ffff:", 1)[1]
    return host, int(port)


def _endpoint_key_from_text(value: str) -> tuple[str, int] | None:
    text = value.strip().lower()
    if text.startswith("[") and "]:" in text:
        host, _, port_s = text[1:].partition("]:")
    elif ":" in text:
        host, _, port_s = text.rpartition(":")
    else:
        return None
    if not port_s.isdigit():
        return None
    return _endpoint_key(host, int(port_s))


def _windows_client_pid(
    client_ip: str,
    client_port: int,
    server_ip: str,
    server_port: int,
) -> int | None:
    try:
        completed = subprocess.run(
            ["netstat", "-ano", "-p", "tcp"],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    return parse_netstat_pid(
        completed.stdout or "",
        client_ip=client_ip,
        client_port=client_port,
        server_ip=server_ip,
        server_port=server_port,
    )


def _windows_image(pid: int) -> str:
    try:
        completed = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if completed.returncode != 0:
        return ""
    line = (completed.stdout or "").strip()
    if not line.startswith('"'):
        return ""
    return line.split('"', 2)[1]
