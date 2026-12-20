"""Voice model store: disk layout, SHA-256 checks, gated download."""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.request import Request

from switchbay import admin_policy, statedir
from switchbay.http import urlopen

from .manifest import DEFAULT_STT_MODEL, FILES, STT_MODELS, ModelFile, stt_file

log = logging.getLogger("switchbay.voice")

ProgressFn = Callable[[dict[str, Any]], None]

_lock = threading.Lock()
_download: dict[str, Any] = {
    "state": "idle",
    "file": "",
    "received": 0,
    "total": 0,
    "error": None,
}


def models_dir() -> Path:
    return statedir.state_root() / "models" / "voice"


def path_for(item: ModelFile) -> Path:
    return models_dir() / item.filename


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def verify_file(item: ModelFile, path: Path | None = None) -> bool:
    target = path if path is not None else path_for(item)
    try:
        if not target.is_file():
            return False
        if target.stat().st_size != item.size:
            return False
        return sha256_file(target) == item.sha256
    except OSError:
        return False


def download_allowed() -> bool:
    return admin_policy.feature_enabled("local_voice_download")


def extra_installed() -> bool:
    try:
        import pywhispercpp  # noqa: F401
        import onnxruntime  # noqa: F401
    except ImportError:
        return False
    return True


def tts_extra_installed() -> bool:
    try:
        import moonshine_voice  # noqa: F401
    except ImportError:
        return False
    return True


def selected_stt_id() -> str:
    from switchbay import app_settings
    raw = app_settings.get_voice_stt_model()
    return raw if raw in STT_MODELS else DEFAULT_STT_MODEL


def stt_ready(model_id: str | None = None) -> bool:
    if not extra_installed():
        return False
    vad = next(item for item in FILES if item.role == "vad")
    stt = stt_file(model_id or selected_stt_id())
    if stt is None:
        return False
    return verify_file(vad) and verify_file(stt)


def tts_ready() -> bool:
    if not tts_extra_installed():
        return False
    needed = [item for item in FILES if item.role in ("tts", "g2p")]
    return all(verify_file(item) for item in needed)


def local_ready() -> bool:
    return stt_ready()


def status_payload() -> dict[str, Any]:
    chosen = selected_stt_id()
    models = []
    for key, filename in STT_MODELS.items():
        item = stt_file(key)
        models.append({
            "id": key,
            "filename": filename,
            "installed": bool(item and verify_file(item)),
            "size": item.size if item else 0,
            "default": key == DEFAULT_STT_MODEL,
        })
    with _lock:
        progress = dict(_download)
    return {
        "extra": extra_installed(),
        "tts_extra": tts_extra_installed(),
        "stt_ready": stt_ready(chosen),
        "tts_ready": tts_ready(),
        "local_ready": local_ready(),
        "download_allowed": download_allowed(),
        "stt_model": chosen,
        "models": models,
        "dir": str(models_dir()),
        "download": progress,
        "files": [
            {
                "key": item.key,
                "filename": item.filename,
                "role": item.role,
                "size": item.size,
                "installed": verify_file(item),
            }
            for item in FILES
        ],
    }


def _set_progress(**kwargs: Any) -> None:
    with _lock:
        _download.update(kwargs)


def _needed(model_id: str | None = None) -> list[ModelFile]:
    chosen = stt_file(model_id or selected_stt_id())
    out: list[ModelFile] = []
    for item in FILES:
        if item.role == "stt" and (chosen is None or item.key != chosen.key):
            continue
        out.append(item)
    return out


def ensure_models(
    *,
    model_id: str | None = None,
    progress: ProgressFn | None = None,
) -> dict[str, Any]:
    """Download missing pinned files. Refuses when the admin flag is off."""
    if not download_allowed():
        missing = [item.key for item in _needed(model_id) if not verify_file(item)]
        if missing:
            raise PermissionError(
                admin_policy.feature_error("local_voice_download")
            )
        return status_payload()
    dest_root = models_dir()
    dest_root.mkdir(parents=True, exist_ok=True)
    files = _needed(model_id)
    total = sum(item.size for item in files if not verify_file(item))
    received_all = 0
    _set_progress(state="running", file="", received=0, total=total, error=None)
    try:
        for item in files:
            if verify_file(item):
                continue
            _fetch(item, received_all, total, progress)
            received_all += item.size
        _set_progress(state="idle", file="", received=total, total=total, error=None)
    except Exception as exc:
        _set_progress(state="error", error=str(exc))
        raise
    return status_payload()


def _fetch(
    item: ModelFile,
    already: int,
    total: int,
    progress: ProgressFn | None,
) -> None:
    dest = path_for(item)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _set_progress(file=item.filename, received=already, total=total)
    req = Request(item.url, headers={"User-Agent": "switchbay-voice"})
    fd, tmp_name = tempfile.mkstemp(prefix=item.filename, dir=str(dest.parent))
    tmp = Path(tmp_name)
    digest = hashlib.sha256()
    got = 0
    try:
        with os.fdopen(fd, "wb") as out, urlopen(req, timeout=60) as resp:
            length = resp.headers.get("Content-Length")
            if length is not None:
                try:
                    declared = int(length)
                except ValueError:
                    declared = item.size
                if declared and declared != item.size:
                    raise ValueError(
                        f"{item.filename} size {declared} does not match manifest {item.size}"
                    )
            while True:
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                got += len(chunk)
                snap = {
                    "state": "running",
                    "file": item.filename,
                    "received": already + got,
                    "total": total,
                    "error": None,
                }
                _set_progress(**snap)
                if progress:
                    progress(snap)
        if got != item.size:
            raise ValueError(
                f"{item.filename} downloaded {got} bytes, expected {item.size}"
            )
        if digest.hexdigest() != item.sha256:
            raise ValueError(f"{item.filename} failed SHA-256 verification")
        tmp.replace(dest)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
