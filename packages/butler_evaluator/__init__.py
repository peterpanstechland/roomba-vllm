"""Butler task evaluator — one-shot keyframe + VLM verdict pipeline.

Given a task description + rubric + (mocked-Phase-1) location hint, grab a
single frame from :class:`perception.PerceptionHost`, optionally run it
through a VLM, and POST a structured verdict + keyframe back to
``device_runtime`` on ``127.0.0.1:18080``.

Architectural split vs pairing:

- Pairing is a **continuous** consumer of the camera (a decode thread runs
  for minutes while scanning). It uses the ``attach_frame_consumer`` slot on
  :class:`PerceptionHost`.
- Evaluation is **one-shot** (grab → VLM → callback). It does not attach a
  consumer; it peeks the shared ``vlm_frame_source`` buffer which is already
  latest-wins and always populated while perception is running.

This keeps the two features orthogonal — they can be active simultaneously.

See :mod:`ansible-infra/playbooks/roomba_edge/INTEGRATION-BUTLER-EVALUATION.md`
§5 (IPC contract) and §6 (keyframe format).
"""

from __future__ import annotations

from butler_evaluator.device_runtime_client import (
    DeviceRuntimeCallbackClient,
    DeviceRuntimeCallbackError,
)
from butler_evaluator.keyframe import (
    KEYFRAME_MAX_BYTES,
    EncodedKeyframe,
    KeyframeTooLarge,
    encode_jpeg_keyframe,
)
from butler_evaluator.schemas import (
    EvaluationProgressPayload,
    EvaluationResultPayload,
    IpcEvaluationStartRequest,
    IpcStartAccepted,
    Keyframe,
    LatencyMs,
    LocationHint,
    TaskRef,
    Verdict,
)
from butler_evaluator.service import (
    ButlerEvaluatorService,
    EvaluatorOverloaded,
)
from butler_evaluator.settings import ButlerEvaluatorSettings
from butler_evaluator.vlm_adapter import (
    StubVlmAdapter,
    VlmAdapter,
    VlmVerdict,
)

__all__ = [
    "KEYFRAME_MAX_BYTES",
    "ButlerEvaluatorService",
    "ButlerEvaluatorSettings",
    "DeviceRuntimeCallbackClient",
    "DeviceRuntimeCallbackError",
    "EncodedKeyframe",
    "EvaluationProgressPayload",
    "EvaluationResultPayload",
    "EvaluatorOverloaded",
    "IpcEvaluationStartRequest",
    "IpcStartAccepted",
    "Keyframe",
    "KeyframeTooLarge",
    "LatencyMs",
    "LocationHint",
    "StubVlmAdapter",
    "TaskRef",
    "Verdict",
    "VlmAdapter",
    "VlmVerdict",
    "encode_jpeg_keyframe",
]
