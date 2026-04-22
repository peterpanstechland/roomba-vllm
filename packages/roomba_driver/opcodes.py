"""Roomba / Create Open Interface opcode constants."""

from __future__ import annotations

# Modes
OI_START = 128
OI_BAUD = 129
OI_SAFE = 131
OI_FULL = 132
OI_POWER = 133  # passive / power down motors

# Drive
OI_DRIVE = 137
OI_MOTORS = 138
OI_LEDS = 139
OI_SONG = 140
OI_PLAY = 141
OI_SENSORS = 142
OI_DRIVE_DIRECT = 145
OI_DRIVE_PWM = 146  # some community stacks use 146 like wesbos/ESP32

# Stream / control
OI_STREAM = 148
OI_QUERY_LIST = 149
OI_STREAM_PAUSE = 150
OI_STREAM_RESUME = 151
OI_STREAM_CANCEL = 153

# Misc
OI_SOFT_RESET = 173  # STOP in wesbos UI (stops OI / closes stream on some models)
OI_REBOOT = 7
