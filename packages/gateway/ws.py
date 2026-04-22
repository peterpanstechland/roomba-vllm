from __future__ import annotations

import json
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from gateway.deps import driver

logger = logging.getLogger(__name__)

router = APIRouter()


@router.websocket("/ws/control")
async def ws_control(ws: WebSocket) -> None:
    await ws.accept()
    try:
        while True:
            raw = await ws.receive_text()
            try:
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise TypeError("message must be a JSON object")
                await driver.handle_control_dict(data)
                await ws.send_json({"type": "ack", "ok": True})
            except Exception as e:
                logger.exception("control message failed")
                await ws.send_json({"type": "error", "msg": str(e)})
    except WebSocketDisconnect:
        return


@router.websocket("/ws/telemetry")
async def ws_telemetry(ws: WebSocket) -> None:
    await ws.accept()
    q = await driver.register_telemetry()
    await driver.push_status()
    try:
        while True:
            msg = await q.get()
            await ws.send_json(msg)
    except WebSocketDisconnect:
        return
    finally:
        await driver.unregister_telemetry(q)
