"""Unit tests for the IPC wire schemas.

These tests pin the device_runtime ↔ roomba-vllm contract. The two sides
duplicate Pydantic models (see ``packages/butler_evaluator/schemas.py``
module docstring) and it's very easy for one side to drift silently. We
don't have access to the device_runtime test suite from here, but we can
at least guarantee every claim made by our schemas is asserted.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from butler_evaluator.schemas import (
    ErrorBody,
    EvaluationProgressPayload,
    EvaluationResultPayload,
    IpcEvaluationStartRequest,
    IpcStartAccepted,
    Keyframe,
    VlmMeta,
)


class TestIpcEvaluationStartRequest:
    def test_accepts_minimal_valid_body(self) -> None:
        req = IpcEvaluationStartRequest.model_validate(
            {
                "evaluation_id": "eval_abc123",
                "location_hint": "kitchen",
                "task_description": "check the dishes",
                "success_criteria": "counter is clear",
                "timeout_s": 60,
                "deadline_at": "2026-04-24T12:00:00Z",
                "result_callback_url": "http://127.0.0.1:18080/v1/evaluations/eval_abc123/result",
            }
        )
        assert req.evaluation_id == "eval_abc123"
        assert req.timeout_s == 60

    def test_success_criteria_defaults_to_empty(self) -> None:
        req = IpcEvaluationStartRequest.model_validate(
            {
                "evaluation_id": "eval_xx",
                "location_hint": "k",
                "task_description": "t",
                "timeout_s": 10,
                "deadline_at": "x",
                "result_callback_url": "http://x/y",
            }
        )
        assert req.success_criteria == ""

    def test_rejects_extra_fields(self) -> None:
        # device_runtime must not silently ignore unknown fields either way:
        # extra=forbid on both sides keeps drift surfaces loud.
        with pytest.raises(ValidationError) as exc:
            IpcEvaluationStartRequest.model_validate(
                {
                    "evaluation_id": "e",
                    "location_hint": "k",
                    "task_description": "t",
                    "timeout_s": 10,
                    "deadline_at": "x",
                    "result_callback_url": "http://x",
                    "mystery_field": "should_fail",
                }
            )
        assert "mystery_field" in str(exc.value)

    @pytest.mark.parametrize(
        "bad_timeout",
        [0, 9, 601, -1],
        ids=["zero", "below-min", "above-max", "negative"],
    )
    def test_rejects_out_of_range_timeout(self, bad_timeout: int) -> None:
        with pytest.raises(ValidationError):
            IpcEvaluationStartRequest.model_validate(
                {
                    "evaluation_id": "e",
                    "location_hint": "k",
                    "task_description": "t",
                    "timeout_s": bad_timeout,
                    "deadline_at": "x",
                    "result_callback_url": "http://x",
                }
            )


class TestIpcStartAccepted:
    def test_accepts_always_true(self) -> None:
        body = IpcStartAccepted(evaluation_id="e", started_at="2026-01-01T00:00:00Z")
        assert body.accepted is True

    def test_rejects_accepted_false(self) -> None:
        with pytest.raises(ValidationError):
            IpcStartAccepted.model_validate(
                {
                    "evaluation_id": "e",
                    "accepted": False,
                    "started_at": "2026-01-01T00:00:00Z",
                }
            )


class TestKeyframe:
    def test_default_media_type_is_jpeg(self) -> None:
        kf = Keyframe(width=640, height=480, base64="AAAA")
        assert kf.media_type == "image/jpeg"

    def test_rejects_other_media_types(self) -> None:
        with pytest.raises(ValidationError):
            Keyframe.model_validate(
                {"media_type": "image/png", "width": 1, "height": 1, "base64": "x"}
            )

    def test_rejects_empty_base64(self) -> None:
        with pytest.raises(ValidationError):
            Keyframe.model_validate({"width": 1, "height": 1, "base64": ""})

    def test_enforces_max_dims(self) -> None:
        with pytest.raises(ValidationError):
            Keyframe.model_validate({"width": 10000, "height": 480, "base64": "x"})


class TestEvaluationResultPayload:
    def _base(self, **overrides: object) -> dict:
        body = {
            "evaluation_id": "eval_abc",
            "verdict": "complete",
            "reasoning": "looks clean",
            "key_frame": None,
            "vlm_meta": None,
            "started_at": "2026-04-24T12:00:00Z",
            "settled_at": "2026-04-24T12:00:03Z",
            "error": None,
        }
        body.update(overrides)
        return body

    def test_verdict_without_error_is_valid(self) -> None:
        payload = EvaluationResultPayload.model_validate(self._base())
        assert payload.verdict == "complete"

    def test_error_without_verdict_is_valid(self) -> None:
        payload = EvaluationResultPayload.model_validate(
            self._base(
                verdict=None,
                reasoning=None,
                error={"code": "CAMERA_UNAVAILABLE", "message": "no camera", "source": "roomba_vllm"},
            )
        )
        assert payload.error is not None
        assert payload.error.code == "CAMERA_UNAVAILABLE"

    @pytest.mark.parametrize("bad_verdict", ["partial", "unknown", "success"])
    def test_rejects_verdicts_outside_contract(self, bad_verdict: str) -> None:
        # The evaluator narrows the surface to complete/incomplete/inconclusive;
        # other labels must not silently pass (would mislead the cyber-butler).
        with pytest.raises(ValidationError):
            EvaluationResultPayload.model_validate(self._base(verdict=bad_verdict))

    def test_keyframe_nested_model_validation(self) -> None:
        payload = EvaluationResultPayload.model_validate(
            self._base(
                key_frame={
                    "media_type": "image/jpeg",
                    "width": 320,
                    "height": 240,
                    "base64": "ZmFrZQ==",
                },
                vlm_meta={"model": "stub", "latency_ms": 0},
            )
        )
        assert payload.key_frame is not None
        assert payload.key_frame.width == 320
        assert isinstance(payload.vlm_meta, VlmMeta)


class TestEvaluationProgressPayload:
    def test_happy_path(self) -> None:
        body = EvaluationProgressPayload(phase="observing", message="cam up", ts="2026-04-24T12:00:01Z")
        assert body.phase == "observing"

    def test_rejects_unknown_phase(self) -> None:
        with pytest.raises(ValidationError):
            EvaluationProgressPayload.model_validate(
                {"phase": "dreaming", "ts": "2026-04-24T12:00:01Z"}
            )


def test_error_body_default_source() -> None:
    body = ErrorBody(code="X", message="y")
    assert body.source == "roomba_vllm"
