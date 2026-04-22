"""Event sinks — where ``AgentEvent`` instances get written.

Today: in-memory ring buffer (for /api/agent/recent) + WS broadcast (added by
the gateway as another sink). Tomorrow: MQTT publisher, SQLite logger, etc.

Sinks must never raise; they swallow / log internally so a flaky subscriber
can't kill the agent loop. The ring buffer is the one exception — it's
in-process and trivially safe.
"""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Iterable

from shared.schemas.agent import AgentEvent

logger = logging.getLogger(__name__)


class EventSink(ABC):
    @abstractmethod
    async def emit(self, event: AgentEvent) -> None: ...


class RingBufferEventSink(EventSink):
    """Keep the last ``capacity`` events in memory. Used by ``GET /api/agent/recent``."""

    def __init__(self, capacity: int) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self._buf: deque[AgentEvent] = deque(maxlen=capacity)
        self._lock = asyncio.Lock()

    async def emit(self, event: AgentEvent) -> None:
        async with self._lock:
            self._buf.append(event)

    def snapshot(self) -> list[AgentEvent]:
        return list(self._buf)


class FanoutEventSink(EventSink):
    """Send every event to all underlying sinks; isolate failures."""

    def __init__(self, sinks: Iterable[EventSink]) -> None:
        self._sinks = list(sinks)

    def add(self, sink: EventSink) -> None:
        self._sinks.append(sink)

    def remove(self, sink: EventSink) -> None:
        try:
            self._sinks.remove(sink)
        except ValueError:
            pass

    async def emit(self, event: AgentEvent) -> None:
        for s in self._sinks:
            try:
                await s.emit(event)
            except Exception:
                logger.exception("agent sink %s raised", type(s).__name__)
