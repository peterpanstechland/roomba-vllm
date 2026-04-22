"""In-process result type returned by ``AgentService.step_once``.

The wire-level events live in ``shared.schemas.agent`` (used by WS / REST /
MQTT). ``AgentStepResult`` is a richer, in-process snapshot — it carries the
already-instantiated pydantic models so callers can keep typed hold of them
without re-parsing JSON.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel


@dataclass(slots=True)
class ValidatedToolCall:
    name: str
    arguments: dict[str, Any]
    model: BaseModel | None
    validation_error: str | None
    parse_error: str | None = None

    @property
    def ok(self) -> bool:
        return self.model is not None and self.validation_error is None and self.parse_error is None


@dataclass(slots=True)
class AgentStepResult:
    step_id: int
    ok: bool
    duration_s: float
    attempts: int
    model: str
    finish_reason: str | None
    tool_calls: list[ValidatedToolCall] = field(default_factory=list)
    error: str | None = None

    @property
    def valid_tool_calls(self) -> list[ValidatedToolCall]:
        return [tc for tc in self.tool_calls if tc.ok]
