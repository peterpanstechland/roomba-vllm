"""Doubles + builders for evaluator-service tests.

Design goals:

- Zero reliance on PyAV / a real camera. The service only consumes
  :meth:`CameraFrameSource.peek_latest`, so a duck-typed fake suffices.
- Zero reliance on loopback HTTP. The callback client is exercised
  separately in ``test_device_runtime_client.py``; here we wire a fake
  client that just records payloads.

Keeping the fakes in ``conftest.py`` (rather than in each test file) lets
future evaluator tests (e.g. for the real VLM adapter) reuse them without
duplicating the scaffolding.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Literal

from PIL import Image

from butler_evaluator.schemas import (
    EvaluationProgressPayload,
    EvaluationResultPayload,
)
from butler_evaluator.vlm_adapter import VlmVerdict
from vision.frame_source import Frame


@dataclass
class FakeFrameSource:
    """Minimal duck-typed stand-in for :class:`CameraFrameSource`.

    ``peek_latest`` returns a preset :class:`Frame` (or ``None`` to simulate
    a dropped camera). Tests set these one at a time — the service never
    calls ``peek_latest`` more than once per evaluation, so we don't need a
    queue.
    """

    next_frame: Frame | None = None
    block_forever: bool = False
    """If True, ``peek_latest`` awaits a never-set event until its
    ``timeout_s`` fires and returns None. Used to exercise the timeout
    path without relying on wall-clock delay fidelity."""

    async def peek_latest(self, *, timeout_s: float = 5.0) -> Frame | None:
        if self.block_forever:
            try:
                await asyncio.wait_for(asyncio.Event().wait(), timeout=timeout_s)
            except TimeoutError:
                return None
            return None
        return self.next_frame


@dataclass
class RecordedCallback:
    url: str
    payload: EvaluationResultPayload | EvaluationProgressPayload
    kind: Literal["result", "progress"]


@dataclass
class FakeCallbackClient:
    """Stand-in for :class:`DeviceRuntimeCallbackClient`.

    Records every call made through ``post_result`` / ``post_progress`` so
    tests can assert on the wire payload. Raising from the post method
    simulates the ``DeviceRuntimeCallbackError`` path — tests that want the
    "device_runtime is down" case flip ``raise_result_error`` to an
    exception instance.
    """

    recorded: list[RecordedCallback] = field(default_factory=list)
    raise_result_error: Exception | None = None
    closed: bool = False

    async def post_result(self, *, url: str, payload: EvaluationResultPayload) -> None:
        if self.raise_result_error is not None:
            raise self.raise_result_error
        self.recorded.append(RecordedCallback(url=url, payload=payload, kind="result"))

    async def post_progress(self, *, url: str, payload: EvaluationProgressPayload) -> None:
        self.recorded.append(RecordedCallback(url=url, payload=payload, kind="progress"))

    async def aclose(self) -> None:
        self.closed = True


@dataclass
class ScriptedVlmAdapter:
    """VLM adapter that returns (or raises) a pre-configured verdict.

    Unlike :class:`_RecordingStubVlmAdapter` (used to test the stub itself),
    this double lets service tests script arbitrary outcomes without
    subclassing. Tests that want "VLM crashed" set ``raise_on_evaluate``.
    """

    verdict: VlmVerdict = field(
        default_factory=lambda: VlmVerdict(
            verdict="complete",
            reasoning="scripted",
            latency_ms=7,
            model="scripted",
        )
    )
    raise_on_evaluate: Exception | None = None
    last_image_size: tuple[int, int] | None = None

    async def evaluate(
        self,
        *,
        image: Image.Image,
        task_description: str,
        success_criteria: str,
        location_hint: str,
    ) -> VlmVerdict:
        self.last_image_size = image.size
        if self.raise_on_evaluate is not None:
            raise self.raise_on_evaluate
        return self.verdict


def make_frame(width: int = 320, height: int = 240) -> Frame:
    """Build a deterministic :class:`Frame` for test input."""
    return Frame(
        id=0,
        image=Image.new("RGB", (width, height), (10, 20, 30)),
        label="fake",
        monotonic_ts=0.0,
    )
