"""WebSocket / REST schemas for the agent (patrol decision loop).

The agent consumes a frame from the vision worker, runs one tool-calling
inference, validates the model's tool-call payload against the patrol
``BaseModel`` schemas (``ReportObservation`` / ``ReportHazard`` / ``RequestHelp``),
and emits a structured event. Same wire shape is used by:

- ``WS /ws/agent/events`` — live event stream
- ``GET /api/agent/recent`` — last N events from the in-memory ring buffer
- (future) MQTT topic ``home/butler/patrol/*``
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class AgentStepStarted(BaseModel):
    """Agent picked up a frame and started a step."""

    type: Literal["step_started"] = "step_started"
    step_id: int
    ts: float
    frame_id: int | None = None
    frame_label: str | None = None
    trigger: Literal["manual", "periodic"] = "manual"
    attempt: int = Field(default=1, description="1-indexed; >1 means this is a retry")


class AgentToolCall(BaseModel):
    """A single tool call surfaced by the model, post-validation."""

    type: Literal["tool_call"] = "tool_call"
    step_id: int
    ts: float
    name: str
    arguments: dict[str, Any]
    valid: bool = Field(description="True if arguments parsed against the pydantic schema.")
    validation_error: str | None = None
    parse_error: str | None = Field(
        default=None,
        description="Set when the JSON arguments themselves were malformed (before schema check).",
    )


class AgentStepDone(BaseModel):
    """Step finished — ``ok`` is True iff at least one tool call validated."""

    type: Literal["step_done"] = "step_done"
    step_id: int
    ts: float
    duration_s: float
    model: str
    attempts: int
    tool_call_count: int
    valid_tool_call_count: int
    finish_reason: str | None = None
    ok: bool


class AgentStepFailed(BaseModel):
    """Step failed before producing any tool call (network / model error)."""

    type: Literal["step_failed"] = "step_failed"
    step_id: int
    ts: float
    duration_s: float
    error: str


AgentEvent = AgentStepStarted | AgentToolCall | AgentStepDone | AgentStepFailed
