"""Wire schemas for the butler evaluation IPC contract.

These models are the **device-facing** side of
``INTEGRATION-BUTLER-EVALUATION.md §5``. They mirror one-for-one the Pydantic
models in ``device_runtime/evaluation.py`` on the ansible-infra side — if you
change one, change both. The contract is intentionally duplicated rather than
shared as a third package because:

1. The two processes may ship on different release cadences.
2. Keeping each side self-contained makes "does roomba-vllm's understanding
   match device_runtime's latest wire format?" a single-file diff review.

Field naming: strict snake_case on the wire (FastAPI accepts+returns the same
names). No camelCase aliases — that convention lives on the outer
MQTT/HTTPS hops, not here.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Verdict = Literal["complete", "incomplete", "inconclusive"]
"""Terminal verdict surface.

Intentionally narrower than the OpenClaw-side "complete/partial/incomplete/
unknown" vocabulary. The evaluator collapses ambiguous-but-answerable frames
to ``inconclusive``; ``partial`` is a product concern that the
``cyber-butler`` agent derives from a series of ``inconclusive`` + text, not
something the robot + VLM decide on their own.
"""


ErrorSource = Literal["roomba_vllm", "device_runtime", "frostoria"]
"""Where the error originated. Evaluator only emits ``roomba_vllm``; the
other values exist so device_runtime + frostoria can echo their own errors
through the same envelope on timeout / 5xx.
"""


class IpcEvaluationStartRequest(BaseModel):
    """Body of ``POST /ipc/v1/evaluations/start`` sent by device_runtime.

    Matches ``device_runtime.evaluation.IpcEvaluationStartRequest`` exactly.
    ``extra='forbid'`` so a field typo on the device_runtime side surfaces as
    a 422 on this side rather than getting silently ignored.
    """

    model_config = ConfigDict(extra="forbid")

    evaluation_id: str = Field(min_length=1, max_length=64)
    location_hint: str = Field(max_length=256)
    task_description: str = Field(max_length=1024)
    success_criteria: str = Field(default="", max_length=1024)
    timeout_s: int = Field(ge=10, le=600)
    deadline_at: str = Field(min_length=1)
    """ISO 8601 wall-clock deadline, for logging only — the authoritative
    deadline is the one :class:`ButlerEvaluatorService` computes locally
    from ``timeout_s``. Wall-clock on this host may be skewed vs the backend,
    monotonic time is what actually keeps us honest."""

    result_callback_url: str = Field(min_length=1)


class IpcStartAccepted(BaseModel):
    """Body returned with ``202 Accepted`` from ``/ipc/v1/evaluations/start``.

    Matches INTEGRATION-BUTLER-EVALUATION.md §5.2. ``started_at`` lets
    device_runtime cross-check its own monotonic deadline against the
    evaluator's wall clock.
    """

    model_config = ConfigDict(extra="forbid")

    evaluation_id: str
    accepted: Literal[True] = True
    started_at: str


class LocationHint(BaseModel):
    """Phase 1 placeholder — we echo whatever string device_runtime sent us.

    Modelled as a dataclass-like so tests can construct + compare without
    caring about ordering. Not serialised on the wire; device_runtime already
    delivered it as ``IpcEvaluationStartRequest.location_hint`` (a plain str).
    """

    model_config = ConfigDict(extra="forbid")

    value: str = Field(max_length=256)


class TaskRef(BaseModel):
    """Human-readable task handle carried inside the evaluator for logging.

    Not wire-visible. Present so the service can tag log lines with both the
    task description and the rubric without passing raw dicts around.
    """

    model_config = ConfigDict(extra="forbid")

    description: str = Field(max_length=1024)
    success_criteria: str = Field(default="", max_length=1024)


class Keyframe(BaseModel):
    """Compressed JPEG frame carried inside the result callback.

    Matches ``device_runtime.evaluation.IpcKeyFrame``. Only JPEG is accepted
    (Phase 1); PNG / AVIF / WebP are deferred until we have a demonstrated
    need. Size cap (``base64`` max 200_000 chars ≈ 150KB raw bytes) matches
    the device_runtime-side ``Field(max_length=200_000)`` so a verdict never
    rejects because one side's enforcement is stricter.
    """

    model_config = ConfigDict(extra="forbid")

    media_type: Literal["image/jpeg"] = "image/jpeg"
    width: int = Field(ge=1, le=4096)
    height: int = Field(ge=1, le=4096)
    base64: str = Field(min_length=1, max_length=200_000)


class VlmMeta(BaseModel):
    """Per-inference VLM context carried back to Frostoria for audit.

    Matches ``device_runtime.evaluation.IpcVlmMeta``.
    """

    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1, max_length=128)
    latency_ms: int = Field(ge=0)


class ErrorBody(BaseModel):
    """Terminal error envelope. Matches ``device_runtime.evaluation.IpcErrorBody``.

    The ``source`` default is ``roomba_vllm`` because anywhere we build one of
    these locally, the error came from us. device_runtime + frostoria build
    their own ErrorBody instances on watchdog / HTTP failures — we don't
    manufacture theirs.
    """

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=64)
    message: str = Field(max_length=512)
    source: ErrorSource = "roomba_vllm"


class LatencyMs(BaseModel):
    """Internal latency breakdown for logging / stats.

    Not serialised back to device_runtime (it only wants ``vlm_meta.latency_ms``)
    — we keep it here so the service's return value has a structured shape
    for unit tests + future ``/api/butler/evaluations/status`` endpoint.
    """

    model_config = ConfigDict(extra="forbid")

    total: int = Field(ge=0)
    capture: int = Field(ge=0)
    vlm: int = Field(ge=0)


class EvaluationResultPayload(BaseModel):
    """Body of ``POST {result_callback_url}`` sent back to device_runtime.

    Matches ``device_runtime.evaluation.IpcResultCallbackBody``. The device
    HTTP handler maps outcomes to ``204 / 404 / 409 / 400`` — this model only
    cares about being a well-formed body.

    Exactly one of (``verdict`` + optional ``reasoning`` / ``key_frame`` /
    ``vlm_meta``) or ``error`` is populated per call. Both populated at once
    is legal on the wire but ambiguous for the cyber-butler — we don't
    produce such bodies; a validator on device_runtime would be good but is
    not enforced as of v2.
    """

    model_config = ConfigDict(extra="forbid")

    evaluation_id: str
    verdict: Verdict | None = None
    reasoning: str | None = Field(default=None, max_length=4096)
    key_frame: Keyframe | None = None
    vlm_meta: VlmMeta | None = None
    started_at: str
    settled_at: str
    error: ErrorBody | None = None


class EvaluationProgressPayload(BaseModel):
    """Phase 3 ``POST {progress_url}`` body.

    Phase 1 does not send progress callbacks; the shape is declared so the
    client / tests can assert on it once we start wiring navigation +
    observation hooks into the evaluator.
    """

    model_config = ConfigDict(extra="forbid")

    phase: Literal["navigating", "observing", "analyzing"]
    message: str = Field(default="", max_length=256)
    ts: str
