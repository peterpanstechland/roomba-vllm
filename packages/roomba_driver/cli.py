"""CLI for serial smoke tests without the web UI."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from serial.tools import list_ports

from roomba_driver import encoder
from roomba_driver.driver import AsyncRoombaDriver
from roomba_driver.parser import parse_sensor_packet_0
from roomba_driver.settings import RoombaSettings


def cmd_list_ports(_: argparse.Namespace) -> None:
    ports = list(list_ports.comports())
    if not ports:
        print("No serial ports found.")
        return
    for p in ports:
        extra = f" — {p.description}" if p.description else ""
        print(f"{p.device}{extra}")


def _settings_from_args(args: argparse.Namespace) -> RoombaSettings:
    base = RoombaSettings()
    return base.model_copy(
        update={
            "serial_port": args.port or base.serial_port,
            "baudrate": args.baud,
            "sensor_hz": args.sensor_hz,
            "use_drive_pwm_opcode": True if args.pwm_opcode else base.use_drive_pwm_opcode,
        }
    )


async def _cmd_beep(args: argparse.Namespace) -> None:
    s = _settings_from_args(args)
    d = AsyncRoombaDriver(s)
    await d.connect()
    await d.upload_beep_song(0)
    await d._write_raw(encoder.encode_play(0))
    await asyncio.sleep(0.6)
    await d.disconnect()
    print("beep: done")


async def _cmd_drive(args: argparse.Namespace) -> None:
    s = _settings_from_args(args)
    d = AsyncRoombaDriver(s)
    await d.connect()
    await d._write_raw(
        encoder.encode_drive_direct(
            args.left,
            args.right,
            use_pwm_opcode=s.use_drive_pwm_opcode,
        )
    )
    await asyncio.sleep(float(args.seconds))
    await d._write_raw(
        encoder.encode_drive_direct(0, 0, use_pwm_opcode=s.use_drive_pwm_opcode)
    )
    await d.disconnect()
    print("drive: done")


async def _cmd_stream(args: argparse.Namespace) -> None:
    s = _settings_from_args(args)
    d = AsyncRoombaDriver(s)
    await d.connect()
    try:
        while True:
            raw = await d.read_sensor_packet_0()
            pkt = parse_sensor_packet_0(raw)
            print(json.dumps(pkt.model_dump(by_alias=True), ensure_ascii=False))
            await asyncio.sleep(float(args.interval))
    except KeyboardInterrupt:
        print("\nstream: interrupted")
    finally:
        await d.disconnect()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Roomba USB-TTL CLI")
    p.add_argument(
        "--port",
        default=None,
        help="Serial port (overrides ROOMBA_SERIAL_PORT from .env)",
    )
    p.add_argument("--baud", type=int, default=None, help="Baud rate (default from .env)")
    p.add_argument(
        "--sensor-hz",
        type=float,
        default=None,
        dest="sensor_hz",
        help="Sensor poll rate used by gateway (default from .env)",
    )
    p.add_argument(
        "--pwm-opcode",
        action="store_true",
        help="Use OI opcode 146 for drive_direct (wesbos/ESP32 style)",
    )
    sub = p.add_subparsers(dest="command", required=True)

    s_list = sub.add_parser("list-ports", help="List serial ports on this machine")
    s_list.set_defaults(func=lambda a: cmd_list_ports(a))

    s_beep = sub.add_parser("beep", help="START+SAFE, upload short song 0, play it")
    s_beep.set_defaults(func=lambda a: asyncio.run(_cmd_beep(a)))

    s_drive = sub.add_parser("drive", help="Drive direct for N seconds then stop")
    s_drive.add_argument("left", type=int, help="Left wheel mm/s (-500..500)")
    s_drive.add_argument("right", type=int, help="Right wheel mm/s (-500..500)")
    s_drive.add_argument("seconds", type=float, help="Duration seconds")
    s_drive.set_defaults(func=lambda a: asyncio.run(_cmd_drive(a)))

    s_stream = sub.add_parser("stream", help="Poll sensor packet 0 and print JSON lines")
    s_stream.add_argument(
        "--interval",
        type=float,
        default=0.15,
        help="Sleep between reads (seconds)",
    )
    s_stream.set_defaults(func=lambda a: asyncio.run(_cmd_stream(a)))

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    base = RoombaSettings()
    if args.baud is None:
        args.baud = base.baudrate
    if args.sensor_hz is None:
        args.sensor_hz = base.sensor_hz
    try:
        args.func(args)
        return 0
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
