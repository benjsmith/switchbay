"""Silero VAD over 16 kHz PCM, with an energy fallback for tests."""

from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger("switchbay.voice")

FRAME_SAMPLES = 512  # 32 ms at 16 kHz; Silero's native window
FRAME_MS = 32
THRESHOLD = 0.5


class EnergyVad:
    def __init__(self, threshold: float = 0.02) -> None:
        self.threshold = threshold

    def reset(self) -> None:
        return None

    def speech(self, samples: list[float]) -> bool:
        if not samples:
            return False
        acc = 0.0
        for value in samples:
            acc += value * value
        rms = (acc / len(samples)) ** 0.5
        return rms >= self.threshold


class SileroVad:
    def __init__(self, model_path: Path) -> None:
        import numpy as np
        import onnxruntime as ort

        self._np = np
        self._session = ort.InferenceSession(
            str(model_path), providers=["CPUExecutionProvider"],
        )
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._sr = np.array(16000, dtype=np.int64)
        names = {item.name for item in self._session.get_inputs()}
        self._has_state = "state" in names
        self._has_sr = "sr" in names

    def reset(self) -> None:
        self._state = self._np.zeros((2, 1, 128), dtype=self._np.float32)

    def speech(self, samples: list[float]) -> bool:
        np = self._np
        wav = np.asarray(samples, dtype=np.float32)
        if wav.size < FRAME_SAMPLES:
            pad = np.zeros(FRAME_SAMPLES, dtype=np.float32)
            pad[: wav.size] = wav
            wav = pad
        elif wav.size > FRAME_SAMPLES:
            wav = wav[:FRAME_SAMPLES]
        feeds: dict[str, object] = {"input": wav.reshape(1, -1)}
        if self._has_state:
            feeds["state"] = self._state
        if self._has_sr:
            feeds["sr"] = self._sr
        outputs = self._session.run(None, feeds)
        prob = float(outputs[0].reshape(-1)[0])
        if len(outputs) > 1:
            self._state = outputs[1]
        return prob >= THRESHOLD


def load_vad(model_path: Path | None) -> EnergyVad | SileroVad:
    if model_path is not None and model_path.is_file():
        try:
            return SileroVad(model_path)
        except Exception:
            log.info("silero vad failed to load", exc_info=True)
    return EnergyVad()
