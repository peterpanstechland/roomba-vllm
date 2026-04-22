from __future__ import annotations

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class RoombaSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    serial_port: str | None = Field(default=None, validation_alias="ROOMBA_SERIAL_PORT")
    baudrate: int = Field(default=115200, validation_alias="ROOMBA_BAUDRATE", ge=9600, le=921600)
    sensor_hz: float = Field(default=10.0, validation_alias="ROOMBA_SENSOR_HZ", gt=0, le=50)
    use_drive_pwm_opcode: bool = Field(
        default=False,
        validation_alias="ROOMBA_USE_DRIVE_PWM_OPCODE",
        description="If true, send opcode 146 instead of 145 for drive_direct (wesbos/ESP32 style).",
    )

    @field_validator("use_drive_pwm_opcode", mode="before")
    @classmethod
    def coerce_bool(cls, v: object) -> object:
        if isinstance(v, bool) or v is None:
            return v
        s = str(v).lower().strip()
        if s in ("1", "true", "yes", "y", "on"):
            return True
        if s in ("0", "false", "no", "n", "off", ""):
            return False
        raise ValueError(f"invalid boolean env value: {v!r}")

    @field_validator("serial_port", mode="before")
    @classmethod
    def empty_port_to_none(cls, v: object) -> object:
        if v is None:
            return None
        if isinstance(v, str) and not v.strip():
            return None
        return v
