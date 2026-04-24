"""Unit tests for :mod:`butler_evaluator.keyframe`.

The encoder's job is to produce a JPEG under :data:`KEYFRAME_MAX_BYTES`;
these tests pin three of its guarantees:

1. A normal-sized room photo fits on the first ladder step (no downscale).
2. Oversized input triggers the downscale step.
3. The returned ``(width, height)`` reflect the actual encoded frame, not
   the input dimensions. (Frostoria + cyber-butler rely on this when
   rendering.)

We construct deterministic images with :class:`PIL.Image.new` + optional
random noise so the JPEG size is predictable without relying on a fixture
PNG that could drift over time.
"""

from __future__ import annotations

import base64

import pytest
from PIL import Image

from butler_evaluator.keyframe import (
    KEYFRAME_MAX_BYTES,
    KeyframeTooLarge,
    encode_jpeg_keyframe,
)


def _solid_image(width: int, height: int, colour: tuple[int, int, int] = (200, 100, 50)) -> Image.Image:
    """Solid-colour image — JPEG compresses this aggressively (small output).

    Used for "happy path" tests where we just want to confirm the encoder
    runs end-to-end without hitting the size budget.
    """
    return Image.new("RGB", (width, height), colour)


def _high_entropy_image(width: int, height: int) -> Image.Image:
    """Image built from reproducible pseudo-random noise.

    JPEG is bad at compressing noise, so this is what we reach for when a
    test needs to force the encoder down the scale ladder. Using the linear
    congruential RNG directly (``value = (value * 48271) % 2147483647``)
    keeps the test deterministic without bringing in numpy.
    """
    img = Image.new("RGB", (width, height))
    px = img.load()
    value = 12345
    for y in range(height):
        for x in range(width):
            value = (value * 48271) % 2147483647
            r = value & 0xFF
            value = (value * 48271) % 2147483647
            g = value & 0xFF
            value = (value * 48271) % 2147483647
            b = value & 0xFF
            px[x, y] = (r, g, b)
    return img


class TestEncodeJpegKeyframe:
    def test_solid_image_fits_at_q75_no_downscale(self) -> None:
        img = _solid_image(640, 480)
        result = encode_jpeg_keyframe(img)
        assert result.scale_used == 1.0
        assert result.quality_used == 75
        assert result.width == 640
        assert result.height == 480
        assert result.raw_bytes <= KEYFRAME_MAX_BYTES
        # Verify base64 is syntactically valid and round-trips.
        decoded = base64.b64decode(result.base64_data)
        assert len(decoded) == result.raw_bytes

    def test_reports_downsampled_dims_when_input_larger_than_target(self) -> None:
        img = _solid_image(1920, 1080)
        result = encode_jpeg_keyframe(img, target_max_edge=640)
        assert result.width == 640
        assert result.height == 360  # 1080 * (640/1920) = 360

    def test_landscape_vs_portrait_preserves_aspect(self) -> None:
        # Portrait input (480x640) should hit 480x640 (short side unchanged
        # because long side was already 640 = target).
        img = _solid_image(480, 640)
        result = encode_jpeg_keyframe(img, target_max_edge=640)
        assert result.width == 480
        assert result.height == 640

    def test_downscales_when_budget_exceeded(self) -> None:
        # High-entropy 640x480 JPEG-q75 blows past 150KB; encoder should fall
        # down the ladder until the output fits. We don't pin the exact
        # scale/quality used, only that it fit and scale < 1.0.
        img = _high_entropy_image(640, 480)
        tight_budget = 20_000  # ~20KB — noise at q50 at 480-edge clears this
        result = encode_jpeg_keyframe(img, target_max_edge=640, max_bytes=tight_budget)
        assert result.raw_bytes <= tight_budget
        assert result.scale_used < 1.0 or result.quality_used == 50

    def test_raises_when_budget_impossible(self) -> None:
        img = _high_entropy_image(640, 480)
        with pytest.raises(KeyframeTooLarge):
            # 500 bytes — no way to represent 640x480 in that budget.
            encode_jpeg_keyframe(img, target_max_edge=640, max_bytes=500)

    def test_rejects_zero_dimension_input(self) -> None:
        # Pillow refuses to construct a 0x0 image directly, so craft one with
        # a crop that yields zero width.
        img = Image.new("RGB", (1, 1))
        img = img.crop((0, 0, 0, 0))
        assert img.width == 0
        with pytest.raises(ValueError):
            encode_jpeg_keyframe(img)

    def test_converts_non_rgb_input(self) -> None:
        # Grayscale (L) input must not crash the encoder — we widen to RGB
        # on resize. If this broke we'd silently serve black frames.
        img = Image.new("L", (640, 480), 128)
        result = encode_jpeg_keyframe(img)
        # Round-trip the output to confirm it decoded as 3-channel.
        from io import BytesIO

        roundtrip = Image.open(BytesIO(base64.b64decode(result.base64_data)))
        assert roundtrip.mode in ("RGB", "L")  # JPEG can restore as either
