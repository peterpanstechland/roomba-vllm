"""Vision worker hosting + WebSocket fan-out.

Single ``VisionWorker`` instance per gateway process, with a tiny pub/sub
broadcaster so any number of browser tabs can subscribe to the same stream.

Per-client backpressure rule (see ``GatewaySettings.vision_subscriber_buffer``):

- ``token`` events are bursty — if a slow client's queue overflows we drop
  oldest tokens (visual jitter, not data loss).
- ``observation`` / ``started`` / ``stats`` messages are kept regardless —
  they are the canonical state and we'd rather serialize than lose them.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from gateway.settings import GatewaySettings
from perception import PerceptionHost
from shared.schemas import (
    VisionInferenceStarted,
    VisionMessage,
    VisionObservation,
    VisionStats,
    VisionToken,
)
from vision import (
    FixtureFrameSource,
    FrameBus,
    FrameSource,
    VisionSettings,
    VisionWorker,
    VisionWorkerCallbacks,
)
from vlm_client import SessionStats, VLMSettings, VLMStreamResult

logger = logging.getLogger(__name__)

router = APIRouter()


class VisionBroadcaster:
    """Multi-subscriber fan-out with per-subscriber bounded queues."""

    def __init__(self, *, queue_max: int) -> None:
        self._queue_max = queue_max
        self._subscribers: set[asyncio.Queue[VisionMessage]] = set()
        self._lock = asyncio.Lock()

    async def subscribe(self) -> asyncio.Queue[VisionMessage]:
        q: asyncio.Queue[VisionMessage] = asyncio.Queue(maxsize=self._queue_max)
        async with self._lock:
            self._subscribers.add(q)
        return q

    async def unsubscribe(self, q: asyncio.Queue[VisionMessage]) -> None:
        async with self._lock:
            self._subscribers.discard(q)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def publish(self, msg: VisionMessage, *, droppable: bool) -> None:
        """Push ``msg`` to every subscriber. If ``droppable`` is True and a
        queue is full, drop the oldest item to make room (token backpressure).
        Otherwise drop the new message for that client (preserves earlier
        critical messages like observations / stats)."""
        for q in list(self._subscribers):
            if q.full():
                if not droppable:
                    logger.warning("vision subscriber queue full; dropping critical msg type=%s", msg.type)
                    continue
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass


class VisionHost:
    """Owns the singleton ``VisionWorker`` + ``VisionBroadcaster``.

    Optionally consumes a ``PerceptionHost`` to share frames with the WebRTC
    publisher (any source kind that needs a real camera resolves through it).
    """

    def __init__(
        self,
        *,
        gateway_settings: GatewaySettings,
        perception: PerceptionHost | None = None,
    ) -> None:
        self._settings = VisionSettings()
        self._gateway_settings = gateway_settings
        self._perception = perception
        self.broadcaster = VisionBroadcaster(queue_max=gateway_settings.vision_subscriber_buffer)
        self._worker: VisionWorker | None = None
        self._frame_bus = FrameBus()

    @property
    def settings(self) -> VisionSettings:
        return self._settings

    @property
    def worker(self) -> VisionWorker | None:
        return self._worker

    @property
    def frame_bus(self) -> FrameBus:
        return self._frame_bus

    async def start(self) -> None:
        if not self._settings.enabled:
            logger.info("vision worker disabled (VISION_ENABLED=false)")
            return
        try:
            source = self._build_source()
        except FileNotFoundError as e:
            logger.error("vision worker not started: %s", e)
            return
        callbacks = VisionWorkerCallbacks(
            on_inference_started=self._on_inference_started,
            on_token=self._on_token,
            on_observation=self._on_observation,
            on_stats=self._on_stats,
        )
        self._worker = VisionWorker(
            source=source,
            settings=self._settings,
            vlm_settings=VLMSettings(),
            callbacks=callbacks,
            frame_bus=self._frame_bus,
        )
        await self._worker.start()
        logger.info("vision worker started (source=%s fps=%.2f)", source.kind, source.fps)

    async def stop(self) -> None:
        if self._worker is None:
            return
        await self._worker.stop()
        self._worker = None

    def _build_source(self) -> FrameSource:
        kind = self._settings.source_kind.lower()
        if kind == "fixture":
            return FixtureFrameSource.from_glob(
                self._settings.fixture_glob,
                fps=self._settings.fps,
            )
        if kind in ("camera", "v4l2", "synthetic_camera"):
            if self._perception is None or not self._perception.started:
                raise RuntimeError(
                    f"VISION_SOURCE_KIND={kind!r} requires a running PerceptionHost "
                    "(set PERCEPTION_ENABLED=true)."
                )
            return self._perception.vlm_frame_source
        raise ValueError(f"unknown VISION_SOURCE_KIND={kind!r}")

    def _on_inference_started(self, inference_id: int, frame_id: int, label: str) -> None:
        self.broadcaster.publish(
            VisionInferenceStarted(
                inference_id=inference_id,
                frame_id=frame_id,
                frame_label=label,
            ),
            droppable=False,
        )

    def _on_token(self, inference_id: int, text: str, is_reasoning: bool) -> None:
        self.broadcaster.publish(
            VisionToken(
                inference_id=inference_id,
                text=text,
                is_reasoning=is_reasoning,
            ),
            droppable=True,
        )

    def _on_observation(
        self, inference_id: int, frame_id: int, result: VLMStreamResult
    ) -> None:
        self.broadcaster.publish(
            VisionObservation(
                inference_id=inference_id,
                frame_id=frame_id,
                model=result.model,
                text=result.text,
                reasoning_text=result.reasoning_text,
                first_token_latency_s=result.first_token_latency_s,
                total_latency_s=result.total_latency_s,
                chunk_count=result.chunk_count,
                finish_reason=result.finish_reason,
            ),
            droppable=False,
        )

    def _on_stats(self, stats: SessionStats, source_kind: str, fps_target: float) -> None:
        self.broadcaster.publish(
            VisionStats(
                submitted=stats.submitted,
                processed=stats.processed,
                dropped=stats.dropped,
                failed=stats.failed,
                drop_rate=stats.drop_rate,
                in_flight=self._worker.in_flight if self._worker is not None else False,
                last_first_token_latency_s=stats.last_first_token_latency_s,
                last_total_latency_s=stats.last_total_latency_s,
                fps_target=fps_target,
                source_kind=source_kind,
            ),
            droppable=False,
        )


_host: VisionHost | None = None


def init_host(
    gateway_settings: GatewaySettings,
    *,
    perception: PerceptionHost | None = None,
) -> VisionHost:
    global _host
    if _host is None:
        _host = VisionHost(gateway_settings=gateway_settings, perception=perception)
    return _host


def host() -> VisionHost:
    if _host is None:
        raise RuntimeError("VisionHost not initialized; call init_host() in lifespan")
    return _host


@router.websocket("/ws/vision/stream")
async def ws_vision_stream(ws: WebSocket) -> None:
    """All vision events: token / started / observation / stats."""
    await ws.accept()
    h = host()
    q = await h.broadcaster.subscribe()
    try:
        while True:
            msg = await q.get()
            await ws.send_json(msg.model_dump(mode="json"))
    except WebSocketDisconnect:
        return
    finally:
        await h.broadcaster.unsubscribe(q)


@router.get("/api/vision/status")
async def vision_status() -> dict:
    """Synchronous snapshot for HTTP polling / debugging."""
    h = host()
    if h.worker is None:
        return {"enabled": False}
    s = h.worker.stats
    return {
        "enabled": True,
        "source_kind": h.worker.source.kind,
        "fps_target": h.worker.source.fps,
        "subscribers": h.broadcaster.subscriber_count,
        "stats": {
            "submitted": s.submitted,
            "processed": s.processed,
            "dropped": s.dropped,
            "failed": s.failed,
            "drop_rate": s.drop_rate,
            "last_first_token_latency_s": s.last_first_token_latency_s,
            "last_total_latency_s": s.last_total_latency_s,
        },
    }
