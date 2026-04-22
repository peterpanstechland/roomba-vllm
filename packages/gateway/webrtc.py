"""WebRTC signaling — server-push of the live camera feed.

Endpoints
---------

- ``POST /api/webrtc/offer`` — browser sends SDP offer; we attach a relayed
  copy of the perception camera track and return the SDP answer.
- ``GET  /api/webrtc/status`` — diagnostic snapshot (camera kind, peers, drops).

Flow
----

The browser is the *receiver*. We do not negotiate an inbound video track,
we add a sendonly track from the perception relay. ICE is trickle-disabled
(server collects candidates synchronously before answering) — this keeps the
HTTP shape dead simple at the cost of a few hundred ms of one-time setup,
which is fine for a LAN-only deployment.

Single viewer policy
--------------------

Empirically, ``aiortc`` 1.14 + ``PyAV`` 16 + ``pylibsrtp`` 1.0 on Python 3.14 /
aarch64 segfaults inside the H.264/SRTP path when **two encoders run in
parallel**. The root cause is in the C extensions, not in our code, and we
cannot work around it from Python. Until the toolchain stabilises we enforce
"one viewer at a time": a new ``/api/webrtc/offer`` evicts any existing peer
*before* negotiation. This is the right UX for a single-user robot anyway —
opening a second tab takes over the stream rather than racing with the first.
"""

from __future__ import annotations

import logging

from aiortc import RTCPeerConnection, RTCSessionDescription
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from gateway.perception_host import host as perception_host

logger = logging.getLogger(__name__)

router = APIRouter()


class WebRTCOffer(BaseModel):
    sdp: str = Field(..., description="Browser SDP offer")
    type: str = Field(..., description="SDP type, must be 'offer'")


class WebRTCAnswer(BaseModel):
    sdp: str
    type: str


@router.post("/api/webrtc/offer", response_model=WebRTCAnswer)
async def webrtc_offer(offer: WebRTCOffer) -> WebRTCAnswer:
    if offer.type != "offer":
        raise HTTPException(status_code=400, detail="type must be 'offer'")
    host = perception_host()
    if not host.started:
        raise HTTPException(status_code=503, detail="perception not started; no camera available")

    await host.evict_all_peers()

    pc = RTCPeerConnection()
    host.register_peer(pc)

    @pc.on("connectionstatechange")
    async def _on_state_change() -> None:
        state = pc.connectionState
        logger.info("webrtc peer state -> %s", state)
        if state in ("closed", "failed"):
            host.unregister_peer(pc)

    track = host.subscribe_track()
    pc.addTrack(track)

    try:
        await pc.setRemoteDescription(RTCSessionDescription(sdp=offer.sdp, type=offer.type))
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
    except Exception as exc:  # noqa: BLE001
        host.unregister_peer(pc)
        await pc.close()
        logger.exception("webrtc negotiation failed")
        raise HTTPException(status_code=500, detail=f"negotiation failed: {exc}") from exc

    return WebRTCAnswer(
        sdp=pc.localDescription.sdp,
        type=pc.localDescription.type,
    )


@router.get("/api/webrtc/status")
async def webrtc_status() -> dict:
    return perception_host().status()
