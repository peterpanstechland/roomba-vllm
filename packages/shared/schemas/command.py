"""Inbound control messages on /ws/control (and internal driver API)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AliasChoices, BaseModel, Field


class DriveDirectCommand(BaseModel):
    type: Literal["drive_direct"] = "drive_direct"
    left: Annotated[int, Field(ge=-500, le=500)]
    right: Annotated[int, Field(ge=-500, le=500)]


class DriveCommand(BaseModel):
    """OI Drive (137): velocity mm/s and radius mm (special values per OI spec)."""

    type: Literal["drive"] = "drive"
    velocity: Annotated[int, Field(ge=-500, le=500)]
    radius: int


class ModeCommand(BaseModel):
    type: Literal["mode"] = "mode"
    mode: Literal["start", "safe", "full", "stop", "reboot", "passive"]


class MotorsCommand(BaseModel):
    type: Literal["motors"] = "motors"
    side_brush: bool = False
    vacuum: bool = False
    main_brush: bool = False
    side_brush_ccw: bool = False
    main_brush_ccw: bool = False


class SongCommand(BaseModel):
    type: Literal["song"] = "song"
    song_id: int = Field(
        default=0,
        ge=0,
        le=15,
        validation_alias=AliasChoices("id", "song_id"),
    )


class LedsCommand(BaseModel):
    type: Literal["leds"] = "leds"
    play: bool = False
    advance: bool = False
    main_brush: bool = False
    spot: bool = False
    dirt_detect: bool = False
    max_led: bool = Field(default=False, validation_alias=AliasChoices("max_led", "max"))
    color: int = Field(default=0, ge=0, le=255)
    intensity: int = Field(default=0, ge=0, le=255)


class RequestSensorsCommand(BaseModel):
    type: Literal["request_sensors"] = "request_sensors"
    packet_id: int = Field(default=0, ge=0, le=100)


class RawOICommand(BaseModel):
    type: Literal["raw_oi"] = "raw_oi"
    payload: list[int] = Field(validation_alias=AliasChoices("bytes", "payload"))


ControlMessage = (
    DriveDirectCommand
    | DriveCommand
    | ModeCommand
    | MotorsCommand
    | SongCommand
    | LedsCommand
    | RequestSensorsCommand
    | RawOICommand
)


def parse_control_message(data: dict) -> ControlMessage:
    """Validate and return a discriminated control message."""
    t = data.get("type")
    if t == "drive_direct":
        return DriveDirectCommand.model_validate(data)
    if t == "drive":
        return DriveCommand.model_validate(data)
    if t == "mode":
        return ModeCommand.model_validate(data)
    if t == "motors":
        return MotorsCommand.model_validate(data)
    if t == "song":
        return SongCommand.model_validate(data)
    if t == "leds":
        return LedsCommand.model_validate(data)
    if t == "request_sensors":
        return RequestSensorsCommand.model_validate(data)
    if t == "raw_oi":
        return RawOICommand.model_validate(data)
    raise ValueError(f"unknown control message type: {t!r}")
