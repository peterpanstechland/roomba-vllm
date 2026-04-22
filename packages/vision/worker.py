"""``VisionWorker`` — glue between a ``FrameSource`` and a ``VLMSession``.

Owns the loop that pulls frames, hands them to the session (which drops
overflow), and forwards three kinds of events through user-provided callbacks:

- ``on_inference_started(inference_id, frame_id, label)``
- ``on_token(inference_id, text, is_reasoning)`` — fires once per delta
- ``on_observation(inference_id, frame_id, VLMStreamResult)``

Plus a periodic ``on_stats(SessionStats-derived dict)`` at ``stats_hz``.

Callers (gateway WS, MQTT bridge, stdout) decide how to publish the events.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from vision.frame_bus import FrameBus
from vision.frame_source import Frame, FrameSource
from vision.settings import VisionSettings
from vlm_client import (
    SessionStats,
    TokenEvent,
    VLMService,
    VLMSession,
    VLMSettings,
    VLMStreamResult,
)

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class VisionWorkerCallbacks:
    """All callbacks are optional and may be sync or async."""

    on_inference_started: Callable[[int, int, str], Awaitable[None] | None] | None = None
    on_token: Callable[[int, str, bool], Awaitable[None] | None] | None = None
    on_observation: Callable[[int, int, VLMStreamResult], Awaitable[None] | None] | None = None
    on_stats: Callable[[SessionStats, str, float], Awaitable[None] | None] | None = None


async def _maybe_await(value: Awaitable[None] | None) -> None:
    if value is None:
        return
    if asyncio.iscoroutine(value):
        await value


class VisionWorker:
    """Drive a ``FrameSource`` into a ``VLMSession`` and forward events."""

    def __init__(
        self,
        *,
        source: FrameSource,
        settings: VisionSettings,
        vlm_settings: VLMSettings | None = None,
        service: VLMService | None = None,
        callbacks: VisionWorkerCallbacks | None = None,
        frame_bus: FrameBus | None = None,
    ) -> None:
        self._source = source
        self._settings = settings
        self._owned_service = service is None
        self._service = service or VLMService(vlm_settings or VLMSettings())
        self._callbacks = callbacks or VisionWorkerCallbacks()
        self._frame_bus = frame_bus
        self._inference_counter = itertools.count(1)
        self._current_inference_id: int | None = None
        self._frame_for_inference: dict[int, int] = {}
        self._task: asyncio.Task[None] | None = None
        self._stats_task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._session = VLMSession(
            self._service,
            on_token=self._handle_token,
            on_result=self._handle_result,
            prompt=settings.prompt,
            model=settings.model,
            max_tokens=settings.max_tokens,
            include_reasoning=settings.include_reasoning,
        )

    @property
    def stats(self) -> SessionStats:
        return self._session.stats

    @property
    def in_flight(self) -> bool:
        return self._session.in_flight

    async def start(self) -> None:
        if self._task is not None:
            raise RuntimeError("VisionWorker already started")
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="vision-worker")
        if self._settings.stats_hz > 0:
            self._stats_task = asyncio.create_task(self._emit_stats_forever(), name="vision-stats")

    async def stop(self) -> None:
        self._stop.set()
        for task in (self._task, self._stats_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        self._task = None
        self._stats_task = None
        await self._session.aclose()
        await self._source.aclose()
        if self._owned_service:
            await self._service.aclose()

    async def _run(self) -> None:
        logger.info(
            "VisionWorker starting (source=%s fps=%.2f model=%s)",
            self._source.kind,
            self._source.fps,
            self._settings.model or "(VLM_MODEL default)",
        )
        try:
            async for frame in self._source.frames():
                if self._stop.is_set():
                    break
                if self._frame_bus is not None:
                    self._frame_bus.publish(frame.image, frame_id=frame.id, label=frame.label)
                self._maybe_start_inference(frame)
        except asyncio.CancelledError:
            pass

    def _maybe_start_inference(self, frame: Frame) -> None:
        accepted = self._session.submit_frame(frame.image)
        if not accepted:
            return
        next_id = next(self._inference_counter)
        self._current_inference_id = next_id
        self._frame_for_inference[next_id] = frame.id
        cb = self._callbacks.on_inference_started
        if cb is not None:
            asyncio.create_task(_maybe_await(cb(next_id, frame.id, frame.label)))

    async def _handle_token(self, event: TokenEvent) -> None:
        cb = self._callbacks.on_token
        if cb is None or self._current_inference_id is None:
            return
        await _maybe_await(cb(self._current_inference_id, event.text, event.is_reasoning))

    async def _handle_result(self, result: VLMStreamResult) -> None:
        cb = self._callbacks.on_observation
        inf_id = self._current_inference_id or 0
        frame_id = self._frame_for_inference.pop(inf_id, 0)
        if cb is not None:
            await _maybe_await(cb(inf_id, frame_id, result))

    async def _emit_stats_forever(self) -> None:
        cb = self._callbacks.on_stats
        if cb is None:
            return
        interval = 1.0 / self._settings.stats_hz
        while not self._stop.is_set():
            try:
                await _maybe_await(
                    cb(self._session.stats, self._source.kind, self._source.fps)
                )
            except Exception:
                logger.exception("on_stats callback raised")
            try:
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                break

    @property
    def settings(self) -> VisionSettings:
        return self._settings

    @property
    def source(self) -> FrameSource:
        return self._source
