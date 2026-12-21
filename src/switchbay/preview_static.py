"""Loopback static file server for built preview output.

Serves ``dist/``, ``build/``, or a root ``index.html`` from
``127.0.0.1`` only. Paths stay inside the target directory.
"""

from __future__ import annotations

import asyncio
import mimetypes
from pathlib import Path
from urllib.parse import unquote

from aiohttp import web

from .preview_labels import PreviewProxyError

STATIC_ROOT_KEY = web.AppKey("preview_static_root", Path)


def contained_file(root: Path, rel: str) -> Path | None:
    """Resolve *rel* inside *root*. ``None`` if it escapes or is missing."""
    cleaned = unquote(rel or "").replace("\\", "/")
    if cleaned.startswith("/"):
        cleaned = cleaned.lstrip("/")
    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return None
    try:
        root_resolved = root.resolve()
        candidate = root_resolved.joinpath(*parts).resolve() if parts else root_resolved
        candidate.relative_to(root_resolved)
    except (OSError, ValueError):
        return None
    return candidate


class StaticPreviewServer:
    """Loopback-only static file server for ``dist/``, ``build/``, or ``index.html``.

    Binds ``127.0.0.1:0`` by default. Paths are contained inside the
    target directory; ``/`` serves ``index.html``. No directory listing.

    File bytes are read off-thread rather than via ``web.FileResponse``:
    FileResponse's sendfile fallback has thrown ``OSError [Errno 11]``
    under concurrent asset loads on macOS in this codebase.
    """

    def __init__(
        self,
        root: Path,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise PreviewProxyError(
                f"static preview server must bind loopback, got {host!r}"
            )
        self.root = Path(root)
        self.host = host
        self.port = port
        self.app = web.Application()
        self.app[STATIC_ROOT_KEY] = self.root
        self.app.router.add_route("GET", "/", handle_static)
        self.app.router.add_route("GET", "/{path:.*}", handle_static)
        self.app.router.add_route("HEAD", "/", handle_static)
        self.app.router.add_route("HEAD", "/{path:.*}", handle_static)
        self._runner: web.AppRunner | None = None
        self.bound_port: int | None = None

    @property
    def origin(self) -> str:
        if self.bound_port is None:
            raise PreviewProxyError("static preview server is not running")
        return f"http://127.0.0.1:{self.bound_port}"

    async def start(self) -> int:
        if self._runner is not None:
            raise PreviewProxyError("static preview server already started")
        if not self.root.is_dir():
            raise PreviewProxyError(
                f"static preview root is not a directory: {self.root}"
            )
        runner = web.AppRunner(self.app)
        await runner.setup()
        site = web.TCPSite(runner, self.host, self.port)
        await site.start()
        self._runner = runner
        addresses = runner.addresses
        if not addresses:
            await self.stop()
            raise PreviewProxyError("static preview server started without a socket")
        self.bound_port = int(addresses[0][1])
        return self.bound_port

    async def stop(self) -> None:
        runner = self._runner
        self._runner = None
        self.bound_port = None
        if runner is not None:
            await runner.cleanup()


def _index_in(root: Path, rel: str) -> Path | None:
    index_rel = str(Path(rel) / "index.html") if rel else "index.html"
    index = contained_file(root, index_rel)
    if index is None or not index.is_file():
        return None
    return index


async def handle_static(request: web.Request) -> web.StreamResponse:
    root = request.app[STATIC_ROOT_KEY]
    rel = request.match_info.get("path", "")
    if request.path == "/":
        rel = ""
    target = contained_file(root, rel)
    if target is None:
        return web.Response(status=404, text="Not Found")
    if target.is_dir():
        index = _index_in(root, rel)
        if index is None:
            return web.Response(status=404, text="Not Found")
        target = index
    elif not target.is_file():
        if rel == "":
            index = _index_in(root, "")
            if index is None:
                return web.Response(status=404, text="Not Found")
            target = index
        else:
            return web.Response(status=404, text="Not Found")
    data = await asyncio.to_thread(target.read_bytes)
    ctype, _ = mimetypes.guess_type(str(target))
    headers = {"X-Content-Type-Options": "nosniff"}
    content_type = ctype or "application/octet-stream"
    if request.method == "HEAD":
        return web.Response(
            status=200,
            headers={
                **headers,
                "Content-Type": content_type,
                "Content-Length": str(len(data)),
            },
        )
    return web.Response(body=data, content_type=content_type, headers=headers)
