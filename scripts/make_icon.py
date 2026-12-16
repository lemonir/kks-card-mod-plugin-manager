#!/usr/bin/env python3
"""Generate the KKS Studio Desk icon assets (SVG + multi-resolution Windows ICO).

Uses only the Python standard library and Pillow (PIL.Image / PIL.ImageDraw);
there are no native Cairo/librsvg dependencies, so it works on
win-x64, win-x86 and win-arm64.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = ROOT / "assets"

# Editorial palette: Warm Paper / Deep Ink / Terracotta Brick
PAPER = (245, 240, 230, 255)      # #F5F0E6
INK = (30, 27, 24, 255)           # #1E1B18
TERRACOTTA = (166, 61, 43, 255)   # #A63D2B

SIZE = 64
SUPERSAMPLE = 16                 # 64 * 16 = 1024 (4x the largest 256px ICO frame)
CANVAS = SIZE * SUPERSAMPLE
ICO_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]

SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">
  <rect width="64" height="64" rx="10" fill="#F5F0E6"/>
  <rect x="4" y="4" width="56" height="56" rx="7" fill="none" stroke="#1E1B18" stroke-width="2"/>
  <rect x="13" y="12" width="24" height="33" rx="2" fill="#F5F0E6" stroke="#1E1B18" stroke-width="1.75"/>
  <rect x="22" y="19" width="24" height="33" rx="2" fill="#F5F0E6" stroke="#1E1B18" stroke-width="1.75"/>
  <rect x="27" y="24" width="8" height="8" fill="#A63D2B"/>
  <rect x="27" y="37" width="14" height="2" fill="#1E1B18"/>
  <rect x="27" y="42" width="9" height="2" fill="#1E1B18"/>
  <path d="M49 54H54V49" fill="none" stroke="#A63D2B" stroke-width="2" stroke-linecap="butt" stroke-linejoin="miter"/>
</svg>
"""


def _px(value: float) -> int:
    return int(round(value * SUPERSAMPLE))


def _draw_emblem() -> Image.Image:
    """Draw the emblem at 1024x1024 (supersampled) matching the SVG geometry."""
    img = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Warm Paper tile
    draw.rounded_rectangle(
        [0, 0, CANVAS - 1, CANVAS - 1], radius=_px(10), fill=PAPER
    )

    def stroke_rounded_rect(
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        radius: float,
        stroke_width: float,
        outline: tuple[int, int, int, int],
        fill: tuple[int, int, int, int] | None = None,
    ) -> None:
        if fill is not None:
            draw.rounded_rectangle(
                [_px(x0), _px(y0), _px(x1), _px(y1)],
                radius=_px(radius),
                fill=fill,
            )
        half = stroke_width / 2.0
        draw.rounded_rectangle(
            [_px(x0 - half), _px(y0 - half), _px(x1 + half), _px(y1 + half)],
            radius=_px(radius + half),
            outline=outline,
            width=max(1, _px(stroke_width)),
        )

    # Crisp stationery frame
    stroke_rounded_rect(4, 4, 60, 60, 7, 2.0, INK)

    # Layered card silhouette
    stroke_rounded_rect(13, 12, 37, 45, 2, 1.75, INK, fill=PAPER)
    stroke_rounded_rect(22, 19, 46, 52, 2, 1.75, INK, fill=PAPER)

    # Terracotta module block module slot
    draw.rectangle([_px(27), _px(24), _px(35) - 1, _px(32) - 1], fill=TERRACOTTA)

    # Minimal ink rules on the front card
    draw.rectangle([_px(27), _px(37), _px(41) - 1, _px(39) - 1], fill=INK)
    draw.rectangle([_px(27), _px(42), _px(36) - 1, _px(44) - 1], fill=INK)

    # Precision corner bracket (butt cap / miter join matching SVG path M49 54H54V49)
    draw.rectangle([_px(49), _px(53), _px(55) - 1, _px(55) - 1], fill=TERRACOTTA)
    draw.rectangle([_px(53), _px(49), _px(55) - 1, _px(55) - 1], fill=TERRACOTTA)

    return img


def _write_svg(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SVG, encoding="utf-8")


def _write_ico(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    master = _draw_emblem()
    resample = getattr(Image, "Resampling", Image).LANCZOS

    frames: dict[tuple[int, int], Image.Image] = {
        size: master.resize(size, resample) for size in ICO_SIZES
    }
    base = frames[(256, 256)]
    append = [frames[size] for size in ICO_SIZES if size != (256, 256)]
    try:
        base.save(path, format="ICO", sizes=ICO_SIZES, append_images=append)
    except TypeError:
        # Older Pillow releases do not accept append_images for ICO
        base.save(path, format="ICO", sizes=ICO_SIZES)


def main() -> int:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    svg_path = ASSETS_DIR / "icon.svg"
    ico_path = ASSETS_DIR / "KKS-Studio-Desk.ico"

    _write_svg(svg_path)
    _write_ico(ico_path)

    for generated in (svg_path, ico_path):
        print(f"{generated.as_posix()} ({generated.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
