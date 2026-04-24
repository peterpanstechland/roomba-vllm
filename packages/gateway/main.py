from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from butler_evaluator import ButlerEvaluatorSettings

from gateway.agent import init_host as init_agent_host
from gateway.agent import router as agent_router
from gateway.butler_ipc import init_host as init_butler_host
from gateway.butler_ipc import router as butler_ipc_router
from gateway.deps import driver
from gateway.perception_host import init_host as init_perception_host
from gateway.serial_api import router as serial_router
from gateway.settings import GatewaySettings
from gateway.vision import init_host as init_vision_host
from gateway.vision import router as vision_router
from gateway.webrtc import router as webrtc_router
from gateway.ws import router as ws_router
from roomba_driver.settings import RoombaSettings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
_gateway_settings = GatewaySettings()
_perception_host = init_perception_host()
_vision_host = init_vision_host(_gateway_settings, perception=_perception_host)
_agent_host = init_agent_host(_gateway_settings)
_butler_host = init_butler_host(
    ButlerEvaluatorSettings(),
    perception=_perception_host,
)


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
    try:
        await _perception_host.start()
    except Exception:
        logger.exception("perception host failed to start")
    try:
        await _vision_host.start()
    except Exception:
        logger.exception("vision worker failed to start")
    try:
        await _agent_host.start()
    except Exception:
        logger.exception("agent host failed to start")
    try:
        await _butler_host.start()
    except Exception:
        logger.exception("butler evaluator host failed to start")
    yield
    try:
        await _butler_host.stop()
    except Exception:
        logger.exception("butler evaluator host stop failed")
    try:
        await _agent_host.stop()
    except Exception:
        logger.exception("agent host stop failed")
    try:
        await _vision_host.stop()
    except Exception:
        logger.exception("vision worker stop failed")
    try:
        await _perception_host.stop()
    except Exception:
        logger.exception("perception host stop failed")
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
app.include_router(vision_router)
app.include_router(agent_router)
app.include_router(webrtc_router)
app.include_router(butler_ipc_router)


@app.get("/health")
async def health() -> dict:
    return {
        "ok": True,
        "roomba_connected": driver.connected,
        "mode": driver.mode,
        "serial_port": driver.settings.serial_port,
        "perception_enabled": _perception_host.started,
        "vision_enabled": _vision_host.worker is not None,
        "agent_enabled": _agent_host.service is not None,
        "butler_evaluator_enabled": _butler_host.settings.enabled,
        "butler_evaluator_active": _butler_host.service.active_count,
    }
