"""Third consumer attached to ``PerceptionHost._dispatch`` during a pairing session.

Lifecycle mirrors :class:`CameraFrameSource` (the VLM adapter):

- ``publish(cf)`` is called synchronously from the perception pump for every
  captured frame. Must return instantly; latest-wins buffering only.
- A background worker loop wakes on the latest frame, runs the decoder in a
  thread, and forwards any successful ``QrDetection`` to the service via an
  async callback.

Why we keep the consumer even when not scanning: it's cheap to leave
attached (``publish`` is just an assignment + event.set when enabled=False
short-circuits), and detaching requires coordination with the perception
host. Instead we gate work with ``enabled``: when the session isn't in
``scanning``, the worker sleeps on the event and does zero CPU.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from perception.camera import CameraFrame

from pairing.qr_decoder import QrDecoder, QrDetection

logger = logging.getLogger(__name__)

OnDetectionCallback = Callable[[QrDetection], Awaitable[None]]


class PairingFrameConsumer:
    """Latest-frame QR scanner, paced at ``decode_fps``.

    Feedback to the service is async (``on_detection`` is awaited) so the
    service's state-machine transitions (plus network calls to device_runtime)
    can run serially on the gateway's event loop without re-entering the
    perception pump.
    """

    def __init__(
        self,
        *,
        decode_fps: float,
        on_detection: OnDetectionCallback,
        decoder: QrDecoder | None = None,
    ) -> None:
        self._decode_fps = decode_fps
        self._on_detection = on_detection
        self._decoder = decoder or QrDecoder()

        self._latest: CameraFrame | None = None
        self._event = asyncio.Event()
        self._enabled = False
        self._closed = False
        self._task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

        self.frames_seen = 0
        self.decodes_attempted = 0
        self.decodes_succeeded = 0

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def start(self) -> None:
        """Spin up the decode worker. Safe to call multiple times."""
        if self._task is not None and not self._task.done():
            return
        self._closed = False
        self._loop = asyncio.get_running_loop()
        self._task = asyncio.create_task(self._worker_loop(), name="pairing-qr-decoder")

    async def aclose(self) -> None:
        """Stop the decode worker. Pending decode in-flight is allowed to finish."""
        self._closed = True
        self._enabled = False
        self._event.set()
        task = self._task
        self._task = None
        if task is not None:
            try:
                await task
            except asyncio.CancelledError:  # pragma: no cover — defensive
                pass

    def enable(self) -> None:
        """Begin decoding incoming frames. Called by the service on session start."""
        self._enabled = True
        self._event.set()

    def disable(self) -> None:
        """Stop decoding; ``publish`` becomes a no-op until ``enable`` is called."""
        self._enabled = False
        self._latest = None

    def publish(self, cf: CameraFrame) -> None:
        """Hot path — invoked from ``PerceptionHost._dispatch``. Sync, fast.

        When the consumer is disabled we drop the frame immediately instead
        of holding a reference (lets the decoder thread's last detection
        memory be released between sessions).
        """
        if self._closed or not self._enabled:
            return
        self.frames_seen += 1
        self._latest = cf
        self._event.set()

    async def _worker_loop(self) -> None:
        interval = 1.0 / self._decode_fps
        last_tick = 0.0
        try:
            while not self._closed:
                await self._event.wait()
                if self._closed:
                    return
                if not self._enabled:
                    self._event.clear()
                    continue
                # Pace: don't decode faster than ``decode_fps`` regardless
                # of how many frames the camera pushed in between.
                now = time.monotonic()
                sleep_s = interval - (now - last_tick)
                if sleep_s > 0:
                    await asyncio.sleep(sleep_s)
                if self._closed or not self._enabled:
                    continue
                cf = self._latest
                self._event.clear()
                if cf is None:
                    continue
                last_tick = time.monotonic()
                await self._decode_once(cf)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("pairing: decoder worker crashed")

    async def _decode_once(self, cf: CameraFrame) -> None:
        self.decodes_attempted += 1
        try:
            detection = await self._decoder.detect_async(cf.av_frame)
        except Exception:  # noqa: BLE001 — decoder is user-supplied; keep loop alive
            logger.exception("pairing: decode raised")
            return
        if detection is None:
            return
        self.decodes_succeeded += 1
        try:
            await self._on_detection(detection)
        except Exception:  # noqa: BLE001 — never let a callback error kill the loop
            logger.exception("pairing: on_detection callback raised")
