"""Async serial driver for Roomba OI with optional sensor polling and fan-out."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

import serial_asyncio

from roomba_driver import encoder
from roomba_driver.parser import parse_sensor_packet_0
from roomba_driver.settings import RoombaSettings
from shared.schemas.command import (
    ControlMessage,
    DriveCommand,
    DriveDirectCommand,
    LedsCommand,
    ModeCommand,
    MotorsCommand,
    RawOICommand,
    RequestSensorsCommand,
    SongCommand,
    parse_control_message,
)

logger = logging.getLogger(__name__)


class AsyncRoombaDriver:
    def __init__(self, settings: RoombaSettings) -> None:
        self.settings = settings
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._serial = asyncio.Lock()
        self._running = False
        self._sensor_task: asyncio.Task[None] | None = None
        self._telemetry_queues: set[asyncio.Queue[dict[str, Any]]] = set()
        self._queues_lock = asyncio.Lock()
        self.mode: str = "disconnected"

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def register_telemetry(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        async with self._queues_lock:
            self._telemetry_queues.add(q)
        return q

    async def unregister_telemetry(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        async with self._queues_lock:
            self._telemetry_queues.discard(q)

    async def _broadcast(self, msg: dict[str, Any]) -> None:
        async with self._queues_lock:
            qs = list(self._telemetry_queues)
        for q in qs:
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                try:
                    _ = q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                try:
                    q.put_nowait(msg)
                except asyncio.QueueFull:
                    pass

    async def log(self, level: str, msg: str) -> None:
        log_fn = getattr(logger, level, logger.info)
        log_fn(msg)
        await self._broadcast({"type": "log", "ts": time.time(), "level": level, "msg": msg})

    async def push_status(self) -> None:
        await self._broadcast(
            {
                "type": "status",
                "ts": time.time(),
                "connected": self.connected,
                "mode": self.mode,
            }
        )

    async def _drain_rx(self) -> None:
        if not self._reader:
            return
        while True:
            try:
                chunk = await asyncio.wait_for(self._reader.read(256), timeout=0.05)
            except TimeoutError:
                return
            if not chunk:
                return

    async def _write_raw(self, data: bytes) -> None:
        if not self._writer:
            raise RuntimeError("serial not connected")
        async with self._serial:
            self._writer.write(data)
            await self._writer.drain()

    async def reconnect_serial(self, serial_port: str | None) -> None:
        """Disconnect (if needed), update configured port, then connect when `serial_port` is set."""
        norm = (serial_port or "").strip() or None
        if self.connected and self.settings.serial_port == norm:
            await self.push_status()
            return
        await self.disconnect()
        self.settings = self.settings.model_copy(update={"serial_port": norm})
        if norm:
            await self.connect()

    async def connect(self) -> None:
        if not self.settings.serial_port:
            raise ValueError(
                "No serial port selected. Pick a COM port in the web UI (Serial) or set ROOMBA_SERIAL_PORT in .env."
            )
        if self.connected:
            return
        url = self.settings.serial_port
        logger.info("Opening serial %s @ %s", url, self.settings.baudrate)
        try:
            self._reader, self._writer = await serial_asyncio.open_serial_connection(
                url=url,
                baudrate=self.settings.baudrate,
            )
            async with self._serial:
                await self._drain_rx()
                self.mode = "boot"
                self._writer.write(encoder.encode_mode_start())
                await self._writer.drain()
                await asyncio.sleep(0.2)
                self._writer.write(encoder.encode_stream_cancel())
                await self._writer.drain()
                await asyncio.sleep(0.05)
                self._writer.write(encoder.encode_mode_safe())
                await self._writer.drain()
            self.mode = "safe"
            self._running = True
            self._sensor_task = asyncio.create_task(self._sensor_loop(), name="roomba-sensors")
            await self.log("info", f"Connected on {url} (safe mode).")
            await self.push_status()
        except Exception:
            if self._writer and not self._writer.is_closing():
                self._writer.close()
            self._writer = None
            self._reader = None
            self.mode = "disconnected"
            raise

    async def disconnect(self) -> None:
        self._running = False
        if self._sensor_task:
            self._sensor_task.cancel()
            try:
                await self._sensor_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("sensor task ended with an error")
            self._sensor_task = None
        if self._writer and not self._writer.is_closing():
            try:
                async with self._serial:
                    self._writer.write(encoder.encode_stop())
                    await self._writer.drain()
            except Exception:
                logger.exception("while sending stop on disconnect")
            self._writer.close()
            try:
                await self._writer.wait_closed()
            except Exception:
                logger.exception("wait_closed")
        self._writer = None
        self._reader = None
        self.mode = "disconnected"
        await self.push_status()

    async def handle_control_dict(self, data: dict) -> None:
        msg = parse_control_message(data)
        await self.handle_control(msg)

    async def handle_control(self, msg: ControlMessage) -> None:
        if not self.connected:
            raise RuntimeError("not connected")
        if isinstance(msg, DriveDirectCommand):
            await self._write_raw(
                encoder.encode_drive_direct(
                    msg.left,
                    msg.right,
                    use_pwm_opcode=self.settings.use_drive_pwm_opcode,
                )
            )
            return
        if isinstance(msg, DriveCommand):
            await self._write_raw(encoder.encode_drive(msg.velocity, msg.radius))
            return
        if isinstance(msg, ModeCommand):
            await self._apply_mode(msg.mode)
            return
        if isinstance(msg, MotorsCommand):
            await self._write_raw(
                encoder.encode_motors(
                    msg.side_brush,
                    msg.vacuum,
                    msg.main_brush,
                    msg.side_brush_ccw,
                    msg.main_brush_ccw,
                )
            )
            return
        if isinstance(msg, SongCommand):
            await self._write_raw(encoder.encode_play(msg.song_id))
            return
        if isinstance(msg, LedsCommand):
            await self._write_raw(
                encoder.encode_leds(
                    msg.play,
                    msg.advance,
                    msg.main_brush,
                    msg.spot,
                    msg.dirt_detect,
                    msg.max_led,
                    msg.color,
                    msg.intensity,
                )
            )
            return
        if isinstance(msg, RequestSensorsCommand):
            await self._write_raw(encoder.encode_request_sensors(msg.packet_id))
            return
        if isinstance(msg, RawOICommand):
            await self._write_raw(bytes(msg.payload))
            return
        raise TypeError(f"unsupported control message: {type(msg)!r}")

    async def _apply_mode(self, mode: str) -> None:
        if mode == "start":
            await self._write_raw(encoder.encode_mode_start())
            self.mode = "passive"
        elif mode == "safe":
            await self._write_raw(encoder.encode_mode_safe())
            self.mode = "safe"
        elif mode == "full":
            await self._write_raw(encoder.encode_mode_full())
            self.mode = "full"
        elif mode == "passive":
            await self._write_raw(encoder.encode_mode_passive())
            self.mode = "passive"
        elif mode == "stop":
            await self._write_raw(encoder.encode_stop())
            self.mode = "stopped"
        elif mode == "reboot":
            await self._write_raw(encoder.encode_reboot())
            self.mode = "rebooting"
        else:
            raise ValueError(mode)
        await self.push_status()

    async def upload_beep_song(self, song_id: int = 0) -> None:
        """Program a short two-note song (used by CLI `beep`)."""
        notes = [(72, 16), (84, 16)]
        await self._write_raw(encoder.encode_song(song_id, notes))

    async def read_sensor_packet_0(self) -> bytes:
        if not self._reader or not self._writer:
            raise RuntimeError("serial not connected")
        async with self._serial:
            self._writer.write(encoder.encode_request_sensors(0))
            await self._writer.drain()
            await asyncio.sleep(0.03)
            return await asyncio.wait_for(self._reader.readexactly(25), timeout=0.6)

    async def _sensor_loop(self) -> None:
        period = 1.0 / float(self.settings.sensor_hz)
        while self._running and self.connected and self._reader and self._writer:
            t0 = time.perf_counter()
            try:
                raw = await self.read_sensor_packet_0()
                pkt = parse_sensor_packet_0(raw)
                await self._broadcast(
                    {"type": "sensor", "ts": time.time(), "data": pkt.model_dump(by_alias=True)}
                )
            except asyncio.CancelledError:
                return
            except asyncio.TimeoutError:
                await self.log("warning", "sensor read timeout")
            except asyncio.IncompleteReadError as e:
                await self.log("warning", f"incomplete sensor read: {e!r}")
            except Exception:
                logger.exception("sensor loop error")
                await self.log("error", "sensor loop error (see server logs)")
            elapsed = time.perf_counter() - t0
            sleep_for = max(0.0, period - elapsed)
            await asyncio.sleep(sleep_for)

    async def iter_telemetry(self) -> AsyncIterator[dict[str, Any]]:
        q = await self.register_telemetry()
        try:
            while True:
                yield await q.get()
        finally:
            await self.unregister_telemetry(q)
