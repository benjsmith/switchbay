"""Pluggable STT and TTS contracts for local voice.

Frames in are 16-bit little-endian PCM. STT takes 16 kHz. TTS emits
24 kHz. Providers must be cancellable and must not open the microphone.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

SttKind = Literal["partial", "final", "vad"]


@dataclass(frozen=True)
class SttEvent:
    kind: SttKind
    text: str = ""
    speech: bool = False


@runtime_checkable
class SttProvider(Protocol):
    """16 kHz PCM frames in, partial and final transcripts out."""

    sample_rate: int

    def reset(self) -> None:
        """Drop buffered audio and the current utterance."""

    def feed(self, pcm16: bytes) -> list[SttEvent]:
        """Consume one PCM frame. Returns zero or more events."""

    def flush(self) -> list[SttEvent]:
        """Force a final transcript from whatever speech is buffered."""

    def close(self) -> None:
        """Release model resources."""


@runtime_checkable
class TtsProvider(Protocol):
    """Text in, cancellable 24 kHz PCM chunks out."""

    sample_rate: int

    def available(self) -> bool:
        """True when this provider can synthesize on this machine."""

    def synthesize(self, text: str) -> Iterator[bytes]:
        """Yield 16-bit little-endian PCM chunks at ``sample_rate``."""

    def cancel(self) -> None:
        """Stop the synthesis in flight. Queued text is the caller's job."""

    def close(self) -> None:
        """Release model resources."""


class AsyncTtsProvider(Protocol):
    sample_rate: int

    def available(self) -> bool: ...

    def synthesize_async(self, text: str) -> AsyncIterator[bytes]: ...

    def cancel(self) -> None: ...

    def close(self) -> None: ...
