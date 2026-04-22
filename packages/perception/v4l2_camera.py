"""V4L2 camera source — opens ``/dev/videoN`` via PyAV.

Design points:

- ``av.open(format='v4l2')`` is *blocking*; we offload demux/decode to an
  executor so the asyncio loop never stalls.
- We expose frames as an async generator and reconnect with exponential
  backoff (1, 2, 4, 8s, capped) when the device disappears or returns EOF.
- We honour the negotiated framerate by only enqueuing decoded frames; the
  WebRTC track and the VLM adapter pull at their own cadences via the
  ``MediaRelay`` fan-out, never blocking the producer.
- We pass ``timeout=(open, read)`` to ``av.open`` so that ``demux()`` can't
  block forever even if the camera goes silent. A timed-out demux is treated
  as "no frame this slice", which lets ``aclose()`` actually take effect (the
  blocking thread can't be cancelled by asyncio, so it has to come back on
  its own to notice ``self._closed``).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator

import av

from perception.camera import CameraFrame, CameraSource

logger = logging.getLogger(__name__)


class V4L2CameraSource(CameraSource):
    # FFmpeg uses these as (open_timeout_s, read_timeout_s) for av.open;
    # 4s open is generous enough for a slow USB warmup, 2s read is short
    # enough for the pump task to notice ``_closed`` and exit promptly.
    _OPEN_TIMEOUT_S = 4.0
    _READ_TIMEOUT_S = 2.0

    def __init__(
        self,
        *,
        device: str,
        width: int,
        height: int,
        framerate: int,
        pixel_format: str,
        reconnect_backoff_s: float,
    ) -> None:
        self._device = device
        self._width = width
        self._height = height
        self._framerate = framerate
        self._pixel_format = pixel_format
        self._initial_backoff = reconnect_backoff_s
        self._closed = False

    @property
    def kind(self) -> str:
        return "v4l2"

    @property
    def width(self) -> int:
        return self._width

    @property
    def height(self) -> int:
        return self._height

    @property
    def framerate(self) -> int:
        return self._framerate

    async def aclose(self) -> None:
        self._closed = True

    def _open_container(self) -> av.container.InputContainer:
        # FFmpeg's v4l2 demuxer accepts pixel_format / video_size / framerate.
        # ``input_format`` (FFmpeg CLI alias) hangs PyAV on some Jetson UVC
        # combos (mjpeg/h264 negotiation deadlock); ``pixel_format`` works.
        options = {
            "framerate": str(self._framerate),
            "video_size": f"{self._width}x{self._height}",
            "pixel_format": self._pixel_format,
        }
        logger.info(
            "Opening V4L2 device %s (%dx%d@%d, %s)",
            self._device,
            self._width,
            self._height,
            self._framerate,
            self._pixel_format,
        )
        return av.open(
            self._device,
            format="v4l2",
            options=options,
            timeout=(self._OPEN_TIMEOUT_S, self._READ_TIMEOUT_S),
        )

    def _decode_blocking(
        self,
        container: av.container.InputContainer,
        seq_start: int,
    ) -> tuple[CameraFrame | None, int, bool]:
        """Pull one decoded frame.

        Returns ``(frame, next_seq, fatal)``:

        - ``frame`` is ``None`` when this slice produced no decoded picture
          (timeout or EOF); caller decides whether to retry or reopen.
        - ``fatal`` is ``True`` when the container is dead and must be
          reopened (EOF, transport error). On a plain timeout we return
          ``fatal=False`` so the pump can spin again and pick up ``_closed``.
        """
        try:
            for packet in container.demux(video=0):
                for frame in packet.decode():
                    cf = CameraFrame(
                        av_frame=frame,
                        monotonic_ts=time.monotonic(),
                        sequence=seq_start,
                    )
                    return cf, seq_start + 1, False
        except av.error.TimeoutError:
            return None, seq_start, False
        except (av.error.EOFError, av.error.OSError) as exc:
            logger.warning("V4L2 demux/decode failed: %s", exc)
            return None, seq_start, True
        return None, seq_start, True

    async def frames(self) -> AsyncIterator[CameraFrame]:
        loop = asyncio.get_running_loop()
        backoff = self._initial_backoff
        sequence = 0
        while not self._closed:
            try:
                container = await loop.run_in_executor(None, self._open_container)
            except (av.error.OSError, av.error.FileNotFoundError) as exc:
                logger.warning(
                    "Cannot open %s: %s; retry in %.1fs", self._device, exc, backoff
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 8.0)
                continue
            backoff = self._initial_backoff
            try:
                while not self._closed:
                    cf, sequence, fatal = await loop.run_in_executor(
                        None, self._decode_blocking, container, sequence
                    )
                    if cf is not None:
                        yield cf
                        continue
                    if fatal:
                        logger.info("V4L2 stream ended; reopening")
                        break
                    # Soft slice (timeout): loop and recheck _closed.
            finally:
                await loop.run_in_executor(None, container.close)
            if not self._closed:
                await asyncio.sleep(backoff)
