"""Unit tests for :func:`pairing.parse_qr_payload`.

Each ``PairingPayloadError`` code gets at least one explicit path. The happy
path is exercised twice — once with and once without ``fp_hint`` — to lock in
the optional-field semantics.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from pairing import PairingPayloadError, parse_qr_payload

_FIXED_NOW = datetime(2026, 4, 23, 0, 20, 0, tzinfo=timezone.utc)


def _future_iso(offset_s: int = 300) -> str:
    """Build an ``exp`` value that is :attr:`offset_s` seconds after ``_FIXED_NOW``."""
    return (_FIXED_NOW + timedelta(seconds=offset_s)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _payload(**overrides) -> str:
    """Serialise a v1 payload; overrides replace/remove fields."""
    base = {
        "v": 1,
        "url": "https://frostoria.robomon.cn",
        "code": "99415283",
        "exp": _future_iso(300),
        "fp_hint": "客厅炉边",
    }
    base.update(overrides)
    base = {k: v for k, v in base.items() if v is not _DELETE}
    return json.dumps(base, ensure_ascii=False)


_DELETE = object()  # Sentinel: _payload drops keys whose value is this.


class TestHappyPath:
    def test_full_payload(self) -> None:
        raw = _payload()
        pl = parse_qr_payload(raw, now=_FIXED_NOW)
        assert pl.version == 1
        assert pl.url == "https://frostoria.robomon.cn"
        assert pl.code == "99415283"
        assert pl.fp_hint == "客厅炉边"
        assert pl.expires_at > _FIXED_NOW
        assert pl.raw == raw

    def test_fp_hint_optional(self) -> None:
        pl = parse_qr_payload(_payload(fp_hint=_DELETE), now=_FIXED_NOW)
        assert pl.fp_hint is None

    def test_fp_hint_whitespace_coerced_to_none(self) -> None:
        """Blank hint shouldn't leak as an empty string nickname."""
        pl = parse_qr_payload(_payload(fp_hint="   "), now=_FIXED_NOW)
        assert pl.fp_hint is None

    def test_strips_trailing_whitespace_on_url_and_code(self) -> None:
        pl = parse_qr_payload(
            _payload(url="  https://frostoria.robomon.cn ", code=" 99415283 "),
            now=_FIXED_NOW,
        )
        assert pl.url == "https://frostoria.robomon.cn"
        assert pl.code == "99415283"


class TestQrNotJson:
    def test_not_json_at_all(self) -> None:
        with pytest.raises(PairingPayloadError) as exc:
            parse_qr_payload("just some text", now=_FIXED_NOW)
        assert exc.value.code == "QR_NOT_JSON"

    def test_json_array_rejected(self) -> None:
        with pytest.raises(PairingPayloadError) as exc:
            parse_qr_payload(json.dumps([1, 2, 3]), now=_FIXED_NOW)
        assert exc.value.code == "QR_NOT_JSON"


class TestQrProtocolTooNew:
    def test_missing_v_rejected(self) -> None:
        with pytest.raises(PairingPayloadError) as exc:
            parse_qr_payload(_payload(v=_DELETE), now=_FIXED_NOW)
        assert exc.value.code == "QR_PROTOCOL_TOO_NEW"

    def test_v2_rejected(self) -> None:
        with pytest.raises(PairingPayloadError) as exc:
            parse_qr_payload(_payload(v=2), now=_FIXED_NOW)
        assert exc.value.code == "QR_PROTOCOL_TOO_NEW"


class TestQrFieldMissing:
    @pytest.mark.parametrize("field", ["url", "code", "exp"])
    def test_required_field_missing(self, field: str) -> None:
        with pytest.raises(PairingPayloadError) as exc:
            parse_qr_payload(_payload(**{field: _DELETE}), now=_FIXED_NOW)
        assert exc.value.code == "QR_FIELD_MISSING"

    @pytest.mark.parametrize("field", ["url", "code"])
    def test_required_field_empty_string(self, field: str) -> None:
        with pytest.raises(PairingPayloadError) as exc:
            parse_qr_payload(_payload(**{field: ""}), now=_FIXED_NOW)
        assert exc.value.code == "QR_FIELD_MISSING"

    def test_malformed_exp_reports_missing(self) -> None:
        """An unparseable ``exp`` is reported as ``QR_FIELD_MISSING`` —
        same user remedy (regenerate), and treating it as 'expired' would
        be misleading."""
        with pytest.raises(PairingPayloadError) as exc:
            parse_qr_payload(_payload(exp="not-a-date"), now=_FIXED_NOW)
        assert exc.value.code == "QR_FIELD_MISSING"


class TestQrExpired:
    def test_already_past(self) -> None:
        exp_raw = (_FIXED_NOW - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with pytest.raises(PairingPayloadError) as exc:
            parse_qr_payload(_payload(exp=exp_raw), now=_FIXED_NOW)
        assert exc.value.code == "QR_EXPIRED"

    def test_exactly_now_treated_as_expired(self) -> None:
        """Spec: ``exp <= now()`` is expired (strict >), so an exp that
        equals the clock should not succeed."""
        exp_raw = _FIXED_NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
        with pytest.raises(PairingPayloadError) as exc:
            parse_qr_payload(_payload(exp=exp_raw), now=_FIXED_NOW)
        assert exc.value.code == "QR_EXPIRED"

    def test_tz_aware_exp_accepted(self) -> None:
        """Offset-form ``exp`` (e.g. ``+00:00``) must be treated identically
        to the ``Z`` form."""
        exp_raw = (_FIXED_NOW + timedelta(minutes=1)).isoformat()
        pl = parse_qr_payload(_payload(exp=exp_raw), now=_FIXED_NOW)
        assert pl.expires_at > _FIXED_NOW
