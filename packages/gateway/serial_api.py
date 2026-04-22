"""HTTP API for discovering and selecting the Roomba serial port at runtime."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from dotenv import set_key
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from serial.tools import list_ports

from gateway.deps import driver

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/serial", tags=["serial"])

_reconnect_lock = asyncio.Lock()


class SerialPortInfo(BaseModel):
    device: str
    description: str = ""


class ConnectBody(BaseModel):
    """Connect to a Roomba on `port`, or disconnect when `port` is empty / null."""

    port: str | None = Field(default=None, description="e.g. COM5 on Windows, /dev/ttyUSB0 on Linux")
    persist: bool = Field(
        default=False,
        description="If true, write ROOMBA_SERIAL_PORT to the project .env file.",
    )


def _list_ports_sync() -> list[SerialPortInfo]:
    return [SerialPortInfo(device=p.device, description=p.description or "") for p in list_ports.comports()]


@router.get("/ports", response_model=list[SerialPortInfo])
async def list_serial_ports() -> list[SerialPortInfo]:
    return await asyncio.to_thread(_list_ports_sync)


@router.get("/status")
async def serial_status() -> dict:
    return {
        "serial_port": driver.settings.serial_port,
        "roomba_connected": driver.connected,
        "mode": driver.mode,
    }


def _persist_port(port: str | None) -> None:
    env_path = Path.cwd() / ".env"
    if not env_path.is_file():
        raise HTTPException(
            status_code=400,
            detail=".env not found in the current working directory. Copy .env.example to .env first.",
        )
    set_key(str(env_path), "ROOMBA_SERIAL_PORT", port or "")
    logger.info("Updated ROOMBA_SERIAL_PORT in %s", env_path)


@router.post("/connect")
async def connect_serial(body: ConnectBody) -> dict:
    raw = (body.port or "").strip()
    normalized: str | None = raw or None

    async with _reconnect_lock:
        try:
            await driver.reconnect_serial(normalized)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except Exception as e:
            logger.exception("serial connect failed")
            raise HTTPException(status_code=500, detail=str(e)) from e

    if body.persist:
        _persist_port(normalized)

    return {
        "ok": True,
        "serial_port": driver.settings.serial_port,
        "roomba_connected": driver.connected,
        "mode": driver.mode,
    }


@router.post("/disconnect")
async def disconnect_serial() -> dict:
    async with _reconnect_lock:
        await driver.reconnect_serial(None)
    return {"ok": True, "serial_port": driver.settings.serial_port, "roomba_connected": driver.connected, "mode": driver.mode}
