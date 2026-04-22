"""``AgentService`` — single-step + periodic patrol decision loop.

Pipeline:

    FrameProvider.latest()
        -> VLMService.analyze_image_with_tools(PATROL_TOOL_MODELS, ...)
        -> validate each ToolCall against its pydantic model
        -> emit AgentEvent(s) through EventSink

The service owns NO HTTP server, NO frame source, NO MQTT — those are wired
by ``packages/gateway/agent.py`` (production) or ``__main__.py`` (CLI). This
keeps the loop pure and trivially testable.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import time
from typing import Any

from pydantic import BaseModel, ValidationError

from agent.events import AgentStepResult, ValidatedToolCall
from agent.providers import FrameProvider
from agent.settings import AgentSettings
from agent.sinks import EventSink
from shared.schemas.agent import (
    AgentStepDone,
    AgentStepFailed,
    AgentStepStarted,
    AgentToolCall,
)
from vlm_client import VLMService, VLMToolResult
from vlm_client.tools import (
    PATROL_SYSTEM_PROMPT,
    PATROL_TOOL_MODELS,
    build_openai_tools,
    model_for_tool,
)

logger = logging.getLogger(__name__)


class AgentService:
    """Stateful runner: holds the VLM service + event sink + step counter."""

    def __init__(
        self,
        *,
        settings: AgentSettings,
        provider: FrameProvider,
        sink: EventSink,
        vlm_service: VLMService,
        tool_models: tuple[type[BaseModel], ...] = PATROL_TOOL_MODELS,
    ) -> None:
        self._settings = settings
        self._provider = provider
        self._sink = sink
        self._vlm = vlm_service
        self._tool_models = tool_models
        self._tools_payload = build_openai_tools(tool_models)
        self._step_counter = itertools.count(1)
        self._step_lock = asyncio.Lock()
        self._periodic_task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    @property
    def settings(self) -> AgentSettings:
        return self._settings

    async def start_periodic(self) -> None:
        if self._settings.interval_s <= 0:
            return
        if self._periodic_task is not None:
            raise RuntimeError("periodic loop already running")
        self._stop.clear()
        self._periodic_task = asyncio.create_task(self._run_periodic(), name="agent-periodic")

    async def stop(self) -> None:
        self._stop.set()
        if self._periodic_task is not None:
            self._periodic_task.cancel()
            try:
                await self._periodic_task
            except (asyncio.CancelledError, Exception):
                pass
            self._periodic_task = None

    async def _run_periodic(self) -> None:
        interval = self._settings.interval_s
        logger.info("agent periodic loop starting (interval=%.2fs)", interval)
        try:
            while not self._stop.is_set():
                try:
                    await self.step_once(trigger="periodic")
                except Exception:
                    logger.exception("periodic step crashed; continuing")
                try:
                    await asyncio.sleep(interval)
                except asyncio.CancelledError:
                    break
        except asyncio.CancelledError:
            pass

    async def step_once(self, *, trigger: str = "manual") -> AgentStepResult:
        """Execute one decision step end-to-end. Serialised by an internal lock
        so manual + periodic triggers can't race."""
        async with self._step_lock:
            return await self._step_once_locked(trigger)

    async def _step_once_locked(self, trigger: str) -> AgentStepResult:
        step_id = next(self._step_counter)
        t0 = time.perf_counter()
        frame = self._provider.latest()
        if frame is None:
            return await self._fail(step_id, t0, "no frame available yet")
        if frame.age_s > self._settings.require_fresh_frame_s:
            return await self._fail(
                step_id, t0,
                f"latest frame is {frame.age_s:.1f}s old (limit {self._settings.require_fresh_frame_s:.1f}s)",
            )

        used_model = self._settings.model or self._vlm.settings.model
        system = self._settings.system_prompt or PATROL_SYSTEM_PROMPT

        attempts = 0
        result: VLMToolResult | None = None
        validated: list[ValidatedToolCall] = []
        for attempt in range(1, self._settings.max_retries + 2):
            attempts = attempt
            await self._sink.emit(
                AgentStepStarted(
                    step_id=step_id,
                    ts=time.time(),
                    frame_id=frame.frame_id,
                    frame_label=frame.label,
                    trigger=trigger,  # type: ignore[arg-type]
                    attempt=attempt,
                )
            )
            extra_system = "" if attempt == 1 else (
                "\nIMPORTANT: your previous reply omitted required fields or didn't call any tool. "
                "Call exactly one tool from the provided list and fill EVERY required field."
            )
            try:
                result = await self._vlm.analyze_image_with_tools(
                    frame.image,
                    tools=self._tools_payload,
                    prompt=self._settings.user_prompt,
                    system=system + extra_system,
                    model=self._settings.model,
                    max_tokens=self._settings.max_tokens,
                    temperature=self._settings.temperature,
                )
            except Exception as exc:
                logger.exception("VLM tool call raised on step %d", step_id)
                return await self._fail(step_id, t0, f"{type(exc).__name__}: {exc}")

            validated = [self._validate_call(tc.name, tc.arguments, tc.parse_error) for tc in result.tool_calls]
            for vc in validated:
                await self._sink.emit(
                    AgentToolCall(
                        step_id=step_id,
                        ts=time.time(),
                        name=vc.name,
                        arguments=vc.arguments,
                        valid=vc.ok,
                        validation_error=vc.validation_error,
                        parse_error=vc.parse_error,
                    )
                )

            if any(vc.ok for vc in validated):
                break

        assert result is not None
        duration = time.perf_counter() - t0
        ok = any(vc.ok for vc in validated)
        await self._sink.emit(
            AgentStepDone(
                step_id=step_id,
                ts=time.time(),
                duration_s=duration,
                model=result.model or used_model,
                attempts=attempts,
                tool_call_count=len(validated),
                valid_tool_call_count=sum(1 for vc in validated if vc.ok),
                finish_reason=result.finish_reason,
                ok=ok,
            )
        )

        return AgentStepResult(
            step_id=step_id,
            ok=ok,
            duration_s=duration,
            attempts=attempts,
            model=result.model or used_model,
            finish_reason=result.finish_reason,
            tool_calls=validated,
        )

    async def _fail(self, step_id: int, t0: float, error: str) -> AgentStepResult:
        duration = time.perf_counter() - t0
        await self._sink.emit(
            AgentStepFailed(step_id=step_id, ts=time.time(), duration_s=duration, error=error)
        )
        logger.warning("agent step %d failed: %s", step_id, error)
        return AgentStepResult(
            step_id=step_id, ok=False, duration_s=duration, attempts=0,
            model=self._settings.model or self._vlm.settings.model,
            finish_reason=None, tool_calls=[], error=error,
        )

    def _validate_call(self, name: str, arguments: dict[str, Any], parse_error: str | None) -> ValidatedToolCall:
        if parse_error:
            return ValidatedToolCall(
                name=name, arguments=arguments, model=None,
                validation_error=None, parse_error=parse_error,
            )
        model_cls = model_for_tool(name, self._tool_models)
        if model_cls is None:
            return ValidatedToolCall(
                name=name, arguments=arguments, model=None,
                validation_error=f"unknown tool '{name}'",
            )
        try:
            instance = model_cls.model_validate(arguments)
        except ValidationError as exc:
            errs = exc.errors(include_url=False, include_input=False)
            summary = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}" for e in errs)
            return ValidatedToolCall(
                name=name, arguments=arguments, model=None,
                validation_error=summary,
            )
        return ValidatedToolCall(
            name=name, arguments=arguments, model=instance, validation_error=None,
        )
