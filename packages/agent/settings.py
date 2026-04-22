from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AgentSettings(BaseSettings):
    """Agent (patrol decision loop) config; all env-driven."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    enabled: bool = Field(
        default=True,
        validation_alias="AGENT_ENABLED",
        description="If false, gateway skips spawning the agent host.",
    )
    interval_s: float = Field(
        default=0.0,
        validation_alias="AGENT_INTERVAL_S",
        description=(
            "Auto-step every N seconds. 0 disables periodic mode (manual triggers only). "
            "Tune low (e.g. 5s) for demos, 0 to keep CPU/GPU free for vision_worker."
        ),
    )
    max_retries: int = Field(
        default=1,
        validation_alias="AGENT_MAX_RETRIES",
        description="Re-ask the model when no tool call validates (helps Gemma e4b corner cases).",
    )
    model: str | None = Field(
        default=None,
        validation_alias="AGENT_MODEL",
        description="Override VLM_MODEL for the agent; None falls back to VLM_MODEL.",
    )
    max_tokens: int = Field(
        default=512,
        validation_alias="AGENT_MAX_TOKENS",
        description="Cap response length; tool-calling needs more headroom than streaming.",
    )
    temperature: float = Field(
        default=0.2,
        validation_alias="AGENT_TEMPERATURE",
        description="Lower = more deterministic tool calls.",
    )
    system_prompt: str | None = Field(
        default=None,
        validation_alias="AGENT_SYSTEM_PROMPT",
        description="Override the default patrol system prompt; None falls back to PATROL_SYSTEM_PROMPT.",
    )
    user_prompt: str = Field(
        default="Look at the image and decide what to report by calling the appropriate tool(s).",
        validation_alias="AGENT_USER_PROMPT",
        description="User-side instruction sent alongside each frame.",
    )
    ring_buffer_size: int = Field(
        default=64,
        validation_alias="AGENT_RING_BUFFER_SIZE",
        description="How many recent AgentEvents to keep in memory for /api/agent/recent.",
    )
    require_fresh_frame_s: float = Field(
        default=10.0,
        validation_alias="AGENT_REQUIRE_FRESH_FRAME_S",
        description=(
            "Reject a step if the latest frame is older than this many seconds. "
            "Keeps the agent honest when the camera dies."
        ),
    )
