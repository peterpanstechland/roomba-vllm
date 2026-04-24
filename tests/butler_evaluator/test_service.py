"""End-to-end tests for :class:`ButlerEvaluatorService`.

The service owns the "grab → VLM → callback" pipeline. These tests exercise
it with doubles for the three moving parts (frame source, VLM adapter,
callback client) defined in ``conftest.py``.

Assertions focus on **contract** — what the service promises device_runtime
— rather than on internal call sequencing:

- Happy path: callback POSTed with matching ``evaluation_id``, verdict,
  keyframe fields (width/height/non-empty base64), VLM meta.
- Camera unavailable: synthetic error callback with ``CAMERA_UNAVAILABLE``.
- VLM raised: synthetic error callback with ``VLM_FAILED`` carrying the
  exception class name.
- Overload: submit raises :class:`EvaluatorOverloaded` past the cap.
- Duplicate submit: returns the original accept without launching a
  second task.
- aclose: cancels in-flight jobs, closes the callback client.
"""

from __future__ import annotations

import asyncio

import pytest
from PIL import Image

from butler_evaluator.schemas import EvaluationResultPayload, IpcEvaluationStartRequest
from butler_evaluator.service import ButlerEvaluatorService, EvaluatorOverloaded
from butler_evaluator.vlm_adapter import VlmVerdict

from tests.butler_evaluator.conftest import (
    FakeCallbackClient,
    FakeFrameSource,
    RecordedCallback,
    ScriptedVlmAdapter,
    make_frame,
)


def _start_request(**overrides: object) -> IpcEvaluationStartRequest:
    body = {
        "evaluation_id": "eval_abc",
        "location_hint": "kitchen",
        "task_description": "check the dishes",
        "success_criteria": "counter is clear",
        "timeout_s": 30,
        "deadline_at": "2026-04-24T12:00:30Z",
        "result_callback_url": "http://127.0.0.1:18080/v1/evaluations/eval_abc/result",
    }
    body.update(overrides)
    return IpcEvaluationStartRequest.model_validate(body)


def _build_service(
    frame_source: FakeFrameSource,
    callback: FakeCallbackClient,
    adapter: ScriptedVlmAdapter,
    *,
    max_concurrent: int = 4,
    grab_timeout_s: float = 0.5,
) -> ButlerEvaluatorService:
    return ButlerEvaluatorService(
        callback_client=callback,  # type: ignore[arg-type]
        vlm_adapter=adapter,
        frame_source_provider=lambda: frame_source,  # type: ignore[arg-type]
        keyframe_grab_timeout_s=grab_timeout_s,
        max_concurrent=max_concurrent,
    )


async def _wait_for_callback(callback: FakeCallbackClient, *, timeout_s: float = 2.0) -> RecordedCallback:
    """Poll recorded callbacks until one arrives or the deadline hits.

    We poll with short sleeps rather than attaching to the background task
    because the service exposes only a private record — relying on internal
    task identity would couple tests to refactor-fragile internals.
    """
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout_s
    while loop.time() < deadline:
        for rec in callback.recorded:
            if rec.kind == "result":
                return rec
        await asyncio.sleep(0.01)
    raise AssertionError("no callback recorded within timeout")


class TestHappyPath:
    async def test_settled_verdict_round_trips(self) -> None:
        frame_source = FakeFrameSource(next_frame=make_frame(640, 480))
        callback = FakeCallbackClient()
        adapter = ScriptedVlmAdapter(
            verdict=VlmVerdict(
                verdict="complete",
                reasoning="everything looks fine",
                latency_ms=42,
                model="scripted-xl",
            )
        )
        service = _build_service(frame_source, callback, adapter)

        request = _start_request()
        accepted = await service.submit(request)
        assert accepted.evaluation_id == "eval_abc"
        assert accepted.accepted is True

        rec = await _wait_for_callback(callback)
        assert rec.url == request.result_callback_url
        assert isinstance(rec.payload, EvaluationResultPayload)
        assert rec.payload.evaluation_id == "eval_abc"
        assert rec.payload.verdict == "complete"
        assert rec.payload.reasoning == "everything looks fine"
        assert rec.payload.vlm_meta is not None
        assert rec.payload.vlm_meta.model == "scripted-xl"
        assert rec.payload.vlm_meta.latency_ms == 42
        assert rec.payload.key_frame is not None
        assert rec.payload.key_frame.width <= 640
        assert rec.payload.key_frame.height <= 480
        assert len(rec.payload.key_frame.base64) > 0
        # The adapter saw the actual image.
        assert adapter.last_image_size is not None
        await service.aclose()

    async def test_started_at_precedes_settled_at(self) -> None:
        frame_source = FakeFrameSource(next_frame=make_frame())
        callback = FakeCallbackClient()
        adapter = ScriptedVlmAdapter()
        service = _build_service(frame_source, callback, adapter)

        accepted = await service.submit(_start_request())
        rec = await _wait_for_callback(callback)
        assert isinstance(rec.payload, EvaluationResultPayload)
        # ISO strings are lexically ordered for UTC with same offset format.
        assert accepted.started_at == rec.payload.started_at
        assert rec.payload.started_at <= rec.payload.settled_at
        await service.aclose()


