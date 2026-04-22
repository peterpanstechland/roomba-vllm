"""Encode high-level commands to OI byte sequences."""

from __future__ import annotations

import struct

from roomba_driver import opcodes as OI


def _clamp_i16(v: int) -> int:
    return max(-32768, min(32767, int(v)))


def encode_drive_direct(left_mm_s: int, right_mm_s: int, use_pwm_opcode: bool = False) -> bytes:
    """Drive wheels independently (mm/s, -500..500 typical).

    Per iRobot Create Open Interface: **right** wheel first, then **left**,
    each signed 16-bit big-endian. Some community stacks use opcode 146 (PWM)
    with the same payload layout as 145.
    """
    opcode = OI.OI_DRIVE_PWM if use_pwm_opcode else OI.OI_DRIVE_DIRECT
    return struct.pack(">Bhh", opcode, int(right_mm_s), int(left_mm_s))


def encode_drive(velocity_mm_s: int, radius_mm: int) -> bytes:
    """OI Drive (137): velocity and turn radius (see iRobot spec for special radii)."""
    v = _clamp_i16(velocity_mm_s)
    r = _clamp_i16(radius_mm)
    return struct.pack(">Bhh", OI.OI_DRIVE, v, r)


def encode_mode_start() -> bytes:
    return bytes([OI.OI_START])


def encode_mode_safe() -> bytes:
    return bytes([OI.OI_SAFE])


def encode_mode_full() -> bytes:
    return bytes([OI.OI_FULL])


def encode_mode_passive() -> bytes:
    return bytes([OI.OI_POWER])


def encode_stop() -> bytes:
    return bytes([OI.OI_SOFT_RESET])


def encode_reboot() -> bytes:
    return bytes([OI.OI_REBOOT])


def encode_motors(
    side_brush: bool,
    vacuum: bool,
    main_brush: bool,
    side_brush_ccw: bool,
    main_brush_ccw: bool,
) -> bytes:
    b = 0
    if side_brush:
        b |= 1
    if vacuum:
        b |= 2
    if main_brush:
        b |= 4
    if side_brush_ccw:
        b |= 8
    if main_brush_ccw:
        b |= 16
    return bytes([OI.OI_MOTORS, b])


def encode_leds(
    play: bool,
    advance: bool,
    main_brush: bool,
    spot: bool,
    dirt_detect: bool,
    max_led: bool,
    color: int,
    intensity: int,
) -> bytes:
    # Create / Roomba OI opcode 139 bitmask (iRobot spec): Play, Advance, MainBrush,
    # Spot, DirtDetect, Max, then color + intensity bytes.
    b = 0
    if play:
        b |= 1 << 0
    if advance:
        b |= 1 << 1
    if main_brush:
        b |= 1 << 2
    if spot:
        b |= 1 << 3
    if dirt_detect:
        b |= 1 << 4
    if max_led:
        b |= 1 << 5
    return bytes([OI.OI_LEDS, b, color & 0xFF, intensity & 0xFF])


def encode_song(song_id: int, notes: list[tuple[int, int]]) -> bytes:
    """Build 140 command: song_id, length, (note, duration) * n."""
    if not (0 <= song_id <= 15):
        raise ValueError("song_id must be 0..15")
    if not (0 < len(notes) <= 16):
        raise ValueError("song must have 1..16 notes")
    out = bytearray([OI.OI_SONG, song_id & 0xFF, len(notes) & 0xFF])
    for note, dur in notes:
        out.append(note & 0xFF)
        out.append(dur & 0xFF)
    return bytes(out)


def encode_play(song_id: int) -> bytes:
    return bytes([OI.OI_PLAY, song_id & 0xFF])


def encode_request_sensors(packet_id: int) -> bytes:
    return bytes([OI.OI_SENSORS, packet_id & 0xFF])


def encode_stream_cancel() -> bytes:
    return bytes([OI.OI_STREAM_CANCEL])
