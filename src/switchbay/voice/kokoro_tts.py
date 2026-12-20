"""Kokoro-82M TTS through moonshine-voice. Playback stays in the browser."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from pathlib import Path

from .models import models_dir, tts_ready
from .splitter import split_sentences

log = logging.getLogger("switchbay.voice")

SAMPLE_RATE = 24000
CHUNK_SAMPLES = 2400  # 100 ms


class TtsError(RuntimeError):
    """Kokoro could not synthesize this utterance."""


def _float_to_pcm16(samples: list[float]) -> bytes:
    out = bytearray()
    for value in samples:
        clipped = max(-1.0, min(1.0, float(value)))
        n = int(clipped * 32767.0)
        out += int(n).to_bytes(2, "little", signed=True)
    return bytes(out)


class KokoroTtsProvider:
    sample_rate = SAMPLE_RATE

    def __init__(self, asset_root: Path | None = None) -> None:
        self._root = Path(asset_root) if asset_root is not None else (models_dir() / "tts")
        self._tts = None
        self._cancel = threading.Event()
        self._lock = threading.Lock()

    def available(self) -> bool:
        return tts_ready()

    def cancel(self) -> None:
        # Must not take self._lock: the event loop calls this while a
        # worker thread may be inside synthesize().
        self._cancel.set()
        tts = self._tts
        if tts is not None:
            try:
                tts.stop()
            except Exception:
                log.info("kokoro stop failed", exc_info=True)

    def close(self) -> None:
        self.cancel()
        with self._lock:
            tts = self._tts
            self._tts = None
            if tts is not None:
                try:
                    tts.close()
                except Exception:
                    log.info("kokoro close failed", exc_info=True)

    def _ensure(self):
        if self._tts is not None:
            return self._tts
        from moonshine_voice import TextToSpeech

        tts = (
            TextToSpeech()
            .language("en_us")
            .voice("kokoro_af_heart")
            .models_from(self._root, download=False)
        )
        tts.load()
        self._tts = tts
        return tts

    def synthesize(self, text: str) -> Iterator[bytes]:
        self._cancel.clear()
        sentences = split_sentences(text) or ([text.strip()] if text.strip() else [])
        if not sentences:
            raise TtsError("empty utterance")
        try:
            with self._lock:
                engine = self._ensure()
        except Exception as exc:
            log.info("kokoro tts failed to load", exc_info=True)
            raise TtsError("kokoro failed to load") from exc
        emitted = False
        for sentence in sentences:
            if self._cancel.is_set():
                return
            try:
                with self._lock:
                    samples, rate = engine.synthesize(sentence)
            except Exception as exc:
                log.info("kokoro synthesize failed", exc_info=True)
                raise TtsError("kokoro synthesize failed") from exc
            if rate != SAMPLE_RATE:
                samples = _resample(samples, rate, SAMPLE_RATE)
            pcm = _float_to_pcm16(list(samples))
            if not pcm:
                continue
            step = CHUNK_SAMPLES * 2
            for i in range(0, len(pcm), step):
                if self._cancel.is_set():
                    return
                emitted = True
                yield pcm[i:i + step]
        if not emitted and not self._cancel.is_set():
            raise TtsError("kokoro produced no audio")


def _resample(samples: list[float], src: int, dst: int) -> list[float]:
    if src <= 0 or src == dst or not samples:
        return list(samples)
    ratio = src / dst
    out_len = max(1, int(len(samples) / ratio))
    out = [0.0] * out_len
    last = len(samples) - 1
    for i in range(out_len):
        out[i] = float(samples[min(last, int(i * ratio))])
    return out
