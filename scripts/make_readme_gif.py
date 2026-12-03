"""Build docs/screenshots/tour.gif from the four README screenshots.

Run: uv run --with pillow python scripts/make_readme_gif.py  (needs ffmpeg on PATH)
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

SHOTS = Path(__file__).resolve().parent.parent / "docs" / "screenshots"
FRAMES = [
    ("oil-gas-map.png", "Map", "wells, pipelines and fields, with what needs attention in view"),
    (
        "oil-gas-network.png",
        "Network",
        "the gathering network traced end to end, constraints in red",
    ),
    ("oil-gas-well.png", "Asset page", "alarms, trends, 3D model and location for one well"),
    ("electricity-site.png", "Site view", "a substation in 3D, defects pinned where they are"),
]
WIDTH, BAR, SECONDS = 1200, 32, 3.5
FONT = "/System/Library/Fonts/HelveticaNeue.ttc"


def frame(i: int, name: str, title: str, desc: str) -> Image.Image:
    shot = Image.open(SHOTS / name).convert("RGB")
    shot = shot.resize((WIDTH, round(shot.height * WIDTH / shot.width)), Image.LANCZOS)
    img = Image.new("RGB", (WIDTH, shot.height + BAR), (28, 30, 34))
    img.paste(shot, (0, 0))
    d = ImageDraw.Draw(img)
    bold = ImageFont.truetype(FONT, 15, index=1)
    reg = ImageFont.truetype(FONT, 15, index=0)
    y = shot.height + BAR // 2
    d.text((16, y), title, font=bold, fill=(255, 255, 255), anchor="lm")
    d.text(
        (16 + d.textlength(title, font=bold) + 8, y),
        desc,
        font=reg,
        fill=(190, 194, 200),
        anchor="lm",
    )
    for j in range(len(FRAMES)):
        cx = WIDTH - 18 - (len(FRAMES) - 1 - j) * 12
        d.ellipse((cx - 3, y - 3, cx + 3, y + 3), fill=(255, 255, 255) if j == i else (90, 94, 100))
    return img


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        for i, spec in enumerate(FRAMES):
            frame(i, *spec).save(Path(tmp) / f"frame{i}.png")
        # A palette per frame keeps link and status colours intact.
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-framerate",
                f"1/{SECONDS}",
                "-i",
                str(Path(tmp) / "frame%d.png"),
                "-filter_complex",
                "[0:v]split[a][b];[a]palettegen=stats_mode=single[p];[b][p]paletteuse=new=1:dither=none",
                "-loop",
                "0",
                str(SHOTS / "tour.gif"),
            ],
            check=True,
        )
    print(SHOTS / "tour.gif")


if __name__ == "__main__":
    main()
