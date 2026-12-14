from __future__ import annotations

import io
from pathlib import Path

from PIL import Image
from vl_convert import svg_to_png


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "frontend" / "public" / "favicon.svg"
# The full emblem turns to mush at tiny sizes, so 16-32 px use a simplified variant.
SMALL_SOURCE = Path(__file__).with_name("icon-small.svg")
OUTPUT = Path(__file__).with_name("OpenSportsAnalyst.ico")
SIZES = [16, 24, 32, 48, 64, 128, 256]
SMALL_MAX = 32


def render(source: Path) -> Image.Image:
    png = svg_to_png(source.read_text(encoding="utf-8"), scale=4)
    with Image.open(io.BytesIO(png)) as image:
        return image.convert("RGBA")


def main() -> None:
    master = render(SOURCE)
    small = render(SMALL_SOURCE) if SMALL_SOURCE.exists() else master
    frames = [
        (small if size <= SMALL_MAX else master).resize((size, size), Image.Resampling.LANCZOS)
        for size in SIZES
    ]
    largest = frames[-1]
    largest.save(
        OUTPUT,
        format="ICO",
        sizes=[(size, size) for size in SIZES],
        append_images=frames[:-1],
    )
    print(f"Generated {OUTPUT}")


if __name__ == "__main__":
    main()
