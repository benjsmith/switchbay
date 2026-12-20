"""Whisper.cpp STT with pause-and-redecode streaming."""

from __future__ import annotations

import logging
from pathlib import Path

from .protocols import SttEvent
from .vad import FRAME_MS, FRAME_SAMPLES, load_vad

log = logging.getLogger("switchbay.voice")

SAMPLE_RATE = 16000
PRE_ROLL_MS = 500
MIN_SPEECH_MS = 250
PARTIAL_MS = 300
SOFT_CAP_MS = 20_000
SILENCE_END_MS = 400


def take_vad_frames(
    pending: list[float],
    incoming: list[float],
    frame_samples: int = FRAME_SAMPLES,
) -> tuple[list[list[float]], list[float]]:
    """Hold leftover samples so VAD always sees a full 512-sample window."""
    buf = list(pending)
    buf.extend(incoming)
    frames: list[list[float]] = []
    while len(buf) >= frame_samples:
        frames.append(buf[:frame_samples])
        buf = buf[frame_samples:]
    return frames, buf


def _pcm16_to_float(pcm: bytes) -> list[float]:
    if len(pcm) < 2:
        return []
    n = len(pcm) // 2
    out = [0.0] * n
    for i in range(n):
        sample = int.from_bytes(pcm[i * 2:i * 2 + 2], "little", signed=True)
        out[i] = sample / 32768.0
    return out


class WhisperSttProvider:
    sample_rate = SAMPLE_RATE

    def __init__(self, model_path: Path, vad_path: Path | None = None) -> None:
        from pywhispercpp.model import Model

        self._model = Model(
            str(model_path),
            print_realtime=False,
            print_progress=False,
        )
        self._vad = load_vad(vad_path)
        self.reset()

    def reset(self) -> None:
        self._vad.reset()
        self._pending: list[float] = []
        self._pre: list[float] = []
        self._utt: list[float] = []
        self._voiced_ms = 0
        self._silence_ms = 0
        self._since_partial_ms = 0
        self._in_speech = False
        self._last_partial = ""

    def close(self) -> None:
        self.reset()
        self._model = None

    def feed(self, pcm16: bytes) -> list[SttEvent]:
        frames, self._pending = take_vad_frames(
            self._pending, _pcm16_to_float(pcm16), FRAME_SAMPLES,
        )
        events: list[SttEvent] = []
        for frame in frames:
            events.extend(self._feed_frame(frame))
        return events

    def flush(self) -> list[SttEvent]:
        if not self._utt:
            return []
        text = self._decode(self._utt)
        self.reset()
        if not text:
            return []
        return [SttEvent(kind="final", text=text)]

    def _feed_frame(self, frame: list[float]) -> list[SttEvent]:
        events: list[SttEvent] = []
        speaking = self._vad.speech(frame)
        events.append(SttEvent(kind="vad", speech=speaking))
        pre_keep = int(SAMPLE_RATE * PRE_ROLL_MS / 1000)
        if not self._in_speech:
            self._pre.extend(frame)
            if len(self._pre) > pre_keep:
                self._pre = self._pre[-pre_keep:]
            if speaking:
                self._voiced_ms += FRAME_MS
                if self._voiced_ms >= MIN_SPEECH_MS:
                    self._in_speech = True
                    self._utt = list(self._pre)
                    self._silence_ms = 0
                    self._since_partial_ms = 0
            else:
                self._voiced_ms = 0
            return events
        self._utt.extend(frame)
        self._since_partial_ms += FRAME_MS
        if speaking:
            self._silence_ms = 0
        else:
            self._silence_ms += FRAME_MS
        dur_ms = int(len(self._utt) * 1000 / SAMPLE_RATE)
        if self._since_partial_ms >= PARTIAL_MS:
            self._since_partial_ms = 0
            text = self._decode(self._utt)
            if text and text != self._last_partial:
                self._last_partial = text
                events.append(SttEvent(kind="partial", text=text))
        if self._silence_ms >= SILENCE_END_MS or dur_ms >= SOFT_CAP_MS:
            text = self._decode(self._utt) or self._last_partial
            self.reset()
            if text:
                events.append(SttEvent(kind="final", text=text))
        return events

    def _decode(self, samples: list[float]) -> str:
        if not samples or self._model is None:
            return ""
        try:
            import numpy as np
            audio = np.asarray(samples, dtype=np.float32)
            segments = self._model.transcribe(audio)
        except Exception:
            log.info("whisper decode failed")
            return self._last_partial
        parts = []
        for seg in segments or []:
            text = getattr(seg, "text", None)
            if text:
                parts.append(str(text).strip())
        return " ".join(p for p in parts if p).strip()
