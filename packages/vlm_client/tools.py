"""Tool definitions for VLM function calling.

Pydantic models are the single source of truth: their JSON schema is auto-
generated and wrapped into the OpenAI ``tools=[{"type":"function",...}]`` shape
that Ollama / vLLM / NIM all accept. Adding a new tool = add one BaseModel.

This module only declares schema and the *intent* of each tool. Wiring them to
the actual robot (drive, capture, MQTT publish) lives in the future
``packages/agent/`` package.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ReportObservation(BaseModel):
    """Log a routine observation about the current scene during patrol.

    Use this when the scene is normal and you want to record what you saw.
    """

    room: str = Field(
        description="Room or area name as you understand it (e.g. 'living_room', 'kitchen', 'unknown').",
    )
    summary: str = Field(
        description="One-sentence summary of the scene.",
        min_length=4,
        max_length=240,
    )
    items: list[str] = Field(
        default_factory=list,
        description="List of notable objects you can identify (max ~10).",
    )


class ReportHazard(BaseModel):
    """Report a household hazard that should be addressed.

    Call this whenever you detect anything unsafe: spills, sharp objects, fire,
    blocked exits, items left where someone could trip. Multiple hazards in one
    scene → call this tool once per hazard.
    """

    kind: Literal[
        "spill",
        "sharp_object",
        "fire",
        "trip_hazard",
        "blocked_path",
        "broken_item",
        "other",
    ] = Field(description="Category of the hazard.")
    severity: Literal["low", "medium", "high"] = Field(
        description="How urgent: low = mention it; medium = fix soon; high = block area / call human.",
    )
    location: str = Field(
        description="Best guess at where in the scene (e.g. 'floor near sofa', 'kitchen counter').",
    )
    recommendation: str = Field(
        description="Short suggested action.",
        min_length=4,
        max_length=200,
    )


class RequestHelp(BaseModel):
    """Escalate to a human when the situation is beyond what the robot can act on."""

    reason: str = Field(
        description="Why human help is required.",
        min_length=4,
        max_length=240,
    )
    urgency: Literal["low", "medium", "high"] = Field(
        description="How fast a human should respond.",
    )


PATROL_TOOL_MODELS: tuple[type[BaseModel], ...] = (
    ReportObservation,
    ReportHazard,
    RequestHelp,
)


def _pydantic_to_function_schema(model: type[BaseModel], name: str | None = None) -> dict[str, Any]:
    """Convert one pydantic model into an OpenAI ``function`` tool entry.

    JSON-schema massaging: pydantic emits ``$defs`` / ``$ref`` for nested or
    enum types in some cases, and OpenAI/Ollama accept that, so we keep the
    schema as-is except for stripping the auto-injected ``title`` keys (which
    just confuse some servers).
    """
    schema = model.model_json_schema()
    schema.pop("title", None)
    for prop in (schema.get("properties") or {}).values():
        prop.pop("title", None)
    return {
        "type": "function",
        "function": {
            "name": name or model.__name__,
            "description": (model.__doc__ or "").strip(),
            "parameters": schema,
        },
    }


def build_openai_tools(models: tuple[type[BaseModel], ...] = PATROL_TOOL_MODELS) -> list[dict[str, Any]]:
    """Return the OpenAI-compatible ``tools=[...]`` list for the given models."""
    return [_pydantic_to_function_schema(m) for m in models]


def model_for_tool(name: str, models: tuple[type[BaseModel], ...] = PATROL_TOOL_MODELS) -> type[BaseModel] | None:
    """Look up the pydantic model whose name matches a tool call."""
    for m in models:
        if m.__name__ == name:
            return m
    return None


PATROL_SYSTEM_PROMPT = (
    "You are a household patrol robot. After looking at the image, decide what to "
    "report by CALLING TOOLS. "
    "Use ReportObservation for routine logging. "
    "Use ReportHazard ONCE PER HAZARD if you see anything unsafe (spill, sharp object, "
    "fire, trip hazard, blocked path, broken item). "
    "Use RequestHelp only if the situation needs a human. "
    "Always call at least one tool. Do not write a free-text reply."
)
