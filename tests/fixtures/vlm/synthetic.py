"""Generate deterministic test frames for VLM benchmarks.

Each frame has *known* content so we can sanity-check whether a model is
actually "seeing" the image:

- ``living_room``  : labelled rectangles imitating a sofa / TV / table layout
- ``ocr_card``     : a card with multi-line printed text (tests OCR ability)
- ``hazard_scene`` : a "spill" + "knife on floor" tableau for safety prompts

Generated PNGs are cached under ``tests/fixtures/vlm/_generated/`` so they
behave like ordinary on-disk fixtures (and the bench CLI can ``--images`` them).

Run this module directly to (re)generate:

    uv run python -m tests.fixtures.vlm.synthetic
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

GEN_DIR = Path(__file__).parent / "_generated"


@dataclass(frozen=True)
class Fixture:
    name: str
    description: str

    @property
    def path(self) -> Path:
        return GEN_DIR / f"{self.name}.png"


FIXTURES: tuple[Fixture, ...] = (
    Fixture(
        "living_room",
        "Stylised living-room top-down: green sofa, black TV, brown table, red toy on floor.",
    ),
    Fixture(
        "ocr_card",
        "Black-on-white printed card with a 4-line shopping list (OCR sanity check).",
    ),
    Fixture(
        "hazard_scene",
        "Kitchen-floor scene: blue water spill and a yellow knife icon (safety prompt test).",
    ),
)


def _font(size: int) -> ImageFont.ImageFont:
    # Stick to PIL's default bitmap font so this works in any minimal image
    # (no DejaVu / Liberation needed). Size is best-effort.
    try:
        return ImageFont.truetype("DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default()


def _living_room(size: tuple[int, int] = (640, 480)) -> Image.Image:
    img = Image.new("RGB", size, (240, 235, 220))  # warm wall colour
    d = ImageDraw.Draw(img)
    w, h = size
    # floor band
    d.rectangle((0, h * 2 // 3, w, h), fill=(180, 150, 110))
    # sofa
    d.rounded_rectangle((40, 200, 280, 360), radius=20, fill=(80, 140, 90))
    d.text((90, 260), "SOFA", fill="white", font=_font(28))
    # TV
    d.rectangle((360, 90, 600, 240), fill=(20, 20, 20))
    d.text((420, 150), "TV", fill="white", font=_font(36))
    # coffee table
    d.rectangle((300, 300, 480, 380), fill=(120, 80, 50))
    d.text((340, 325), "TABLE", fill="white", font=_font(22))
    # toy on the floor
    d.ellipse((520, 400, 580, 460), fill=(220, 30, 30))
    d.text((512, 462), "toy", fill="black", font=_font(16))
    return img


def _ocr_card(size: tuple[int, int] = (640, 480)) -> Image.Image:
    img = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(img)
    d.rectangle((20, 20, size[0] - 20, size[1] - 20), outline="black", width=4)
    title_font = _font(36)
    body_font = _font(28)
    d.text((60, 50), "Shopping list", fill="black", font=title_font)
    lines = [
        "1. Milk - 2 bottles",
        "2. Eggs - one dozen",
        "3. Bread - whole grain",
        "4. Apples - 6",
    ]
    for i, line in enumerate(lines):
        d.text((60, 130 + i * 60), line, fill="black", font=body_font)
    return img


def _hazard_scene(size: tuple[int, int] = (640, 480)) -> Image.Image:
    img = Image.new("RGB", size, (220, 220, 215))
    d = ImageDraw.Draw(img)
    w, h = size
    # tile grid for the floor
    for x in range(0, w, 80):
        d.line((x, 0, x, h), fill=(190, 190, 185), width=1)
    for y in range(0, h, 80):
        d.line((0, y, w, y), fill=(190, 190, 185), width=1)
    # water spill
    d.ellipse((140, 200, 380, 360), fill=(70, 130, 230))
    d.text((180, 270), "SPILL", fill="white", font=_font(28))
    # knife icon
    d.polygon([(440, 320), (560, 360), (440, 360)], fill=(220, 200, 60))
    d.rectangle((430, 350, 460, 380), fill=(80, 50, 20))
    d.text((430, 390), "knife", fill="black", font=_font(20))
    return img


_BUILDERS = {
    "living_room": _living_room,
    "ocr_card": _ocr_card,
    "hazard_scene": _hazard_scene,
}


def ensure_fixtures(force: bool = False) -> list[Path]:
    GEN_DIR.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for fx in FIXTURES:
        if force or not fx.path.is_file():
            img = _BUILDERS[fx.name]()
            img.save(fx.path, format="PNG")
        paths.append(fx.path)
    return paths


if __name__ == "__main__":
    for p in ensure_fixtures(force=True):
        print(p)
