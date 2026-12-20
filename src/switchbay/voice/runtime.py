"""Construct STT/TTS providers. Tests replace the factories."""

from __future__ import annotations

from collections.abc import Callable

from .models import models_dir, path_for, selected_stt_id, stt_ready, tts_ready
from .manifest import file_by_key, stt_file
from .protocols import SttProvider, TtsProvider

SttFactory = Callable[[], SttProvider]
TtsFactory = Callable[[], TtsProvider]

_stt_factory: SttFactory | None = None
_tts_factory: TtsFactory | None = None


def set_factories(
    *,
    stt: SttFactory | None = None,
    tts: TtsFactory | None = None,
) -> None:
    global _stt_factory, _tts_factory
    _stt_factory = stt
    _tts_factory = tts


def make_stt() -> SttProvider:
    if _stt_factory is not None:
        return _stt_factory()
    from .whisper_stt import WhisperSttProvider

    item = stt_file(selected_stt_id())
    if item is None:
        raise RuntimeError("no STT model selected")
    vad = file_by_key("silero-vad")
    return WhisperSttProvider(
        path_for(item),
        path_for(vad) if vad is not None else None,
    )


def make_tts() -> TtsProvider | None:
    if _tts_factory is not None:
        return _tts_factory()
    if not tts_ready():
        return None
    from .kokoro_tts import KokoroTtsProvider

    provider = KokoroTtsProvider(models_dir() / "tts")
    if not provider.available() and _tts_factory is None:
        # tts_ready already checked files; still construct so a pre-seeded
        # tree that skipped the extra check can fail soft at load.
        return provider
    return provider


def local_stt_available() -> bool:
    if _stt_factory is not None:
        return True
    return stt_ready()
