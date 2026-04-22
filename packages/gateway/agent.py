"""Agent (patrol decision loop) hosting + WebSocket fan-out + manual trigger.

Wires:

- ``AgentService`` (single-step pipeline) → owned singleton
- ``FrameBusProvider`` → reads the live frame bus the vision worker publishes to
- ``RingBufferEventSink`` → backs ``GET /api/agent/recent``
- WebSocket broadcaster → backs ``WS /ws/agent/events``
- ``POST /api/agent/step`` → manual trigger
- ``GET /api/agent/status`` → health / config snapshot
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from agent import (
    AgentService,
    AgentSettings,
    FrameBusProvider,
    RingBufferEventSink,
)
from agent.events import AgentStepResult
from agent.sinks import EventSink, FanoutEventSink
from gateway.settings import GatewaySettings
from gateway.vision import host as vision_host
from shared.schemas.agent import AgentEvent
from vlm_client import VLMService, VLMSettings

logger = logging.getLogger(__name__)

router = APIRouter()


class AgentBroadcaster(EventSink):
    """Multi-subscriber fan-out for ``AgentEvent``s, with bounded per-client queues."""

    def __init__(self, *, queue_max: int) -> None:
        self._queue_max = queue_max
        self._subs: set[asyncio.Queue[AgentEvent]] = set()
        self._lock = asyncio.Lock()

    async def subscribe(self) -> asyncio.Queue[AgentEvent]:
        q: asyncio.Queue[AgentEvent] = asyncio.Queue(maxsize=self._queue_max)
        async with self._lock:
            self._subs.add(q)
        return q

    async def unsubscribe(self, q: asyncio.Queue[AgentEvent]) -> None:
        async with self._lock:
            self._subs.discard(q)

    @property
    def subscriber_count(self) -> int:
        return len(self._subs)

    async def emit(self, event: AgentEvent) -> None:
        for q in list(self._subs):
            if q.full():
                logger.warning("agent subscriber queue full; dropping event type=%s", event.type)
                continue
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass


class AgentHost:
    """Owns the ``AgentService`` singleton and the WS broadcaster + ring buffer."""

    def __init__(self, *, gateway_settings: GatewaySettings) -> None:
        self._settings = AgentSettings()
        self._gateway_settings = gateway_settings
        self.broadcaster = AgentBroadcaster(queue_max=gateway_settings.agent_subscriber_buffer)
        self.ring = RingBufferEventSink(capacity=self._settings.ring_buffer_size)
        self._vlm: VLMService | None = None
        self._service: AgentService | None = None

    @property
    def settings(self) -> AgentSettings:
        return self._settings

    @property
    def service(self) -> AgentService | None:
        return self._service

    async def start(self) -> None:
        if not self._settings.enabled:
            logger.info("agent disabled (AGENT_ENABLED=false)")
            return
        bus = vision_host().frame_bus
        self._vlm = VLMService(VLMSettings())
        self._service = AgentService(
            settings=self._settings,
            provider=FrameBusProvider(bus),
            sink=FanoutEventSink([self.ring, self.broadcaster]),
            vlm_service=self._vlm,
        )
        await self._service.start_periodic()
        logger.info(
            "agent host started (interval=%.2fs model=%s)",
            self._settings.interval_s,
            self._settings.model or "(VLM_MODEL default)",
        )

    async def stop(self) -> None:
        if self._service is not None:
            await self._service.stop()
            self._service = None
        if self._vlm is not None:
            await self._vlm.aclose()
            self._vlm = None


_host: AgentHost | None = None


def init_host(gateway_settings: GatewaySettings) -> AgentHost:
    global _host
    if _host is None:
        _host = AgentHost(gateway_settings=gateway_settings)
    return _host


def host() -> AgentHost:
    if _host is None:
        raise RuntimeError("AgentHost not initialized; call init_host() in lifespan")
    return _host


def _result_to_dict(result: AgentStepResult) -> dict[str, Any]:
    return {
        "step_id": result.step_id,
        "ok": result.ok,
        "duration_s": result.duration_s,
        "attempts": result.attempts,
        "model": result.model,
        "finish_reason": result.finish_reason,
        "error": result.error,
        "tool_calls": [
            {
                "name": tc.name,
                "ok": tc.ok,
                "arguments": tc.arguments,
                "validation_error": tc.validation_error,
                "parse_error": tc.parse_error,
            }
            for tc in result.tool_calls
        ],
    }


@router.websocket("/ws/agent/events")
async def ws_agent_events(ws: WebSocket) -> None:
    await ws.accept()
    h = host()
    q = await h.broadcaster.subscribe()
    try:
        for past in h.ring.snapshot():
            await ws.send_json(past.model_dump(mode="json"))
        while True:
            event = await q.get()
            await ws.send_json(event.model_dump(mode="json"))
    except WebSocketDisconnect:
        return
    finally:
        await h.broadcaster.unsubscribe(q)


@router.post("/api/agent/step")
async def trigger_step() -> dict[str, Any]:
    h = host()
    if h.service is None:
        raise HTTPException(status_code=503, detail="agent disabled")
    result = await h.service.step_once(trigger="manual")
    return _result_to_dict(result)


@router.get("/api/agent/recent")
async def recent_events(limit: int = 50) -> dict[str, Any]:
    h = host()
    events = h.ring.snapshot()[-limit:]
    return {"events": [e.model_dump(mode="json") for e in events]}


@router.get("/api/agent/status")
async def agent_status() -> dict[str, Any]:
    h = host()
    return {
        "enabled": h.service is not None,
        "interval_s": h.settings.interval_s,
        "model": h.settings.model,
        "ring_buffer_size": h.settings.ring_buffer_size,
        "max_retries": h.settings.max_retries,
        "subscribers": h.broadcaster.subscriber_count,
        "buffered_events": len(h.ring.snapshot()),
    }
