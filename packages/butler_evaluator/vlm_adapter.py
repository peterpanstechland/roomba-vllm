"""VLM adapter layer — isolates the evaluator from any specific model backend.

The service never talks directly to :class:`vlm_client.VLMService`; instead it
holds a :class:`VlmAdapter`. Two implementations ship here:

- :class:`StubVlmAdapter` — deterministic verdict, no network, used by Phase 1
  smoke tests and as the default ``BUTLER_EVAL_VLM_ADAPTER=stub``.
- (Phase 2, separate PR) ``OpenAiCompatVlmAdapter`` — wraps
  :meth:`vlm_client.VLMService.analyze_image` with an evaluation-specific
  prompt and JSON-schema-checked parse of the reply.

Keeping the adapter shape explicit means we can:

1. Unit-test the service without bringing up Ollama.
2. Swap backends later (Bedrock / MiniCPM / a purpose-built fine-tune)
   without touching the service.
3. Record a deterministic "what the VLM said" trace for regression tests
   (a test-double adapter returning canned verdicts).
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from PIL import Image

from butler_evaluator.schemas import Verdict


@dataclass(slots=True, frozen=True)
class VlmVerdict:
    """The evaluator's normalised view of a VLM call outcome.

    ``latency_ms`` is *inclusive* of prompt templating and response parsing
    so service-level metrics don't have to reassemble it.

    ``model`` is the concrete backend identifier that produced the verdict
    (``gemma4:e4b``, ``stub``, ``claude-3.5-sonnet``, ...). Logged to
    ``vlm_meta.model`` in the IPC result callback so Frostoria's audit trail
    knows which version of "the robot's brain" scored each chore.
    """

    verdict: Verdict
    reasoning: str
    latency_ms: int
    model: str


@runtime_checkable
class VlmAdapter(Protocol):
    """Narrow surface every evaluator-backend must satisfy.

    ``evaluate`` is the only call site. Timeouts and retries are the
    adapter's own problem — the service wraps the whole evaluation in a
    task that the caller (``device_runtime``) watchdogs, so the adapter
    does not need to enforce a global deadline.
    """

    async def evaluate(
        self,
        *,
        image: Image.Image,
        task_description: str,
        success_criteria: str,
        location_hint: str,
    ) -> VlmVerdict: ...


class StubVlmAdapter:
    """Deterministic, no-network adapter for Phase 1 + unit tests.

    Returns the verdict + confidence configured on construction. Does NOT
    look at the image — the point is to be reproducible, not to cheat at
    vision. Use :class:`_RecordingStubVlmAdapter` in the same module if you
    need to assert that the service handed a real image to a real adapter.
    """

    model_name: str = "stub"

    def __init__(
        self,
        *,
        verdict: Verdict = "incomplete",
        reasoning: str = (
            "stub evaluator verdict: VLM backend is not wired yet. "
            "Treat as a liveness signal for the IPC round-trip, not a real score."
        ),
        latency_ms: int = 0,
    ) -> None:
        self._verdict = verdict
        self._reasoning = reasoning
        self._latency_ms = latency_ms

    async def evaluate(
        self,
        *,
        image: Image.Image,
        task_description: str,
        success_criteria: str,
        location_hint: str,
    ) -> VlmVerdict:
        # Simulate a tiny amount of work so service-layer latency accounting
        # has non-zero numbers to work with in tests + logs.
        if self._latency_ms > 0:
            await asyncio.sleep(self._latency_ms / 1000.0)
        _ = image.size  # touch the image so typos upstream surface as AttributeError
        _ = (task_description, success_criteria, location_hint)
        return VlmVerdict(
            verdict=self._verdict,
            reasoning=self._reasoning,
            latency_ms=self._latency_ms,
            model=self.model_name,
        )


class _RecordingStubVlmAdapter(StubVlmAdapter):
    """Test-only subclass that remembers the last call's inputs.

    Lives in the production module (rather than a test fixture) because the
    service imports ``VlmAdapter`` and the recording variant satisfies the
    same protocol. Keeping them together lets tests double-check wiring
    without a monkeypatch.
    """

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self.last_image_size: tuple[int, int] | None = None
        self.last_task_description: str | None = None
        self.last_success_criteria: str | None = None
        self.last_location_hint: str | None = None
        self.call_count: int = 0
        self.wall_clock_call_at: float | None = None

    async def evaluate(
        self,
        *,
        image: Image.Image,
        task_description: str,
        success_criteria: str,
        location_hint: str,
    ) -> VlmVerdict:
        self.last_image_size = image.size
        self.last_task_description = task_description
        self.last_success_criteria = success_criteria
        self.last_location_hint = location_hint
        self.call_count += 1
        self.wall_clock_call_at = time.time()
        return await super().evaluate(
            image=image,
            task_description=task_description,
            success_criteria=success_criteria,
            location_hint=location_hint,
        )
