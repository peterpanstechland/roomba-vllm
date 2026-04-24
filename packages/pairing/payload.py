"""Parse + validate the QR-code payload Frostoria burns into the pairing image.

Wire spec (``PAIRING-QR.md`` §1, protocol v1)::

    {"v":1,"url":"https://...","code":"99415283","exp":"2026-04-23T00:27:53Z","fp_hint":"客厅炉边"}

Why a dedicated module (vs. inlining into ``service.py``):

- Pure logic, no I/O — trivial to unit-test edge cases for every
  ``PairingPayloadError`` code (``QR_NOT_JSON`` / ``QR_PROTOCOL_TOO_NEW`` /
  ``QR_FIELD_MISSING`` / ``QR_EXPIRED``).
- Mirrors the error taxonomy in :mod:`shared.schemas.pairing` so the
  ``service`` layer can forward ``exc.code`` straight into a
  ``PairingError`` without re-mapping strings.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

PAIRING_QR_PROTOCOL_VERSION = 1

_REQUIRED_FIELDS = ("url", "code", "exp")

PairingPayloadErrorCode = Literal[
    "QR_NOT_JSON",
    "QR_PROTOCOL_TOO_NEW",
    "QR_FIELD_MISSING",
    "QR_EXPIRED",
]


class PairingPayloadError(Exception):
    """Structured decode/validation failure. ``code`` is the stable identifier
    the service layer forwards to the UI; ``message`` is human-readable."""

    def __init__(self, code: PairingPayloadErrorCode, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


@dataclass(slots=True, frozen=True)
class QrPayload:
    """A validated, decoded Frostoria pair-QR payload.

    ``raw`` is kept so the service can replay the exact string that came off
    the camera into device_runtime's ``code`` field without re-serialising
    (avoids canonicalisation mismatches if the payload had unexpected but
    valid JSON encoding quirks).
    """

    version: int
    url: str
    code: str
    expires_at: datetime
    fp_hint: str | None
    raw: str


def parse_qr_payload(raw: str, *, now: datetime | None = None) -> QrPayload:
    """Decode and validate a scanned QR string.

    Accepts the exact string the decoder produced. Returns a :class:`QrPayload`
    on success; raises :class:`PairingPayloadError` with a stable ``code`` on
    any validation failure (per PAIRING-QR.md §1.2, §3.2).

    Validation order matches the spec: JSON → ``v`` → required fields → ``exp``.
    Any step failing short-circuits — we never enroll a half-validated code.
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PairingPayloadError(
            "QR_NOT_JSON",
            f"扫到的不是 Frostoria 配对码 ({exc.msg})",
        ) from exc

    if not isinstance(data, dict):
        raise PairingPayloadError(
            "QR_NOT_JSON",
            "配对码必须是 JSON 对象",
        )

    version = data.get("v")
    if version != PAIRING_QR_PROTOCOL_VERSION:
        raise PairingPayloadError(
            "QR_PROTOCOL_TOO_NEW",
            f"配对协议版本 {version!r} 不支持，请升级 device_runtime",
        )

    missing = [f for f in _REQUIRED_FIELDS if not data.get(f)]
    if missing:
        raise PairingPayloadError(
            "QR_FIELD_MISSING",
            f"配对码缺字段: {', '.join(missing)}",
        )

    exp_raw = data["exp"]
    try:
        expires_at = _parse_iso_utc(exp_raw)
    except ValueError as exc:
        raise PairingPayloadError(
            "QR_FIELD_MISSING",
            f"配对码 exp 字段格式不合法: {exp_raw!r}",
        ) from exc

    now_utc = now or datetime.now(timezone.utc)
    if expires_at <= now_utc:
        raise PairingPayloadError(
            "QR_EXPIRED",
            "配对码已过期，请让家人重新生成",
        )

    url = str(data["url"]).strip()
    code = str(data["code"]).strip()
    fp_hint_raw = data.get("fp_hint")
    fp_hint = str(fp_hint_raw).strip() if fp_hint_raw else None

    return QrPayload(
        version=int(version),
        url=url,
        code=code,
        expires_at=expires_at,
        fp_hint=fp_hint or None,
        raw=raw,
    )


def _parse_iso_utc(raw: str) -> datetime:
    """Parse the ISO-8601 ``exp`` field, tolerant of both ``...Z`` and
    explicit offsets. Always returned as an aware UTC datetime."""
    if raw.endswith("Z"):
        normalised = raw[:-1] + "+00:00"
    else:
        normalised = raw
    parsed = datetime.fromisoformat(normalised)
    if parsed.tzinfo is None:
        # v1 spec is UTC, but be lenient: treat naive as UTC rather than
        # erroring out — comparison to `now(UTC)` is what actually matters.
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
