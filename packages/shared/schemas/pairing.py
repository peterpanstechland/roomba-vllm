"""Wire types for the QR-pairing session on ``/api/pair/*`` + ``/ws/pair/events``.

One pairing session has a linear state machine:

    idle → scanning → enrolling → (success | failed) → idle

- ``idle``     — no session; the camera consumer is detached, zero overhead.
- ``scanning`` — a session is live; the third perception consumer is attached,
                 decoding frames at ``PAIRING_DECODE_FPS`` looking for a valid
                 Frostoria QR payload. Auto-expires after ``timeoutS``.
- ``enrolling`` — a well-formed QR has been decoded; device_runtime is running
                 the enroll job on 127.0.0.1:18080. We polled its job store and
                 will flip to the terminal state once it reports back.
- ``success``  — device_runtime persisted the new ``device.toml`` and is about
                 to self-SIGTERM. Next systemd restart will bring it back with
                 the new identity.
- ``failed``   — one of: QR decode error, expired QR, backend rejection,
                 device_runtime IPC timeout. ``error`` carries a stable code so
                 the UI can branch without parsing messages.

Keep field names camelCase on the wire (JS convention on the consumer side).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PairingState = Literal["idle", "scanning", "enrolling", "success", "failed"]

PairingErrorCode = Literal[
    # QR-level (decoder / payload validation) ---------------------------------
    "QR_NOT_JSON",
    "QR_PROTOCOL_TOO_NEW",
    "QR_FIELD_MISSING",
    "QR_EXPIRED",
    # IPC to device_runtime ---------------------------------------------------
    "DEVICE_RUNTIME_UNREACHABLE",
    "DEVICE_RUNTIME_REJECTED",
    "ENROLL_TIMEOUT",
    # Propagated from device_runtime's EnrollFlowError ------------------------
    "BASE_URL_UNKNOWN",
    "FINGERPRINT_UNKNOWN",
    "ENROLL_REJECTED",
    "CONFIG_WRITE_FAILED",
    "CONFIG_INVALID",
    "UNEXPECTED_ERROR",
    # Session lifecycle -------------------------------------------------------
    "SESSION_EXPIRED",
    "SESSION_CANCELLED",
]


class _CamelModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


class PairingError(_CamelModel):
    """Structured failure. ``code`` is the stable, machine-readable identifier."""

    code: PairingErrorCode
    message: str = Field(description="Operator-facing human message, may be i18n'd later.")


class PairingSuccess(_CamelModel):
    """Non-secret result once device_runtime finishes. The JWT / MQTT password
    never reach the gateway — they're written straight to ``device.toml``."""

    device_id: str = Field(alias="deviceId")
    family_id: str = Field(alias="familyId")
    mqtt_broker_url: str | None = Field(default=None, alias="mqttBrokerUrl")
    mqtt_client_id: str | None = Field(default=None, alias="mqttClientId")
    restart_scheduled: bool = Field(
        default=False,
        alias="restartScheduled",
        description=(
            "True once device_runtime has armed its self-SIGTERM timer. "
            "The UI should show 'restarting…' and stop expecting further events."
        ),
    )


class PairingStatus(_CamelModel):
    """Full snapshot, returned by ``GET /api/pair/status`` and pushed as the
    ``status`` event over ``/ws/pair/events`` on every state transition."""

    type: Literal["status"] = "status"
    state: PairingState
    session_id: str | None = Field(default=None, alias="sessionId")
    started_at: float | None = Field(
        default=None,
        alias="startedAt",
        description="Unix seconds when the session entered `scanning`.",
    )
    expires_at: float | None = Field(
        default=None,
        alias="expiresAt",
        description="Unix seconds when the session will auto-expire if still `scanning`.",
    )
    job_id: str | None = Field(
        default=None,
        alias="jobId",
        description="device_runtime job id, present from `enrolling` onward.",
    )
    error: PairingError | None = None
    result: PairingSuccess | None = None


class PairingLog(_CamelModel):
    """Free-form operator-visible progress note (e.g. 'QR 识别，正在绑定…').

    Lightweight by design: the UI can show the latest one inline without
    owning a transcript. Status transitions carry the canonical state; logs
    are only for 'what's happening right now' flavour.
    """

    type: Literal["log"] = "log"
    ts: float = Field(description="Unix seconds.")
    level: Literal["info", "warn", "error"] = "info"
    message: str


PairingEvent = PairingStatus | PairingLog
