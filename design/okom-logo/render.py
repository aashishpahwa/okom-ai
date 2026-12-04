"""Render the two raster brand assets. This file is their only source.

`favicon.svg` ships as vector and needs nothing. These two cannot:

  web/public/apple-touch-icon.png   180x180, iOS applies its own corner mask
  web/public/og.png                 1200x630, and no scraper accepts an SVG

The touch icon is pure geometry and mirrors `favicon.svg` exactly, minus the corner
radius. The social card has to set the wordmark in real Bricolage Grotesque, which is why
this is a rasteriser and not a hand-written SVG.

Pillow and the three brand fonts are deliberately *not* project dependencies: this runs by
hand when the mark changes, not in CI or the image build. Fetch the fonts into a scratch
directory first (Bricolage Grotesque variable, Instrument Serif Italic, Space Mono), then:

    .venv\\Scripts\\python design/okom-logo/render.py <font-dir>

Everything is drawn at SS times final size and downsampled, because Pillow's shape
primitives are not antialiased.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

SS = 3

INK = "#0f1f1a"
CREAM = "#f5f2ea"
LIME = "#c9f558"
INK_MUTED = "#3a5a4c"
INK_SUBTLE = "#6b7570"

OUT = Path(__file__).resolve().parents[2] / "web" / "public"


def _bricolage(fonts: Path, size: int) -> ImageFont.FreeTypeFont:
    """Bricolage at display optical size and the 700 weight the wordmark uses."""
    font = ImageFont.truetype(str(fonts / "bricolage.ttf"), size)
    # Axis order is the order get_variation_axes reports: optical size, weight, width.
    font.set_variation_by_axes([96, 700, 100])
    return font


def _tracked(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: str,
    tracking: float,
) -> None:
    """Draw text with letter spacing, which Pillow has no notion of."""
    x, y = xy
    for char in text:
        draw.text((x, y), char, font=font, fill=fill, anchor="ls")
        x += draw.textlength(char, font=font) + tracking


def monogram(size: int) -> Image.Image:
    """The `o` and its full stop on ink. Geometry matches favicon.svg's 64-unit grid."""
    px = size * SS
    unit = px / 64
    img = Image.new("RGB", (px, px), INK)
    draw = ImageDraw.Draw(img)

    def circle(cx: float, cy: float, r: float, colour: str) -> None:
        draw.ellipse(
            [(cx - r) * unit, (cy - r) * unit, (cx + r) * unit, (cy + r) * unit], fill=colour
        )

    # The ring is an outer cream disc with the ink punched back out, so its weight is the
    # difference of the two radii: 15.75 - 8.25 is the 7.5 stroke in the SVG.
    circle(25.5, 32, 15.75, CREAM)
    circle(25.5, 32, 8.25, INK)
    circle(49.5, 43.25, 4.5, LIME)

    return img.resize((size, size), Image.LANCZOS)


def og_card(fonts: Path) -> Image.Image:
    """1200x630: the pill at display size, the one lyrical line, and a mono footer."""
    w, h = 1200 * SS, 630 * SS
    pad = 60 * SS
    img = Image.new("RGB", (w, h), CREAM)
    draw = ImageDraw.Draw(img)

    word_font = _bricolage(fonts, 132 * SS)
    line_font = ImageFont.truetype(str(fonts / "instrument-italic.ttf"), 46 * SS)
    mono_font = ImageFont.truetype(str(fonts / "spacemono.ttf"), 17 * SS)

    # --- measure the pill against a baseline of 0, then place the block ---------------
    word_box = draw.textbbox((0, 0), "okom", font=word_font, anchor="ls")
    dot_d = 22 * SS
    pill_w = int(52 * SS + (word_box[2] - word_box[0]) + 18 * SS + dot_d + 52 * SS)
    pill_top_from_baseline = word_box[1] - 26 * SS
    pill_h = int(34 * SS - pill_top_from_baseline)

    line_box = draw.textbbox((0, 0), "Outreach that builds itself.", font=line_font, anchor="ls")
    line_h = line_box[3] - line_box[1]

    footer_h = 26 * SS + (17 * SS)
    stack_h = pill_h + 34 * SS + line_h
    stack_top = pad + ((h - pad - footer_h - pad) - stack_h) // 2

    # --- the pill ---------------------------------------------------------------------
    baseline = stack_top - pill_top_from_baseline
    draw.rounded_rectangle(
        [pad, stack_top, pad + pill_w, stack_top + pill_h], radius=pill_h // 2, fill=INK
    )
    word_x = pad + 52 * SS
    draw.text((word_x, baseline), "okom", font=word_font, fill=CREAM, anchor="ls")
    dot_x = word_x + (word_box[2] - word_box[0]) + 18 * SS
    draw.ellipse([dot_x, baseline - dot_d, dot_x + dot_d, baseline], fill=LIME)

    # --- the one lyrical line ---------------------------------------------------------
    line_baseline = stack_top + pill_h + 34 * SS - line_box[1]
    draw.text(
        (pad, line_baseline), "Outreach that builds itself.", font=line_font, fill=INK_MUTED, anchor="ls"
    )

    # --- the footer -------------------------------------------------------------------
    rule_y = h - pad - (17 * SS) - 26 * SS
    draw.rectangle([pad, rule_y, w - pad, rule_y + int(1.5 * SS)], fill=INK)
    foot_baseline = h - pad
    tracking = 0.18 * 17 * SS
    _tracked(draw, (pad, foot_baseline), "BY KOSO", mono_font, INK, tracking)
    right = "OKOM.AI · CLOSED BETA"
    right_w = sum(draw.textlength(c, font=mono_font) + tracking for c in right) - tracking
    _tracked(draw, (int(w - pad - right_w), foot_baseline), right, mono_font, INK_SUBTLE, tracking)

    return img.resize((1200, 630), Image.LANCZOS)


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    fonts = Path(sys.argv[1])
    OUT.mkdir(parents=True, exist_ok=True)

    icon = monogram(180)
    icon.save(OUT / "apple-touch-icon.png")
    print(f"apple-touch-icon.png {icon.size[0]}x{icon.size[1]}")

    card = og_card(fonts)
    card.save(OUT / "og.png")
    print(f"og.png {card.size[0]}x{card.size[1]}")


if __name__ == "__main__":
    main()
