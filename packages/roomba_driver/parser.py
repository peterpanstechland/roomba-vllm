"""Parse Roomba OI sensor packet id 0 (wesbos / Create-style 25–26 byte layout)."""

from __future__ import annotations

from shared.schemas.telemetry import (
    BatteryState,
    BumpState,
    ButtonsState,
    CliffState,
    DirtState,
    OvercurrentState,
    SensorPacket0,
    WheeldropState,
)


def parse_sensor_packet_0(buf: bytes) -> SensorPacket0:
    """Parse raw sensor response for packet id 0.

    Layout matches the JavaScript reference used in wesbos/roomba (25 bytes);
    some firmware returns 26 bytes including full capacity word — both work.
    """
    if len(buf) < 25:
        raise ValueError(f"sensor packet 0 needs at least 25 bytes, got {len(buf)}")

    p = 0
    bump_byte = buf[p]
    p += 1
    bump = BumpState(
        left=bool(bump_byte & 2),
        right=bool(bump_byte & 1),
    )
    wheeldrop = WheeldropState(
        left=bool(bump_byte & 8),
        right=bool(bump_byte & 4),
        caster=bool(bump_byte & 16),
    )

    wall = buf[p] == 1
    p += 1

    cliff = CliffState(
        s0=buf[p] == 1,
        s1=buf[p + 1] == 1,
        s2=buf[p + 2] == 1,
        s3=buf[p + 3] == 1,
    )
    p += 4

    virtual_wall = buf[p] == 1
    p += 1

    oc = buf[p]
    p += 1
    overcurrent = OvercurrentState(
        side_brush=bool(oc & 1),
        vacuum=bool(oc & 2),
        main_brush=bool(oc & 4),
        drive_right=bool(oc & 8),
        drive_left=bool(oc & 16),
    )

    dirt = DirtState(left=buf[p], right=buf[p + 1])
    p += 2
    remote = buf[p]
    p += 1
    btn = buf[p]
    p += 1
    buttons = ButtonsState(
        max_=bool(btn & 1),
        clean=bool(btn & 2),
        spot=bool(btn & 4),
        power=bool(btn & 8),
    )

    distance = int.from_bytes(buf[p : p + 2], "big", signed=True)
    p += 2
    angle = int.from_bytes(buf[p : p + 2], "big", signed=True)
    p += 2

    charging_state = buf[p]
    p += 1
    voltage = int.from_bytes(buf[p : p + 2], "big", signed=False)
    p += 2
    current = int.from_bytes(buf[p : p + 2], "big", signed=True)
    p += 2
    temp = int.from_bytes(buf[p : p + 1], "big", signed=True)
    p += 1
    level = int.from_bytes(buf[p : p + 2], "big", signed=False)
    p += 2
    capacity = 0
    if len(buf) >= p + 2:
        capacity = int.from_bytes(buf[p : p + 2], "big", signed=False)

    battery = BatteryState(
        charging_state=charging_state,
        voltage_mv=voltage,
        current_ma=current,
        temp_c=temp,
        level_mah=level,
        capacity_mah=capacity,
    )

    return SensorPacket0(
        bump=bump,
        wheeldrop=wheeldrop,
        wall=wall,
        cliff=cliff,
        virtual_wall=virtual_wall,
        overcurrent=overcurrent,
        dirt=dirt,
        remote=remote,
        buttons=buttons,
        distance_mm=distance,
        angle_deg=angle,
        battery=battery,
    )
