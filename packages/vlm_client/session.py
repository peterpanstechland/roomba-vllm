"""Drop-frame VLM scheduler for live video pipelines.

Pattern follows ``live-vlm-webui`` ``vlm_service.py``: at most one inference
in flight, any frame submitted while busy is dropped (not queued — a queue
would just grow forever and serve stale results). Latest result is observable
via ``latest`` and pushed via ``on_result``.

The session does **not** know where frames come from (V4L2 / WebRTC / fixture)
or where results go (WebSocket / MQTT / log). Wire those at the call site.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from PIL import Image

from vlm_client.service import (
    TokenCallback,
    VLMService,
    VLMStreamResult,
)

logger = logging.getLogger(__name__)

ResultCallback = Callable[[VLMStreamResult], Awaitable[None] | None]


@dataclass(slots=True)
class SessionStats:
    submitted: int = 0
    processed: int = 0
    dropped: int = 0
    failed: int = 0
    last_first_token_latency_s: float | None = None
    last_total_latency_s: float | None = None
    last_finished_at: float | None = None

    @property
    def drop_rate(self) -> float:
        return self.dropped / self.submitted if self.submitted else 0.0


class VLMSession:
    """At-most-one-in-flight VLM scheduler with streaming.

    Usage:

        sess = VLMSession(service, on_token=push_to_ws, on_result=log_result)
        # in your frame loop:
        accepted = sess.submit_frame(img)   # True = started, False = dropped
        ...
        await sess.aclose()                 # wait for in-flight to finish
    """

    def __init__(
        self,
        service: VLMService,
        *,
        on_token: TokenCallback | None = None,
        on_result: ResultCallback | None = None,
        prompt: str | None = None,
        system: str | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        include_reasoning: bool = True,
    ) -> None:
        self._service = service
        self._on_token = on_token
        self._on_result = on_result
        self._infer_kwargs: dict[str, Any] = {
            "prompt": prompt,
            "system": system,
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "include_reasoning": include_reasoning,
        }
        self._in_flight: bool = False
        self._latest: VLMStreamResult | None = None
        self._task: asyncio.Task[None] | None = None
        self.stats = SessionStats()

    def submit_frame(self, image: Image.Image, **overrides: Any) -> bool:
        """Try to start an inference for ``image``.

        Returns True if a new inference was launched, False if dropped because
        a previous one is still running. Non-blocking.
        """
        self.stats.submitted += 1
        if self._in_flight:
            self.stats.dropped += 1
            return False
        self._in_flight = True
        self._task = asyncio.create_task(self._run(image, overrides))
        return True

    async def _run(self, image: Image.Image, overrides: dict[str, Any]) -> None:
        kwargs = {**self._infer_kwargs, **overrides}
        kwargs = {k: v for k, v in kwargs.items() if v is not None}
        try:
            result = await self._service.analyze_image_streaming(
                image,
                on_token=self._on_token,
                **kwargs,
            )
            self._latest = result
            self.stats.processed += 1
            self.stats.last_first_token_latency_s = result.first_token_latency_s
            self.stats.last_total_latency_s = result.total_latency_s
            self.stats.last_finished_at = time.monotonic()
            if self._on_result is not None:
                cb = self._on_result(result)
                if asyncio.iscoroutine(cb):
                    await cb
        except Exception:
            self.stats.failed += 1
            logger.exception("VLM inference failed")
        finally:
            self._in_flight = False

    @property
    def latest(self) -> VLMStreamResult | None:
        return self._latest

    @property
    def in_flight(self) -> bool:
        return self._in_flight

    async def aclose(self) -> None:
        """Wait for any in-flight inference to finish (best-effort)."""
        if self._task is not None and not self._task.done():
            try:
                await self._task
            except Exception:
                pass
