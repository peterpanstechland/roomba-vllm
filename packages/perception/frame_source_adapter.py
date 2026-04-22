"""Adapter: present a perception ``CameraSource`` to ``vision.VisionWorker``.

Why an adapter rather than re-using the camera generator directly:

- The camera produces ``av.VideoFrame``s at the camera's native rate (e.g.
  15-30fps). The VLM only wants a small fraction of those (~1.5fps), and
  always wants the *latest* one (never a backlog).
- The vision worker speaks ``vision.FrameSource`` (PIL.Image, async generator
  paced at ``fps``). This adapter wakes on every camera push, keeps the
  newest frame in a single slot, and emits at the vision target cadence.

This keeps WebRTC smooth (its own track has the full fps) while the VLM
loop stays predictable and never starves on stale frames.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator

from perception.camera import CameraFrame
from vision.frame_source import Frame, FrameSource

logger = logging.getLogger(__name__)


class CameraFrameSource(FrameSource):
    """Latest-frame view of a ``CameraSource``, paced at ``fps`` for the VLM."""

    def __init__(self, *, kind_label: str, fps: float) -> None:
        super().__init__(fps=fps)
        self._kind_label = kind_label
        self._latest: CameraFrame | None = None
        self._event = asyncio.Event()
        self._closed = False

    @property
    def kind(self) -> str:  # type: ignore[override]
        return self._kind_label

    def publish(self, cf: CameraFrame) -> None:
        """Called by the perception pump for every captured frame."""
        if self._closed:
            return
        self._latest = cf
        self._event.set()

    async def aclose(self) -> None:
        self._closed = True
        self._event.set()

    async def frames(self) -> AsyncIterator[Frame]:
        """Yield the latest captured frame at ``fps``.

        We wait on ``_event`` only for the *very first* frame; afterwards we
        pace strictly with ``asyncio.sleep`` so the caller sees fps even when
        the camera is delivering at 10× that rate. If no new frame has arrived
        between yields we re-yield the same one (the vision worker will skip
        duplicates via its session lock at trivial cost).
        """
        interval = 1.0 / self.fps
        frame_id = 0
        while not self._closed:
            if self._latest is None:
                await self._event.wait()
                if self._closed:
                    return
                self._event.clear()
                continue
            cf = self._latest
            frame_id += 1
            try:
                pil = cf.av_frame.to_image()
            except Exception:  # noqa: BLE001 — a corrupt decode shouldn't kill the loop
                logger.warning("CameraFrameSource: to_image failed; skipping frame")
                await asyncio.sleep(interval)
                continue
            yield Frame(
                id=frame_id,
                image=pil,
                label=self._kind_label,
                monotonic_ts=cf.monotonic_ts,
            )
            await asyncio.sleep(interval)
