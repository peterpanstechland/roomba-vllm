"""WebSocket schemas for the vision worker (frame source + VLM session).

These are the wire types for ``/ws/vision/stream`` and ``/ws/vision/stats``.
Keep them in shared so the gateway emits them and the web client (and any
other consumer, e.g. agent) can rely on the same shape.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class VisionToken(BaseModel):
    """Single delta from the VLM stream — push as fast as ollama emits."""

    type: Literal["token"] = "token"
    inference_id: int = Field(description="Monotonic id, same for all deltas of one inference.")
    text: str
    is_reasoning: bool = Field(
        default=False,
        description="True if this delta came from delta.reasoning (Gemma 4 thinking).",
    )


class VisionInferenceStarted(BaseModel):
    """Marks the boundary between two inferences so the UI can clear the buffer."""

    type: Literal["started"] = "started"
    inference_id: int
    frame_id: int
    frame_label: str | None = Field(default=None, description="Source-provided label, e.g. fixture filename.")


class VisionObservation(BaseModel):
    """Final result of one inference."""

    type: Literal["observation"] = "observation"
    inference_id: int
    frame_id: int
    model: str
    text: str
    reasoning_text: str
    first_token_latency_s: float | None
    total_latency_s: float
    chunk_count: int
    finish_reason: str | None = None


class VisionStats(BaseModel):
    """Periodic snapshot of session counters."""

    type: Literal["stats"] = "stats"
    submitted: int
    processed: int
    dropped: int
    failed: int
    drop_rate: float
    in_flight: bool
    last_first_token_latency_s: float | None = None
    last_total_latency_s: float | None = None
    fps_target: float
    source_kind: str = Field(description="e.g. 'fixture', 'v4l2'")


VisionMessage = VisionToken | VisionInferenceStarted | VisionObservation | VisionStats
