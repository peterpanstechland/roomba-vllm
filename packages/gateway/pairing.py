"""Gateway surface for QR-pairing: HTTP endpoints + WebSocket event stream.

Thin façade over :class:`pairing.PairingService` — the state machine, decoder
thread, and device_runtime client all live inside the service. This module
just wires FastAPI routes to its public API and deals with subscriber queues.

Routes:

- ``POST /api/pair/start``    — enter ``scanning``; returns current status.
- ``POST /api/pair/stop``     — return to ``idle``; idempotent.
- ``GET  /api/pair/status``   — synchronous snapshot (for polling / debug).
- ``WS   /ws/pair/events``    — initial status + every transition/log.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from pairing import (
    DeviceRuntimeClient,
    PairingFrameConsumer,
    PairingService,
    PairingSettings,
)
from perception import PerceptionHost

logger = logging.getLogger(__name__)

router = APIRouter()


class PairingHost:
    """Owns the single :class:`PairingService` instance.

    Wiring order (from ``main.py`` lifespan):

    1. Instantiate ``PairingFrameConsumer`` — wraps the QR decoder.
    2. Instantiate ``DeviceRuntimeClient`` — httpx against 127.0.0.1:18080.
    3. Instantiate ``PairingService`` — state machine over the above.
    4. Attach the consumer to :class:`PerceptionHost` so dispatch fans out.
    5. Start the consumer's decode worker.
    """

    def __init__(
        self,
        *,
        settings: PairingSettings,
        perception: PerceptionHost,
    ) -> None:
        self._settings = settings
        self._perception = perception

        self._device_runtime = DeviceRuntimeClient(
            base_url=settings.device_runtime_url,
            timeout_s=settings.device_runtime_timeout_s,
        )
        # PairingFrameConsumer needs the service's callback, but the service
        # is constructed below with a reference to the consumer. Wire the
        # callback lazily so construction order stays linear:
        self._consumer = PairingFrameConsumer(
            decode_fps=settings.decode_fps,
            on_detection=self._on_detection,
        )
        self._service = PairingService(
            settings=settings,
            frame_consumer=self._consumer,
            device_runtime=self._device_runtime,
        )

    @property
    def service(self) -> PairingService:
        return self._service

    @property
    def settings(self) -> PairingSettings:
        return self._settings

    async def start(self) -> None:
        if not self._settings.enabled:
            logger.info("pairing disabled via PAIRING_ENABLED=false")
            return
        await self._consumer.start()
        self._perception.attach_frame_consumer(self._consumer)
        logger.info(
            "pairing host started (device_runtime=%s decode_fps=%.1f)",
            self._settings.device_runtime_url,
            self._settings.decode_fps,
        )

    async def stop(self) -> None:
        self._perception.detach_frame_consumer()
        await self._service.aclose()

    async def _on_detection(self, detection) -> None:
        await self._service.on_qr_detected(detection)


_host: PairingHost | None = None


def init_host(settings: PairingSettings, *, perception: PerceptionHost) -> PairingHost:
    global _host
    if _host is None:
        _host = PairingHost(settings=settings, perception=perception)
    return _host


def host() -> PairingHost:
    if _host is None:
        raise RuntimeError("PairingHost not initialized; call init_host() in lifespan")
    return _host


# ----------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------


@router.post("/api/pair/start")
async def pair_start() -> dict:
    h = host()
    if not h.settings.enabled:
        raise HTTPException(status_code=503, detail="pairing disabled")
    snap = await h.service.start_session()
    return snap.model_dump(mode="json", by_alias=True)


@router.post("/api/pair/stop")
async def pair_stop() -> dict:
    h = host()
    snap = await h.service.stop_session(reason="operator cancel")
    return snap.model_dump(mode="json", by_alias=True)


@router.get("/api/pair/status")
async def pair_status() -> dict:
    h = host()
    return h.service.snapshot().model_dump(mode="json", by_alias=True)


# ----------------------------------------------------------------------
# WebSocket
# ----------------------------------------------------------------------


@router.websocket("/ws/pair/events")
async def ws_pair_events(ws: WebSocket) -> None:
    """All pairing-session events: an initial ``status`` snapshot, then
    every subsequent status transition and log line."""
    await ws.accept()
    h = host()
    q = await h.service.subscribe()
    try:
        while True:
            msg = await q.get()
            await ws.send_json(msg.model_dump(mode="json", by_alias=True))
    except WebSocketDisconnect:
        return
    finally:
        await h.service.unsubscribe(q)