class TestCameraFailure:
    async def test_no_frame_source_yields_camera_unavailable(self) -> None:
        callback = FakeCallbackClient()
        adapter = ScriptedVlmAdapter()
        service = ButlerEvaluatorService(
            callback_client=callback,  # type: ignore[arg-type]
            vlm_adapter=adapter,
            frame_source_provider=lambda: None,
            keyframe_grab_timeout_s=0.1,
            max_concurrent=4,
        )
        await service.submit(_start_request())
        rec = await _wait_for_callback(callback)
        assert isinstance(rec.payload, EvaluationResultPayload)
        assert rec.payload.verdict is None
        assert rec.payload.error is not None
        assert rec.payload.error.code == "CAMERA_UNAVAILABLE"
        # Adapter must not have been called.
        assert adapter.last_image_size is None
        await service.aclose()

    async def test_frame_source_timeout_yields_camera_unavailable(self) -> None:
        frame_source = FakeFrameSource(block_forever=True)
        callback = FakeCallbackClient()
        adapter = ScriptedVlmAdapter()
        service = _build_service(
            frame_source, callback, adapter, grab_timeout_s=0.05
        )
        await service.submit(_start_request())
        rec = await _wait_for_callback(callback)
        assert isinstance(rec.payload, EvaluationResultPayload)
        assert rec.payload.error is not None
        assert rec.payload.error.code == "CAMERA_UNAVAILABLE"
        await service.aclose()


class TestVlmFailure:
    async def test_vlm_exception_becomes_vlm_failed(self) -> None:
        frame_source = FakeFrameSource(next_frame=make_frame())
        callback = FakeCallbackClient()
        adapter = ScriptedVlmAdapter(raise_on_evaluate=RuntimeError("ollama down"))
        service = _build_service(frame_source, callback, adapter)

        await service.submit(_start_request())
        rec = await _wait_for_callback(callback)
        assert isinstance(rec.payload, EvaluationResultPayload)
        assert rec.payload.verdict is None
        assert rec.payload.error is not None
        assert rec.payload.error.code == "VLM_FAILED"
        assert "RuntimeError" in rec.payload.error.message
        assert "ollama down" in rec.payload.error.message
        await service.aclose()


class TestConcurrencyLimits:
    async def test_idempotent_duplicate_submit_reuses_job(self) -> None:
        frame_source = FakeFrameSource(next_frame=make_frame())
        callback = FakeCallbackClient()
        # Adapter sleeps a bit so the first job stays in-flight long enough
        # to observe the dedupe path.
        adapter = ScriptedVlmAdapter()

        async def slow_evaluate(*_, **__):
            await asyncio.sleep(0.05)
            return adapter.verdict

        adapter.evaluate = slow_evaluate  # type: ignore[method-assign]
        service = _build_service(frame_source, callback, adapter)

        a1 = await service.submit(_start_request())
        a2 = await service.submit(_start_request())
        assert a1.started_at == a2.started_at
        assert a1.evaluation_id == a2.evaluation_id
        # Only one job record is held (keyed by evaluation_id).
        rec = await _wait_for_callback(callback)
        assert isinstance(rec.payload, EvaluationResultPayload)
        # Only one callback fired — not two.
        await asyncio.sleep(0.05)
        assert sum(1 for r in callback.recorded if r.kind == "result") == 1
        await service.aclose()

    async def test_overload_raises_past_cap(self) -> None:
        frame_source = FakeFrameSource(next_frame=make_frame())
        callback = FakeCallbackClient()
        adapter = ScriptedVlmAdapter()

        async def never_finish(*_, **__):
            await asyncio.sleep(5)
            return adapter.verdict

        adapter.evaluate = never_finish  # type: ignore[method-assign]
        service = _build_service(frame_source, callback, adapter, max_concurrent=2)

        await service.submit(_start_request(evaluation_id="a"))
        await service.submit(_start_request(evaluation_id="b"))
        with pytest.raises(EvaluatorOverloaded):
            await service.submit(_start_request(evaluation_id="c"))
        # Shutdown cancels the in-flight jobs, no orphan tasks left behind.
        await service.aclose()


class TestShutdown:
    async def test_aclose_closes_callback_client(self) -> None:
        frame_source = FakeFrameSource(next_frame=make_frame())
        callback = FakeCallbackClient()
        adapter = ScriptedVlmAdapter()
        service = _build_service(frame_source, callback, adapter)
        await service.aclose()
        assert callback.closed is True

    async def test_submit_after_close_raises(self) -> None:
        frame_source = FakeFrameSource(next_frame=make_frame())
        callback = FakeCallbackClient()
        adapter = ScriptedVlmAdapter()
        service = _build_service(frame_source, callback, adapter)
        await service.aclose()
        with pytest.raises(RuntimeError):
            await service.submit(_start_request())


class TestKeyframeTransport:
    async def test_keyframe_fields_match_encoder_output(self) -> None:
        # Construct a 1920x1080 frame — encoder must downscale to 640 long edge.
        frame = make_frame(1920, 1080)
        frame.image.paste(Image.new("RGB", (1920, 1080), (200, 50, 50)))
        frame_source = FakeFrameSource(next_frame=frame)
        callback = FakeCallbackClient()
        service = _build_service(frame_source, callback, ScriptedVlmAdapter())

        await service.submit(_start_request())
        rec = await _wait_for_callback(callback)
        assert isinstance(rec.payload, EvaluationResultPayload)
        kf = rec.payload.key_frame
        assert kf is not None
        assert kf.media_type == "image/jpeg"
        assert kf.width == 640
        assert kf.height == 360
        await service.aclose()
