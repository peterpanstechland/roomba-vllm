"""``av.VideoFrame`` → QR string via OpenCV's built-in detector.

OpenCV is already an indirect perception dep (via aiortc/PyAV ecosystem on
Jetson) and its ``QRCodeDetector`` is pure CPU and reasonably robust for a
held phone at ~30 cm. Per PAIRING-QR.md §3.2 we start with this over pyzbar
to avoid a new apt-level (libzbar0) dependency.

Design choices:

- Work is offloaded to the default thread pool via ``asyncio.to_thread`` so a
  slow frame (dense scene, motion blur) can never stall the perception pump.
- We convert ``av.VideoFrame`` → ndarray inside the worker thread (zero-copy
  from the PyAV buffer when possible). Doing the conversion outside the
  thread would serialise GIL-heavy PyAV calls against the main loop.
- The detector is long-lived per consumer instance; cv2 internally warms a
  cache and re-creating it per frame costs ~5x CPU.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

import cv2
import numpy as np
from av import VideoFrame

logger = logging.getLogger(__name__)


@dataclass(slots=True, frozen=True)
class QrDetection:
    """Result of one successful decode. ``points`` is kept for a future UI
    overlay (draw the QR box on the live preview); callers that just want
    the payload string can ignore it."""

    data: str
    points: list[tuple[float, float]] | None


class QrDecoder:
    """Thin wrapper around ``cv2.QRCodeDetector`` that takes an ``av.VideoFrame``
    and returns the first decoded string, or None if nothing readable was
    found. One instance per :class:`PairingFrameConsumer`."""

    def __init__(self) -> None:
        self._detector = cv2.QRCodeDetector()

    async def detect_async(self, frame: VideoFrame) -> QrDetection | None:
        """Offload detection to the thread pool so decode latency never
        back-pressures the camera pump."""
        return await asyncio.to_thread(self._detect_sync, frame)

    def _detect_sync(self, frame: VideoFrame) -> QrDetection | None:
        try:
            arr = _video_frame_to_bgr(frame)
        except Exception:  # noqa: BLE001 — defensive: PyAV conversion is C-heavy
            logger.warning("qr: VideoFrame→ndarray failed", exc_info=True)
            return None
        try:
            data, points, _straight = self._detector.detectAndDecode(arr)
        except cv2.error:
            logger.debug("qr: detectAndDecode raised", exc_info=True)
            return None
        if not data:
            return None
        pts = _points_to_list(points)
        return QrDetection(data=data, points=pts)


def _video_frame_to_bgr(frame: VideoFrame) -> np.ndarray:
    """Convert an ``av.VideoFrame`` to the BGR uint8 ndarray cv2 wants.

    ``to_ndarray(format='bgr24')`` makes PyAV do the YUV→BGR in libswscale;
    this is the same path ``frame_source_adapter`` uses for PIL conversion,
    so the camera's native pixel format doesn't matter here.
    """
    return frame.to_ndarray(format="bgr24")


def _points_to_list(points: np.ndarray | None) -> list[tuple[float, float]] | None:
    if points is None or len(points) == 0:
        return None
    flat = np.asarray(points, dtype=float).reshape(-1, 2)
    return [(float(x), float(y)) for x, y in flat]
