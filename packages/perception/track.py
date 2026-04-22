"""``CameraVideoTrack`` — bridge a ``CameraSource`` into aiortc.

Semantics:

- A bounded internal queue (size 1) drops the oldest pending frame when a new
  one arrives. This guarantees the WebRTC encoder always sees the *freshest*
  capture and never builds a stale backlog (which would manifest as growing
  latency for the viewer).
- ``recv()`` overrides ``VideoStreamTrack.recv`` to assign monotonic PTS via
  the parent class's ``next_timestamp`` helper. aiortc's ``MediaRelay`` picks
  this up unchanged when fanning out to multiple peers.
"""

from __future__ import annotations

import asyncio
import logging

import av
from aiortc import VideoStreamTrack

from perception.camera import CameraFrame

logger = logging.getLogger(__name__)


class CameraVideoTrack(VideoStreamTrack):
    """One-frame queue + latest-wins push, fed by ``PerceptionHost`` pump loop."""

    kind = "video"

    def __init__(self) -> None:
        super().__init__()
        self._queue: asyncio.Queue[CameraFrame] = asyncio.Queue(maxsize=1)
        self._stopped = False
        self.dropped: int = 0
        self.delivered: int = 0

    def push(self, cf: CameraFrame) -> None:
        """Replace any pending frame; oldest dropped silently (logged in stats)."""
        if self._stopped:
            return
        if self._queue.full():
            try:
                self._queue.get_nowait()
                self.dropped += 1
            except asyncio.QueueEmpty:
                pass
        try:
            self._queue.put_nowait(cf)
        except asyncio.QueueFull:
            self.dropped += 1

    async def recv(self) -> av.VideoFrame:
        cf = await self._queue.get()
        pts, time_base = await self.next_timestamp()
        cf.av_frame.pts = pts
        cf.av_frame.time_base = time_base
        self.delivered += 1
        return cf.av_frame

    def stop(self) -> None:
        self._stopped = True
        try:
            super().stop()
        except Exception:  # noqa: BLE001 — aiortc may already have torn down
            pass
