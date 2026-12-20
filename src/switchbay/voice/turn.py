"""Adaptive end-of-turn timing and barge-in intent routing."""

from __future__ import annotations

import re
from typing import Literal

COMPLETE_SILENCE_MS = 1100
INCOMPLETE_SILENCE_MS = 2300
BARGE_IN_MS = 300

BargeIntent = Literal["stop", "additive", "ambiguous"]
BargeAction = Literal["pivot", "queue"]

_TRAIL = re.compile(
    r"(?:"
    r"\b(?:and|so|but|because|if|or|to|with|um|uh|er|ah|like|the|a|an|of|for|in|on|at)\b"
    r"|[,:;]|[.]{3}|…|-|—)$",
    re.I,
)

_STOP = re.compile(
    r"^\s*(?:"
    r"stop|never mind|nevermind|cancel|scratch that|hold on[, ]+forget that|"
    r"wait[, ]+instead\b.*|actually do\b.*"
    r")\s*[.!]?\s*$",
    re.I,
)

_ADD = re.compile(
    r"^\s*(?:also\b|by the way\b|and after that\b|one more thing\b)",
    re.I,
)


def looks_incomplete(text: str) -> bool:
    """True when the partial ends mid-clause and needs the longer grace window."""
    line = (text or "").strip()
    if not line:
        return True
    if line[-1] in ".!?":
        return False
    return bool(_TRAIL.search(line))


def silence_window_ms(
    text: str,
    *,
    complete_ms: int = COMPLETE_SILENCE_MS,
    incomplete_ms: int = INCOMPLETE_SILENCE_MS,
) -> int:
    return incomplete_ms if looks_incomplete(text) else complete_ms


def utterance_ready(
    *,
    text: str,
    last_voice_at: float,
    now: float,
    complete_ms: int = COMPLETE_SILENCE_MS,
    incomplete_ms: int = INCOMPLETE_SILENCE_MS,
    instant: bool = False,
) -> str | None:
    """Return the committed line, or None if the speaker is still going."""
    line = (text or "").strip()
    if not line:
        return None
    if instant:
        return line
    wait = silence_window_ms(
        line, complete_ms=complete_ms, incomplete_ms=incomplete_ms,
    )
    if (now - last_voice_at) * 1000 < wait:
        return None
    return line


def barge_intent(text: str) -> BargeIntent:
    line = (text or "").strip()
    if not line:
        return "ambiguous"
    if _STOP.match(line):
        return "stop"
    if _ADD.match(line):
        return "additive"
    return "ambiguous"


def route_barge_in(
    text: str,
    *,
    override: Literal["pivot", "resume"] | None = None,
) -> BargeAction:
    """Committed barge-in: stop pivots, additive and ambiguous queue."""
    if override == "pivot":
        return "pivot"
    if override == "resume":
        return "queue"
    if barge_intent(text) == "stop":
        return "pivot"
    return "queue"


class BargeInMachine:
    """Pause TTS after sustained speech, then route the committed line."""

    def __init__(self, *, barge_ms: int = BARGE_IN_MS) -> None:
        self.barge_ms = barge_ms
        self.speaking = False
        self.paused = False
        self.speech_ms = 0
        self.queued_tts: list[str] = []
        self.queued_turn: str | None = None

    def start_speaking(self, sentences: list[str]) -> None:
        self.speaking = True
        self.paused = False
        self.speech_ms = 0
        self.queued_tts = list(sentences)
        self.queued_turn = None

    def note_vad(self, speech: bool, frame_ms: int) -> bool:
        """Feed VAD. Returns True the moment playback should pause."""
        if not self.speaking or self.paused:
            self.speech_ms = 0
            return False
        if speech:
            self.speech_ms += frame_ms
            if self.speech_ms >= self.barge_ms:
                self.paused = True
                self.speaking = False
                return True
            return False
        self.speech_ms = 0
        return False

    def commit(self, text: str, *, override: Literal["pivot", "resume"] | None = None) -> dict[str, object]:
        action = route_barge_in(text, override=override)
        line = (text or "").strip()
        if action == "pivot":
            self.queued_tts = []
            self.queued_turn = None
            self.paused = False
            return {"action": "pivot", "send": line, "resume_tts": []}
        self.queued_turn = line or None
        resume = list(self.queued_tts)
        self.paused = False
        self.speaking = bool(resume)
        return {"action": "queue", "send": line, "resume_tts": resume}

    def playback_finished(self) -> None:
        self.speaking = False
        self.paused = False
        self.queued_tts = []
        self.speech_ms = 0
