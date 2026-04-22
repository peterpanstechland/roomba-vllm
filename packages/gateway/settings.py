from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class GatewaySettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    cors_origins: str = Field(
        default="http://localhost:5173",
        validation_alias="GATEWAY_CORS_ORIGINS",
        description="Comma-separated browser origins for CORS.",
    )
    vision_subscriber_buffer: int = Field(
        default=256,
        validation_alias="GATEWAY_VISION_SUBSCRIBER_BUFFER",
        description=(
            "Per-WS-client queue depth for vision messages. If a slow client "
            "exceeds it the oldest tokens are dropped (logs are not lost — "
            "observation/stats messages always make it through)."
        ),
    )
    agent_subscriber_buffer: int = Field(
        default=64,
        validation_alias="GATEWAY_AGENT_SUBSCRIBER_BUFFER",
        description=(
            "Per-WS-client queue depth for agent events. Smaller than vision "
            "because agent events are low-volume and we never want to drop them."
        ),
    )

    @property
    def cors_origin_list(self) -> list[str]:
        return [x.strip() for x in self.cors_origins.split(",") if x.strip()]
