"""Sentence splitter for spoken replies.

Keeps abbreviations, URLs, decimals, lists, and fenced code together so
TTS does not cut a sentence in the wrong place.
"""

from __future__ import annotations

import re

_ABBREV = frozenset({
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st",
    "vs", "etc", "eg", "ie", "al", "fig", "eq",
    "inc", "ltd", "co", "corp",
    "jan", "feb", "mar", "apr", "jun", "jul", "aug",
    "sep", "sept", "oct", "nov", "dec",
    "approx", "dept", "est", "min", "max",
    "u.s", "u.k", "e.g", "i.e",
})

_FENCE = re.compile(r"```[\s\S]*?```")
_URL = re.compile(r"https?://[^\s]+|www\.[^\s]+", re.I)
_LIST = re.compile(r"(?m)^(?:\s*(?:[-*+]|\d+[.)])\s+).+$")


def _mask(pattern: re.Pattern[str], text: str, token: str) -> tuple[str, list[str]]:
    held: list[str] = []

    def keep(match: re.Match[str]) -> str:
        held.append(match.group(0))
        return f"\x00{token}{len(held) - 1}\x00"

    return pattern.sub(keep, text), held


def _unmask(text: str, token: str, held: list[str]) -> str:
    for i, raw in enumerate(held):
        text = text.replace(f"\x00{token}{i}\x00", raw)
    return text


def _is_abbrev(piece: str) -> bool:
    tail = piece.rstrip()
    if not tail.endswith("."):
        return False
    word = re.split(r"\s+", tail)[-1].rstrip(".").lower()
    if word in _ABBREV:
        return True
    if len(word) == 1 and word.isalpha():
        return True
    if re.fullmatch(r"(?:[a-z]\.)+[a-z]?", word + "."):
        return True
    return False


def split_sentences(text: str) -> list[str]:
    """Split ``text`` into speakable sentences. Empty input yields []."""
    raw = (text or "").strip()
    if not raw:
        return []
    masked, fences = _mask(_FENCE, raw, "F")
    masked, urls = _mask(_URL, masked, "U")
    parts: list[str] = []
    buf = ""
    i = 0
    while i < len(masked):
        ch = masked[i]
        buf += ch
        if ch in ".!?":
            nxt = masked[i + 1] if i + 1 < len(masked) else ""
            if ch == "." and _is_abbrev(buf):
                i += 1
                continue
            if ch == "." and nxt.isdigit():
                i += 1
                continue
            if nxt and nxt not in " \n\t\"')]" and not nxt.isupper():
                i += 1
                continue
            piece = buf.strip()
            if piece:
                parts.append(piece)
            buf = ""
        elif ch == "\n" and buf.strip() and _LIST.match(buf.strip()):
            parts.append(buf.strip())
            buf = ""
        i += 1
    tail = buf.strip()
    if tail:
        parts.append(tail)
    out: list[str] = []
    for part in parts:
        restored = _unmask(_unmask(part, "U", urls), "F", fences).strip()
        if restored:
            out.append(restored)
    return out


def split_speakable(buffer: str) -> tuple[list[str], str]:
    """Finished sentences ready to speak, plus the unfinished tail."""
    raw = buffer or ""
    if not raw.strip():
        return [], raw
    sentences = split_sentences(raw)
    if not sentences:
        return [], raw
    # Keep a trailing fragment that does not end a sentence.
    last = sentences[-1]
    stripped = raw.rstrip()
    if stripped.endswith(last) and last[-1:] not in ".!?":
        return sentences[:-1], last
    consumed = 0
    search = raw
    for sentence in sentences:
        at = search.find(sentence)
        if at < 0:
            break
        consumed += at + len(sentence)
        search = search[at + len(sentence):]
    rest = raw[consumed:].lstrip() if consumed else ""
    if rest and sentences and not rest[0].isspace() and raw.rstrip().endswith(sentences[-1]):
        return sentences, ""
    if not rest and sentences:
        # If the buffer ends mid-sentence, the last item is the tail.
        if raw.rstrip()[-1:] not in ".!?\n":
            return sentences[:-1], sentences[-1]
        return sentences, ""
    return sentences, rest
