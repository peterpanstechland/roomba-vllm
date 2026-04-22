"""Synthetic camera — cycle PNG fixtures, overlay live HUD.

Why bother:

- CI / dev machines / no-camera Jetsons can run the full WebRTC + VLM
  pipeline identically to production.
- The HUD (frame counter + wall-clock + dwell label) makes it visually
  obvious the stream is alive end-to-end (browser sees ticking text).

The frame rate is honoured by an async ``asyncio.sleep`` between renders, so
this stays well under 1% CPU at 15fps × 640×480.
"""

from __future__ import annotations

import asyncio
import glob
import itertools
import logging
import time
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path

import av
from PIL import Image, ImageDraw, ImageFont

from perception.camera import CameraFrame, CameraSource

logger = logging.getLogger(__name__)


def _resolve_glob(pattern: str) -> list[Path]:
    matches = sorted(Path(p) for p in glob.glob(pattern))
    if not matches:
        raise FileNotFoundError(f"no fixture frames matched glob: {pattern}")
    return matches


def _try_font() -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    """Best-effort TTF lookup; fall back to bitmap font if nothing usable."""
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeMonoBold.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, 18)
            except OSError:
                continue
    return ImageFont.load_default()


class SyntheticCameraSource(CameraSource):
    """Cycle fixture PNGs, overlay HUD, yield as ``CameraFrame``."""

    def __init__(
        self,
        *,
        fixtures: list[Path],
        width: int,
        height: int,
        framerate: int,
        dwell_s: float,
    ) -> None:
        if framerate <= 0:
            raise ValueError("framerate must be positive")
        if dwell_s <= 0:
            raise ValueError("dwell_s must be positive")
        self._fixtures = fixtures
        self._width = width
        self._height = height
        self._framerate = framerate
        self._dwell_s = dwell_s
        self._font = _try_font()
        self._closed = False
        self._cycler = itertools.cycle(fixtures)
        self._cached: dict[Path, Image.Image] = {}

    @classmethod
    def from_glob(
        cls,
        pattern: str,
        *,
        width: int,
        height: int,
        framerate: int,
        dwell_s: float,
    ) -> SyntheticCameraSource:
        return cls(
            fixtures=_resolve_glob(pattern),
            width=width,
            height=height,
            framerate=framerate,
            dwell_s=dwell_s,
        )

    @property
    def kind(self) -> str:
        return "synthetic"

    @property
    def width(self) -> int:
        return self._width

    @property
    def height(self) -> int:
        return self._height

    @property
    def framerate(self) -> int:
        return self._framerate

    def _load_resized(self, path: Path) -> Image.Image:
        """Letterbox the fixture to the target resolution; cache per file."""
        cached = self._cached.get(path)
        if cached is not None:
            return cached
        with Image.open(path) as im:
            base = im.convert("RGB")
        scaled = base.copy()
        scaled.thumbnail((self._width, self._height), Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (self._width, self._height), (0, 0, 0))
        ox = (self._width - scaled.width) // 2
        oy = (self._height - scaled.height) // 2
        canvas.paste(scaled, (ox, oy))
        self._cached[path] = canvas
        return canvas

    def _overlay(self, base: Image.Image, *, label: str, sequence: int) -> Image.Image:
        canvas = base.copy()
        draw = ImageDraw.Draw(canvas)
        wall = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        line1 = f"SYNTHETIC  {label}"
        line2 = f"frame {sequence:06d}  {wall}"
        for y, text in ((6, line1), (28, line2)):
            draw.rectangle(((4, y - 2), (4 + 8 * len(text), y + 20)), fill=(0, 0, 0))
            draw.text((6, y), text, fill=(0, 255, 200), font=self._font)
        return canvas

    async def aclose(self) -> None:
        self._closed = True
        self._cached.clear()

    async def frames(self) -> AsyncIterator[CameraFrame]:
        period = 1.0 / self._framerate
        frames_per_dwell = max(1, int(self._dwell_s * self._framerate))
        sequence = 0
        next_at = time.monotonic()
        try:
            while not self._closed:
                fixture = next(self._cycler)
                base = self._load_resized(fixture)
                label = fixture.stem
                for _ in range(frames_per_dwell):
                    if self._closed:
                        break
                    rendered = self._overlay(base, label=label, sequence=sequence)
                    av_frame = av.VideoFrame.from_image(rendered)
                    av_frame.pts = None
                    cf = CameraFrame(
                        av_frame=av_frame,
                        monotonic_ts=time.monotonic(),
                        sequence=sequence,
                    )
                    sequence += 1
                    next_at += period
                    delay = next_at - time.monotonic()
                    if delay > 0:
                        await asyncio.sleep(delay)
                    else:
                        next_at = time.monotonic()
                    yield cf
        except asyncio.CancelledError:
            pass
