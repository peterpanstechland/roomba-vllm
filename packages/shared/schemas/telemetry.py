"""Telemetry messages and parsed Roomba sensor packet 0 (Create / Roomba OI style)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class BumpState(BaseModel):
    left: bool = False
    right: bool = False


class WheeldropState(BaseModel):
    left: bool = False
    right: bool = False
    caster: bool = False


class CliffState(BaseModel):
    """Cliff sensors 0..3 (front-left to front-right ordering per wesbos layout)."""

    s0: bool = False
    s1: bool = False
    s2: bool = False
    s3: bool = False


class OvercurrentState(BaseModel):
    side_brush: bool = False
    vacuum: bool = False
    main_brush: bool = False
    drive_right: bool = False
    drive_left: bool = False


class ButtonsState(BaseModel):
    max_: bool = Field(False, serialization_alias="max")
    clean: bool = False
    spot: bool = False
    power: bool = False

    model_config = {"populate_by_name": True}


class DirtState(BaseModel):
    left: int = 0
    right: int = 0


class BatteryState(BaseModel):
    charging_state: int = 0
    voltage_mv: int = 0
    current_ma: int = 0
    temp_c: int = 0
    level_mah: int = 0
    capacity_mah: int = 0


class SensorPacket0(BaseModel):
    """Parsed payload for OI Sensors packet id 0 (25 or 26 raw bytes on wire)."""

    bump: BumpState = Field(default_factory=BumpState)
    wheeldrop: WheeldropState = Field(default_factory=WheeldropState)
    wall: bool = False
    cliff: CliffState = Field(default_factory=CliffState)
    virtual_wall: bool = False
    overcurrent: OvercurrentState = Field(default_factory=OvercurrentState)
    dirt: DirtState = Field(default_factory=DirtState)
    remote: int = 0
    buttons: ButtonsState = Field(default_factory=ButtonsState)
    distance_mm: int = 0
    angle_deg: int = 0
    battery: BatteryState = Field(default_factory=BatteryState)


TelemetryType = Literal["sensor", "log", "status"]


class TelemetryMessage(BaseModel):
    """JSON line on /ws/telemetry."""

    type: TelemetryType
    ts: float | None = None
    data: dict[str, Any] | SensorPacket0 | None = None
    level: str | None = None
    msg: str | None = None
    connected: bool | None = None
    mode: str | None = None
