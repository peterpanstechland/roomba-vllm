from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from gateway.deps import driver
from gateway.serial_api import router as serial_router
from gateway.settings import GatewaySettings
from gateway.ws import router as ws_router
from roomba_driver.settings import RoombaSettings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
_gateway_settings = GatewaySettings()


@asynccontextmanager
async def lifespan(_: FastAPI):
    rs = RoombaSettings()
    if rs.serial_port:
        try:
            await driver.connect()
        except Exception:
            logger.exception("Roomba connect failed at startup (is ROOMBA_SERIAL_PORT correct?)")
    else:
        logger.warning(
            "ROOMBA_SERIAL_PORT is not set; gateway will start without connecting. "
            "Use the web UI Serial panel or set ROOMBA_SERIAL_PORT in .env, then connect."
        )
    yield
    try:
        await driver.disconnect()
    except Exception:
        logger.exception("Roomba disconnect failed")


app = FastAPI(title="Roomba Test Gateway", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_gateway_settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(ws_router)
app.include_router(serial_router)


@app.get("/health")
async def health() -> dict:
    return {
        "ok": True,
        "roomba_connected": driver.connected,
        "mode": driver.mode,
        "serial_port": driver.settings.serial_port,
    }
