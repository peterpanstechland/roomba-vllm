"""Tests for the stub VLM adapter.

The stub is the default Phase 1 backend and must match whatever
:class:`ButlerEvaluatorSettings` claims it will return — otherwise smoke
tests on the Jetson lie about the actual verdict shape.
"""

from __future__ import annotations

import time

import pytest
from PIL import Image

from butler_evaluator.vlm_adapter import (
    StubVlmAdapter,
    _RecordingStubVlmAdapter,
)


class TestStubVlmAdapter:
    async def test_returns_configured_verdict(self) -> None:
        adapter = StubVlmAdapter(verdict="complete")
        result = await adapter.evaluate(
            image=Image.new("RGB", (32, 32)),
            task_description="check dishes",
            success_criteria="counter clear",
            location_hint="kitchen",
        )
        assert result.verdict == "complete"
        assert result.model == "stub"
        assert result.reasoning  # non-empty default

    async def test_latency_ms_surfaced(self) -> None:
        adapter = StubVlmAdapter(verdict="incomplete", latency_ms=10)
        t0 = time.monotonic()
        result = await adapter.evaluate(
            image=Image.new("RGB", (32, 32)),
            task_description="t",
            success_criteria="s",
            location_hint="h",
        )
        assert result.latency_ms == 10
        # It actually slept — at least 5ms of wall-clock time elapsed.
        assert (time.monotonic() - t0) >= 0.005

    @pytest.mark.parametrize("verdict", ["complete", "incomplete", "inconclusive"])
    async def test_all_verdict_surfaces_round_trip(self, verdict: str) -> None:
        adapter = StubVlmAdapter(verdict=verdict)  # type: ignore[arg-type]
        result = await adapter.evaluate(
            image=Image.new("RGB", (32, 32)),
            task_description="t",
            success_criteria="s",
            location_hint="h",
        )
        assert result.verdict == verdict


class TestRecordingStubVlmAdapter:
    async def test_records_last_call(self) -> None:
        adapter = _RecordingStubVlmAdapter(verdict="inconclusive")
        image = Image.new("RGB", (128, 96))
        await adapter.evaluate(
            image=image,
            task_description="desc",
            success_criteria="crit",
            location_hint="hint",
        )
        assert adapter.call_count == 1
        assert adapter.last_image_size == (128, 96)
        assert adapter.last_task_description == "desc"
        assert adapter.last_success_criteria == "crit"
        assert adapter.last_location_hint == "hint"
