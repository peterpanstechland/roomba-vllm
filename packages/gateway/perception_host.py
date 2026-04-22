"""Singleton accessor for ``PerceptionHost`` inside the gateway process.

Pattern mirrors ``gateway.vision`` and ``gateway.agent`` — one instance shared
between vision wiring (frame source) and the WebRTC router (track relay).
"""

from __future__ import annotations

from perception import PerceptionHost, PerceptionSettings

_host: PerceptionHost | None = None


def init_host() -> PerceptionHost:
    global _host
    if _host is None:
        _host = PerceptionHost(PerceptionSettings())
    return _host


def host() -> PerceptionHost:
    if _host is None:
        raise RuntimeError("PerceptionHost not initialized; call init_host() in lifespan")
    return _host
