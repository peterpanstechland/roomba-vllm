"""Latest-only frame bus.

Pattern: a single ``FrameBus`` instance is owned by the gateway / process,
written to by the ``VisionWorker`` (every produced frame), and read by anyone
who wants the *most recent* frame (agent, future snapshot endpoint, debug UI).

Crucial invariants:

- ``publish`` overwrites; there is no queue. Subscribers always get the freshest
  frame; intermediate frames are intentionally dropped.
- ``snapshot`` is non-blocking and returns ``None`` until the first publish.
- ``await_next`` lets a consumer wake up on the next frame without polling.

The image is shared (same ``PIL.Image`` reference) for zero-copy. Consumers
must not mutate it; if they need a different size / format, they ``.copy()``.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from PIL import Image


@dataclass(slots=True, frozen=True)
class FrameSnapshot:
    image: Image.Image
    frame_id: int
    label: str
    monotonic_ts: float


class FrameBus:
    """Single-slot pub/sub for the latest frame."""

    def __init__(self) -> None:
        self._latest: FrameSnapshot | None = None
        self._event = asyncio.Event()

    def publish(self, image: Image.Image, *, frame_id: int, label: str) -> None:
        self._latest = FrameSnapshot(
            image=image,
            frame_id=frame_id,
            label=label,
            monotonic_ts=time.monotonic(),
        )
        self._event.set()

    def snapshot(self) -> FrameSnapshot | None:
        return self._latest

    async def await_next(self, *, timeout: float | None = None) -> FrameSnapshot | None:
        """Wait until at least one frame newer than the current state lands."""
        self._event.clear()
        try:
            if timeout is None:
                await self._event.wait()
            else:
                await asyncio.wait_for(self._event.wait(), timeout=timeout)
        except TimeoutError:
            return None
        return self._latest
