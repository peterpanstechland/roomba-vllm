from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class VLMSettings(BaseSettings):
    """All knobs read from .env (VLM_*).

    The defaults target a local Ollama (``http://127.0.0.1:11434/v1``). Switching
    backend (vLLM / NIM / NVIDIA API Catalog) is purely a matter of pointing
    ``VLM_API_BASE`` and ``VLM_API_KEY`` at another OpenAI-compatible endpoint.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    api_base: str = Field(
        default="http://127.0.0.1:11434/v1",
        validation_alias="VLM_API_BASE",
    )
    api_key: str = Field(default="EMPTY", validation_alias="VLM_API_KEY")
    model: str = Field(default="gemma4:e4b", validation_alias="VLM_MODEL")
    prompt: str = Field(
        default=(
            "You are a household patrol assistant. Briefly describe the scene and "
            "list any concerns (untidy items, hazards, missing things)."
        ),
        validation_alias="VLM_PROMPT",
    )
    max_tokens: int = Field(default=512, validation_alias="VLM_MAX_TOKENS", gt=0, le=8192)
    temperature: float = Field(
        default=0.2,
        validation_alias="VLM_TEMPERATURE",
        ge=0.0,
        le=2.0,
    )
    timeout_s: float = Field(default=120.0, validation_alias="VLM_TIMEOUT_S", gt=0)
