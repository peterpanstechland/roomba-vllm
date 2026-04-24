"""``PerceptionHost`` — single owner of the live camera + WebRTC fan-out.

Lifecycle
---------

``await host.start()`` opens the camera, launches the pump loop, and creates
a ``MediaRelay`` so any number of WebRTC peers can subscribe to one source.
``await host.stop()`` cancels the pump and closes the camera.

Frame routing
-------------

Each captured frame is pushed to up to **three** consumers in parallel:

1. ``CameraVideoTrack`` — feeds the WebRTC relay; runs at the camera's native
   framerate.
2. ``CameraFrameSource`` (the VLM adapter) — keeps the latest snapshot for
   ``VisionWorker`` to pull at its slower cadence.
3. An optional :class:`FrameConsumer` registered at runtime (currently used
   by :mod:`pairing` for the QR-code scanner). Attached only while a session
   is live, so the decode thread isn't running when nobody's pairing.

All consumers do "latest wins": no backlog, no growing latency.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Protocol

from aiortc import RTCPeerConnection
from aiortc.contrib.media import MediaRelay

from perception.camera import CameraFrame, CameraSource
from perception.frame_source_adapter import CameraFrameSource
from perception.settings import PerceptionSettings
from perception.synthetic_camera import SyntheticCameraSource
from perception.track import CameraVideoTrack
from perception.v4l2_camera import V4L2CameraSource

if TYPE_CHECKING:
    from aiortc.mediastreams import MediaStreamTrack

logger = logging.getLogger(__name__)


class FrameConsumer(Protocol):
    """Duck-typed contract for :meth:`PerceptionHost.attach_frame_consumer`.

    Implementations must be non-blocking (``_dispatch`` runs on the perception
    pump task) and should do latest-wins buffering if they need to do any real
    work — see ``perception.frame_source_adapter.CameraFrameSource`` or
    ``pairing.frame_consumer.PairingFrameConsumer`` for reference patterns.
    """

    def publish(self, cf: CameraFrame) -> None: ...


class PerceptionHost:
    """One camera, many consumers (WebRTC peers + VLM)."""

    def __init__(self, settings: PerceptionSettings | None = None) -> None:
        self._settings = settings or PerceptionSettings()
        self._camera: CameraSource | None = None
        self._track: CameraVideoTrack | None = None
        self._relay: MediaRelay | None = None
        self._adapter: CameraFrameSource | None = None
        self._pump_task: asyncio.Task[None] | None = None
        self._peer_connections: set[RTCPeerConnection] = set()
        self._extra_consumer: FrameConsumer | None = None

    @property
    def settings(self) -> PerceptionSettings:
        return self._settings

    @property
    def camera(self) -> CameraSource | None:
        return self._camera

    @property
    def started(self) -> bool:
        return self._pump_task is not None and not self._pump_task.done()

    @property
    def vlm_frame_source(self) -> CameraFrameSource:
        """The shared VLM adapter; raises if perception isn't running."""
        if self._adapter is None:
            raise RuntimeError("PerceptionHost not started; call start() first")
        return self._adapter

    @property
    def peer_count(self) -> int:
        return len(self._peer_connections)

    def _build_camera(self) -> CameraSource:
        kind = self._settings.kind.lower()
        if kind == "synthetic":
            return SyntheticCameraSource.from_glob(
                self._settings.synthetic_glob,
                width=self._settings.width,
                height=self._settings.height,
                framerate=self._settings.framerate,
                dwell_s=self._settings.synthetic_dwell_s,
            )
        if kind == "v4l2":
            return V4L2CameraSource(
                device=self._settings.device,
                width=self._settings.width,
                height=self._settings.height,
                framerate=self._settings.framerate,
                pixel_format=self._settings.pixel_format,
                reconnect_backoff_s=self._settings.reconnect_backoff_s,
            )
        raise ValueError(f"unknown PERCEPTION_KIND={self._settings.kind!r}")

    async def start(self) -> None:
        if not self._settings.enabled:
            logger.info("perception disabled (PERCEPTION_ENABLED=false)")
            return
        if self.started:
            return
        self._camera = self._build_camera()
        self._track = CameraVideoTrack()
        self._relay = MediaRelay()
        self._adapter = CameraFrameSource(
            kind_label=self._camera.kind,
            fps=self._settings.vlm_fps,
        )
        self._pump_task = asyncio.create_task(self._pump_loop(), name="perception-pump")
        logger.info(
            "perception started (kind=%s %dx%d@%d, vlm_fps=%.2f)",
            self._camera.kind,
            self._camera.width,
            self._camera.height,
            self._camera.framerate,
            self._settings.vlm_fps,
        )

    async def stop(self) -> None:
        if self._pump_task is not None:
            self._pump_task.cancel()
            try:
                await self._pump_task
            except asyncio.CancelledError:
                pass
            self._pump_task = None
        for pc in list(self._peer_connections):
            try:
                await pc.close()
            except Exception:  # noqa: BLE001
                pass
        self._peer_connections.clear()
        if self._track is not None:
            self._track.stop()
            self._track = None
        if self._adapter is not None:
            await self._adapter.aclose()
            self._adapter = None
        if self._camera is not None:
            await self._camera.aclose()
            self._camera = None
        self._relay = None
        logger.info("perception stopped")

    async def _pump_loop(self) -> None:
        assert self._camera is not None
        try:
            async for cf in self._camera.frames():
                self._dispatch(cf)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("perception pump loop crashed")

    def _dispatch(self, cf: CameraFrame) -> None:
        if self._track is not None:
            self._track.push(cf)
        if self._adapter is not None:
            self._adapter.publish(cf)
        extra = self._extra_consumer
        if extra is not None:
            extra.publish(cf)

    def attach_frame_consumer(self, consumer: FrameConsumer) -> None:
        """Wire an extra latest-wins consumer into the dispatch fan-out.

        Only one extra slot exists today (used by pairing). Re-attaching
        silently replaces the previous consumer — callers that share the
        slot must coordinate (e.g. ensure the pairing session is the only
        live user). Safe to call before or after :meth:`start`.
        """
        self._extra_consumer = consumer

    def detach_frame_consumer(self) -> None:
        """Remove whichever extra consumer is currently attached. Idempotent."""
        self._extra_consumer = None

    def subscribe_track(self) -> "MediaStreamTrack":
        """Return a relay-multiplexed clone of the camera track for one PC."""
        if self._track is None or self._relay is None:
            raise RuntimeError("PerceptionHost not started; cannot subscribe track")
        return self._relay.subscribe(self._track)

    def register_peer(self, pc: RTCPeerConnection) -> None:
        self._peer_connections.add(pc)

    def unregister_peer(self, pc: RTCPeerConnection) -> None:
        self._peer_connections.discard(pc)

    async def evict_all_peers(self) -> None:
        """Close every existing PC. Used by the single-viewer policy in webrtc.py.

        Concurrent encoding paths in aiortc/PyAV/pylibsrtp segfault on Python
        3.14 / aarch64; until that's fixed upstream, only one peer is allowed.
        """
        for pc in list(self._peer_connections):
            self._peer_connections.discard(pc)
            try:
                await pc.close()
            except Exception:  # noqa: BLE001
                logger.warning("perception: pc.close() failed during evict", exc_info=True)
        if self._peer_connections:
            logger.warning(
                "perception: %d peer(s) still registered after evict",
                len(self._peer_connections),
            )

    def status(self) -> dict:
        track = self._track
        return {
            "enabled": self._settings.enabled,
            "started": self.started,
            "kind": self._camera.kind if self._camera else self._settings.kind,
            "width": self._camera.width if self._camera else self._settings.width,
            "height": self._camera.height if self._camera else self._settings.height,
            "framerate": self._camera.framerate if self._camera else self._settings.framerate,
            "vlm_fps": self._settings.vlm_fps,
            "peers": len(self._peer_connections),
            "delivered": track.delivered if track else 0,
            "dropped": track.dropped if track else 0,
        }
