from switchbay.glyph_svg import GlyphError, validate_glyph
import pytest

GOOD = '''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">
  <path d="M8.4 7.2 4.2 12l4.2 4.8" stroke="currentColor" stroke-width="1.6"
        stroke-linecap="round" stroke-linejoin="round"/>
</svg>'''


def test_validate_accepts_shipped_style():
    assert "<svg" in validate_glyph(GOOD)


def test_validate_rejects_script():
    bad = GOOD.replace("</svg>", "<script>alert(1)</script></svg>")
    with pytest.raises(GlyphError):
        validate_glyph(bad)


def test_validate_rejects_wrong_viewbox():
    with pytest.raises(GlyphError):
        validate_glyph(GOOD.replace("0 0 24 24", "0 0 16 16"))
