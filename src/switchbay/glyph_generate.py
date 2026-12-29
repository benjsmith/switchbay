"""Ask the rail model for a product glyph and validate the SVG."""

from __future__ import annotations

import asyncio
from typing import Any

from . import glyph_svg, llm_config, llmgateway
from .llmgateway.base import ChatRequest, TextChunk

GLYPH_SYSTEM = (
    "You draw one Switchbay product glyph as SVG only. Output a single "
    "<svg> element and nothing else. Use viewBox=\"0 0 24 24\", fill=\"none\", "
    "stroke=\"currentColor\", stroke-width=\"1.6\", stroke-linecap=\"round\", "
    "and stroke-linejoin=\"round\". Draw one simple object that reads at "
    "16 px. Keep 2 px of padding inside the viewBox. Use no text, no "
    "gradients, no filters, no embedded images, and no extra colours. "
    "Match the shipped set: four panes, a flask, angle brackets, a gear, "
    "and a house."
)


async def generate_glyph(prompt: str) -> str:
    provider_id = llm_config.get_default_provider() or llmgateway.default_provider_id()
    provider = llmgateway.get(provider_id)
    model = llm_config.get_model(provider_id)
    req = ChatRequest(
        messages=[{"role": "user", "content": (prompt or "").strip() or "a simple mark"}],
        model=model,
        system=GLYPH_SYSTEM,
        max_tokens=1200,
        temperature=0.4,
    )
    chunks: list[str] = []

    async def _read() -> None:
        async for event in provider.chat_stream(req):
            if isinstance(event, TextChunk):
                chunks.append(event.text)

    await asyncio.wait_for(_read(), timeout=30)
    return glyph_svg.validate_glyph("".join(chunks))


def rail_choice() -> dict[str, Any]:
    provider_id = llm_config.get_default_provider() or llmgateway.default_provider_id()
    return {
        "provider": provider_id,
        "model": llm_config.get_model(provider_id),
    }
