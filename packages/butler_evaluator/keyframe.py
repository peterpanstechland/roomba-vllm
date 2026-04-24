"""Keyframe JPEG encoding + Base64 packing with a strict size budget.

``device_runtime.evaluation.IpcKeyFrame`` declares ``base64: str`` capped at
200 000 chars, which is ~150 KB of actual JPEG. This module owns the
"squeeze a PIL.Image into that envelope" policy:

1. Start at ``(target_max_edge, quality=75)`` — good for 640x480 rooms.
2. If over budget, drop quality to 50.
3. If still over, scale the long edge down by 25% and retry at q=75, then q=50.
4. Give up after ``max_passes`` and raise :class:`KeyframeTooLarge`.

The step ladder is deterministic so (a) the same scene always produces the
same base64 in tests, (b) unit tests can pin the bytes.

Output metadata (``width``, ``height``) reflect the **final** downsampled
dims so device_runtime + Frostoria see the actual rendered frame, not the
original camera resolution.
"""

from __future__ import annotations

import base64
import io
import logging
from dataclasses import dataclass

from PIL import Image

logger = logging.getLogger(__name__)

KEYFRAME_MAX_BYTES: int = 150_000
"""Raw JPEG byte budget. Base64 inflates by ~4/3, so 150 000 raw bytes maps
to ~200 000 base64 chars — one buffer byte shy of the device_runtime cap.
Pinning to raw bytes (not base64 chars) means the JPEG encoder can reason
about a fixed target size instead of a moving one."""


QUALITY_LADDER: tuple[int, ...] = (75, 50)
"""JPEG qualities to try at each size. q=75 is visually indistinguishable
from lossless for indoor scenes; q=50 is the "we really need this to fit"
bail-out. Anything below 50 starts blocking up colours badly enough that a
VLM might disagree with itself, so we'd rather downscale than go lower."""


SCALE_LADDER: tuple[float, ...] = (1.0, 0.75, 0.5)
"""Fractions of the starting (``target_max_edge``) long edge to try. 0.5 is
the floor; below that, the image stops being useful for "did someone clean
the desk" style decisions. We error out rather than emit a blurry postage
stamp."""


class KeyframeTooLarge(RuntimeError):
    """Raised when no (scale, quality) on the ladder produces a JPEG under
    :data:`KEYFRAME_MAX_BYTES`. Caller should surface this as
    ``KEYFRAME_ENCODING_FAILED`` in the result callback — it's an evaluator
    fault, not a VLM fault."""


@dataclass(slots=True, frozen=True)
class EncodedKeyframe:
    """Output of :func:`encode_jpeg_keyframe`.

    ``base64_data`` is the ASCII payload ready to plug into
    :class:`butler_evaluator.schemas.Keyframe.base64`. ``width`` / ``height``
    are the **encoded** dimensions (post-downsample, not the input image).
    """

    base64_data: str
    width: int
    height: int
    raw_bytes: int
    quality_used: int
    scale_used: float


def encode_jpeg_keyframe(
    image: Image.Image,
    *,
    target_max_edge: int = 640,
    max_bytes: int = KEYFRAME_MAX_BYTES,
) -> EncodedKeyframe:
    """Deterministically fit ``image`` into a JPEG under ``max_bytes``.

    Steps through the (scale, quality) ladder defined at module scope and
    returns the first combination that fits. Raises :class:`KeyframeTooLarge`
    if the whole ladder is exhausted — extremely unusual for 640-pixel-long
    room photos, possible for high-entropy outdoor scenes.
    """
    if image.width <= 0 or image.height <= 0:
        raise ValueError("encode_jpeg_keyframe: image has zero dimension")

    long_edge = max(image.width, image.height)
    base_long_edge = min(long_edge, target_max_edge)

    for scale in SCALE_LADDER:
        edge = max(1, int(round(base_long_edge * scale)))
        scaled = _resize_to_long_edge(image, edge)
        for quality in QUALITY_LADDER:
            raw = _encode_jpeg(scaled, quality=quality)
            if len(raw) <= max_bytes:
                b64 = base64.b64encode(raw).decode("ascii")
                logger.debug(
                    "encode_jpeg_keyframe: fit at scale=%.2f q=%d size=%d",
                    scale,
                    quality,
                    len(raw),
                )
                return EncodedKeyframe(
                    base64_data=b64,
                    width=scaled.width,
                    height=scaled.height,
                    raw_bytes=len(raw),
                    quality_used=quality,
                    scale_used=scale,
                )
    raise KeyframeTooLarge(
        f"no (scale, quality) combination on the ladder produced a JPEG "
        f"under {max_bytes} bytes for {image.width}x{image.height} input"
    )


def _resize_to_long_edge(image: Image.Image, long_edge: int) -> Image.Image:
    """Resize preserving aspect ratio so the longer side equals ``long_edge``.

    Always converts to RGB — JPEG doesn't carry alpha and grayscale input is
    fine to widen. We use ``Image.Resampling.LANCZOS`` to preserve text-like
    detail, which is what the VLM trips on most often.
    """
    rgb = image if image.mode == "RGB" else image.convert("RGB")
    current_long = max(rgb.width, rgb.height)
    if current_long == long_edge:
        return rgb
    scale = long_edge / current_long
    new_w = max(1, int(round(rgb.width * scale)))
    new_h = max(1, int(round(rgb.height * scale)))
    return rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)


def _encode_jpeg(image: Image.Image, *, quality: int) -> bytes:
    """Serialise to JPEG bytes with EXIF stripped (privacy) and no subsampling
    change. The caller picks ``quality`` from :data:`QUALITY_LADDER`."""
    buf = io.BytesIO()
    image.save(
        buf,
        format="JPEG",
        quality=quality,
        optimize=True,
        exif=b"",  # strip camera metadata; see §6.2 of INTEGRATION doc
    )
    return buf.getvalue()
