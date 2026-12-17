from __future__ import annotations

import io
from pathlib import Path

from PIL import Image
from vl_convert import svg_to_png


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "frontend" / "public" / "favicon.svg"
OUTPUT = Path(__file__).with_name("OpenSportsAnalyst.ico")
SIZES = [16, 24, 32, 48, 64, 128, 256]


def render(source: Path) -> Image.Image:
    png = svg_to_png(source.read_text(encoding="utf-8"), scale=4)
    with Image.open(io.BytesIO(png)) as image:
        return image.convert("RGBA")


def main() -> None:
    # Every size, 16 px included, shows the full emblem (balls, bars, trend arrow and ring).
    master = render(SOURCE)
    frames = [master.resize((size, size), Image.Resampling.LANCZOS) for size in SIZES]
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
