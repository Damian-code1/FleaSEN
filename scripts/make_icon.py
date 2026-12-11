"""Draw the FleaSEN application icon.

The mark keeps the shape language of the project it derives from: a dark
diamond, a blocky white glyph outlined in black that overruns the diamond on
every side, and a faint white halo on the transparent background.  Only the
letter changed.

Run with ``uv run python scripts/make_icon.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from PIL import Image, ImageDraw, ImageFilter

SCALE: Final = 4
SIZE: Final = 256
CANVAS: Final = SIZE * SCALE

DIAMOND_FILL: Final = (54, 54, 54, 255)
GLYPH_FILL: Final = (255, 255, 255, 255)
GLYPH_STROKE: Final = (0, 0, 0, 255)
HALO_ALPHA: Final = 110
STROKE_WIDTH: Final = 8 * SCALE
HALO_BLUR: Final = 4 * SCALE

ICO_SIZES: Final = (16, 24, 32, 48, 64, 128, 256)
OUTPUT: Final = Path(__file__).resolve().parent.parent / 'src' / 'fleasen' / 'assets'

# A rotated square, measured from the icon this one replaces.
_DIAMOND = ((127.5, 9.0), (246.0, 127.5), (127.5, 246.0), (9.0, 127.5))

# A blocky S: top bar, middle bar, bottom bar, joined by the upper-left and
# lower-right uprights.  Bar thickness and bounding box match the old glyph.
_LEFT: Final = 68
_RIGHT: Final = 196
_TOP: Final = 47
_BOTTOM: Final = 208
_BAR: Final = 39
_UPRIGHT: Final = 39

_GLYPH = (
    (_LEFT, _TOP),
    (_RIGHT, _TOP),
    (_RIGHT, _TOP + _BAR),
    (_LEFT + _UPRIGHT, _TOP + _BAR),
    (_LEFT + _UPRIGHT, 108),
    (_RIGHT, 108),
    (_RIGHT, _BOTTOM),
    (_LEFT, _BOTTOM),
    (_LEFT, _BOTTOM - _BAR),
    (_RIGHT - _UPRIGHT, _BOTTOM - _BAR),
    (_RIGHT - _UPRIGHT, 108 + _BAR),
    (_LEFT, 108 + _BAR),
)


def _scaled(points: tuple[tuple[float, float], ...]) -> list[tuple[float, float]]:
    return [(x * SCALE, y * SCALE) for x, y in points]


def _closed(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    return [*points, points[0]]


def render() -> Image.Image:
    """Return the icon at :data:`CANVAS` pixels square."""
    glyph = _scaled(_GLYPH)

    halo = Image.new('L', (CANVAS, CANVAS), 0)
    halo_draw = ImageDraw.Draw(halo)
    halo_draw.polygon(glyph, fill=255)
    halo_draw.line(_closed(glyph), fill=255, width=STROKE_WIDTH, joint='curve')
    halo = halo.filter(ImageFilter.GaussianBlur(HALO_BLUR))
    halo = halo.point(lambda value: value * HALO_ALPHA // 255)

    image = Image.new('RGBA', (CANVAS, CANVAS), (0, 0, 0, 0))
    image.paste(Image.new('RGBA', (CANVAS, CANVAS), (255, 255, 255, 255)), (0, 0), halo)

    draw = ImageDraw.Draw(image)
    draw.polygon(_scaled(_DIAMOND), fill=DIAMOND_FILL)
    draw.line(_closed(glyph), fill=GLYPH_STROKE, width=STROKE_WIDTH, joint='curve')
    draw.polygon(glyph, fill=GLYPH_FILL)
    return image


def main() -> None:
    """Write ``fleasen.ico`` and a 256 pixel preview."""
    image = render().resize((SIZE, SIZE), Image.Resampling.LANCZOS)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    image.save(OUTPUT / 'fleasen.png')
    image.save(
        OUTPUT / 'fleasen.ico',
        format='ICO',
        sizes=[(size, size) for size in ICO_SIZES],
    )
    print(f'wrote {OUTPUT / "fleasen.ico"}')


if __name__ == '__main__':
    main()
