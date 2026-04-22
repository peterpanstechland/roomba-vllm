from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class VisionSettings(BaseSettings):
    """Vision-worker config; all env-driven, no hard-coded prompts."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    enabled: bool = Field(
        default=True,
        validation_alias="VISION_ENABLED",
        description="If false, gateway skips spawning the vision worker.",
    )
    source_kind: str = Field(
        default="fixture",
        validation_alias="VISION_SOURCE_KIND",
        description="'fixture' (cycle PNGs) or 'v4l2' (P2.1, not yet implemented).",
    )
    fixture_glob: str = Field(
        default="tests/fixtures/vlm/_generated/*.png",
        validation_alias="VISION_FIXTURE_GLOB",
        description="Glob for FixtureFrameSource (relative to CWD).",
    )
    fps: float = Field(
        default=2.0,
        validation_alias="VISION_FPS",
        description="Frame submission rate. Anything above the VLM throughput is dropped.",
    )
    prompt: str | None = Field(
        default=None,
        validation_alias="VISION_PROMPT",
        description="Override VLM_PROMPT for this worker; None falls back to VLM_PROMPT.",
    )
    model: str | None = Field(
        default=None,
        validation_alias="VISION_MODEL",
        description="Override VLM_MODEL; None falls back to VLM_MODEL.",
    )
    max_tokens: int = Field(
        default=128,
        validation_alias="VISION_MAX_TOKENS",
        description="Cap reply length; small keeps the loop snappy.",
    )
    stats_hz: float = Field(
        default=1.0,
        validation_alias="VISION_STATS_HZ",
        description="How often the worker emits a SessionStats snapshot.",
    )
    include_reasoning: bool = Field(
        default=True,
        validation_alias="VISION_INCLUDE_REASONING",
        description="Forward Gemma 4 thinking tokens to subscribers.",
    )
