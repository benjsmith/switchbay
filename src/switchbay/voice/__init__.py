"""On-device speech providers and the local voice session.

Microphone capture stays in the browser. The daemon receives 16 kHz
PCM, runs STT, and streams 24 kHz TTS. A later SpeechAnalyzer helper
can replace the providers without changing the WebSocket protocol.
"""

from .protocols import SttEvent, SttProvider, TtsProvider

__all__ = ["SttEvent", "SttProvider", "TtsProvider"]
