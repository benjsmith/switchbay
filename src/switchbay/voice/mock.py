"""In-memory STT/TTS doubles. Unit tests use these; CI never loads a model."""

from __future__ import annotations

from collections.abc import Iterator

from .protocols import SttEvent


class MockSttProvider:
    sample_rate = 16000

    def __init__(self, script: list[SttEvent] | None = None) -> None:
        self.script = list(script or [])
        self.frames: list[bytes] = []
        self.closed = False

    def reset(self) -> None:
        self.frames.clear()

    def feed(self, pcm16: bytes) -> list[SttEvent]:
        self.frames.append(pcm16)
        if not self.script:
            return [SttEvent(kind="vad", speech=bool(pcm16 and pcm16 != b"\x00" * len(pcm16)))]
        return [self.script.pop(0)]

    def flush(self) -> list[SttEvent]:
        leftover = [ev for ev in self.script if ev.kind == "final"]
        self.script.clear()
        return leftover

    def close(self) -> None:
        self.closed = True


class MockTtsProvider:
    sample_rate = 24000

    def __init__(self, pcm: bytes | None = None, *, ready: bool = True) -> None:
        self.pcm = pcm if pcm is not None else (b"\x00\x10" * 240)
        self.ready = ready
        self.spoken: list[str] = []
        self.cancelled = False
        self.closed = False

    def available(self) -> bool:
        return self.ready

    def synthesize(self, text: str) -> Iterator[bytes]:
        self.cancelled = False
        self.spoken.append(text)
        if self.cancelled:
            return
        yield self.pcm

    def cancel(self) -> None:
        self.cancelled = True

    def close(self) -> None:
        self.closed = True
