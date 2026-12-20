"""Pinned on-device voice models. Bytes live under the state root, never git."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ModelRole = Literal["stt", "vad", "tts", "g2p"]


HF_WHISPER = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main"
MOONSHINE_TTS = "https://download.moonshine.ai/tts"
SILERO_URL = (
    "https://raw.githubusercontent.com/snakers4/silero-vad/"
    "master/src/silero_vad/data/silero_vad.onnx"
)

DEFAULT_STT_MODEL = "large-v3-turbo-q5_0"
STT_MODELS = {
    "large-v3-turbo-q5_0": "ggml-large-v3-turbo-q5_0.bin",
    "small-q5_1": "ggml-small-q5_1.bin",
    "base-q5_1": "ggml-base-q5_1.bin",
}


@dataclass(frozen=True)
class ModelFile:
    key: str
    filename: str
    url: str
    sha256: str
    size: int
    role: ModelRole


FILES: tuple[ModelFile, ...] = (
    ModelFile(
        key="silero-vad",
        filename="silero_vad.onnx",
        url=SILERO_URL,
        sha256="f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31",
        size=2_204_103,
        role="vad",
    ),
    ModelFile(
        key="large-v3-turbo-q5_0",
        filename="ggml-large-v3-turbo-q5_0.bin",
        url=f"{HF_WHISPER}/ggml-large-v3-turbo-q5_0.bin",
        sha256="394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2",
        size=574_041_195,
        role="stt",
    ),
    ModelFile(
        key="small-q5_1",
        filename="ggml-small-q5_1.bin",
        url=f"{HF_WHISPER}/ggml-small-q5_1.bin",
        sha256="ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb",
        size=190_085_487,
        role="stt",
    ),
    ModelFile(
        key="base-q5_1",
        filename="ggml-base-q5_1.bin",
        url=f"{HF_WHISPER}/ggml-base-q5_1.bin",
        sha256="422f1ae452ade6f30a004d7e5c6a43195e4433bc370bf23fac9cc591f01a8898",
        size=59_707_625,
        role="stt",
    ),
    # English G2P lexicon and OOV model. Moonshine's own LICENSE excludes
    # TTS/G2P data from the MIT default, and the English lexicon README
    # does not name an SPDX license. These files are never shipped in the
    # wheel or the enterprise payload; they arrive only through the
    # optional download path (or a pre-seeded enterprise tree).
    ModelFile(
        key="g2p-dict",
        filename="tts/en_us/dict_filtered_heteronyms.tsv",
        url=f"{MOONSHINE_TTS}/en_us/dict_filtered_heteronyms.tsv",
        sha256="8fb0fa0e3ce1a74b864f03c06ace015257660fa2116c6157d11061f4e35bb6b7",
        size=2_900_453,
        role="g2p",
    ),
    ModelFile(
        key="g2p-config",
        filename="tts/en_us/g2p-config.json",
        url=f"{MOONSHINE_TTS}/en_us/g2p-config.json",
        sha256="f10e652b28c49edd90a94ceb139b94d2368de5814650d81289fcb985fe1ca0f5",
        size=60,
        role="g2p",
    ),
    ModelFile(
        key="g2p-oov",
        filename="tts/en_us/oov/model.onnx",
        url=f"{MOONSHINE_TTS}/en_us/oov/model.onnx",
        sha256="a77ba078d3e92938151d8c5aa87309e54d9cd222555628e1261b078a99b064c5",
        size=21_933_049,
        role="g2p",
    ),
    ModelFile(
        key="g2p-oov-config",
        filename="tts/en_us/oov/onnx-config.json",
        url=f"{MOONSHINE_TTS}/en_us/oov/onnx-config.json",
        sha256="60a7cf2592ae66702f56e4368a8614e72235eef89205de96f4cf6bace96c5692",
        size=4_641,
        role="g2p",
    ),
    ModelFile(
        key="kokoro-config",
        filename="tts/kokoro/config.json",
        url=f"{MOONSHINE_TTS}/kokoro/config.json",
        sha256="5abb01e2403b072bf03d04fde160443e209d7a0dad49a423be15196b9b43c17f",
        size=2_351,
        role="tts",
    ),
    ModelFile(
        key="kokoro-prosody-model",
        filename="tts/kokoro/prosody.model.ort",
        url=f"{MOONSHINE_TTS}/kokoro/prosody.model.ort",
        sha256="e4f83bf18d786ab8c9cd2ad21e326021b9d7d5fe776458755e075c8574ff876a",
        size=12_376_656,
        role="tts",
    ),
    ModelFile(
        key="kokoro-prosody-weights",
        filename="tts/kokoro/prosody.weights.ort",
        url=f"{MOONSHINE_TTS}/kokoro/prosody.weights.ort",
        sha256="7ead0eed0498a6b8f7abebb7c9bc2867293c5d7cbb71d2bdf442b7ba48ae77e7",
        size=16_480_288,
        role="tts",
    ),
    ModelFile(
        key="kokoro-decoder-model",
        filename="tts/kokoro/decoder.model.ort",
        url=f"{MOONSHINE_TTS}/kokoro/decoder.model.ort",
        sha256="1deaf4c42124a9034e325cf6057ebe58f80f429af68401c573c519a3dd7e56bd",
        size=39_257_640,
        role="tts",
    ),
    ModelFile(
        key="kokoro-decoder-weights",
        filename="tts/kokoro/decoder.weights.ort",
        url=f"{MOONSHINE_TTS}/kokoro/decoder.weights.ort",
        sha256="80272c16d48026641ee0971252be2a3e24ae0bea75a35ad1a822c124cb3a266e",
        size=15_299_512,
        role="tts",
    ),
    ModelFile(
        key="kokoro-af-heart",
        filename="tts/kokoro/voices/af_heart.kokorovoice",
        url=f"{MOONSHINE_TTS}/kokoro/voices/af_heart.kokorovoice",
        sha256="908e14de5b4709da55562129164e618f5d135fcc34dac419e0c3de5189b72d2c",
        size=522_252,
        role="tts",
    ),
)


def file_by_key(key: str) -> ModelFile | None:
    for item in FILES:
        if item.key == key:
            return item
    return None


def stt_file(model_id: str) -> ModelFile | None:
    return file_by_key(model_id if model_id in STT_MODELS else DEFAULT_STT_MODEL)
