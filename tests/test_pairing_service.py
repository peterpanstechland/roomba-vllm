"""State-machine tests for :class:`pairing.PairingService`.

What this file covers:

- idle → scanning → enrolling → success (happy path, incl. ``PairingSuccess`` envelope)
- scanning → failed (``QR_EXPIRED``, ``QR_NOT_JSON``) — validation failures short-circuit
- scanning → failed (``DEVICE_RUNTIME_UNREACHABLE``) — submit call raises
- enrolling → failed (``ENROLL_REJECTED`` propagated from snapshot error)
- session auto-expiry (``SESSION_EXPIRED``)

We fake :class:`DeviceRuntimeClient` and :class:`PairingFrameConsumer` because
they pull in httpx / cv2 / opencv models that are irrelevant to the service's
control flow. The QR decoder is bypassed entirely — tests feed
:class:`QrDetection` instances straight into :meth:`on_qr_detected`.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from pairing import PairingService, PairingSettings
from pairing.device_runtime_client import (
    DeviceRuntimeSubmitResult,
    EnrollSnapshot,
)
from pairing.qr_decoder import QrDetection


@dataclass
class _FakeClient:
    """Stand-in for :class:`DeviceRuntimeClient`.

    ``submit_side_effect`` and ``status_side_effect`` can be plain values
    (returned) or exceptions (raised). ``status_queue`` overrides everything,
    yielding one snapshot per call until exhausted.
    """

    submit_result: DeviceRuntimeSubmitResult | None = None
    submit_side_effect: BaseException | None = None
    status_queue: list[EnrollSnapshot | BaseException] | None = None
    submit_calls: list[dict[str, Any]] | None = None

    def __post_init__(self) -> None:
        self.submit_calls = []

    async def submit_enroll(
        self, *, code: str, url: str | None, device_nickname: str | None
    ) -> DeviceRuntimeSubmitResult:
        assert self.submit_calls is not None
        self.submit_calls.append(
            {"code": code, "url": url, "device_nickname": device_nickname}
        )
        if self.submit_side_effect is not None:
            raise self.submit_side_effect
        assert self.submit_result is not None, "submit_result must be set in tests"
        return self.submit_result

    async def get_status(self, job_id: str) -> EnrollSnapshot:
        if self.status_queue is None:
            raise AssertionError("status_queue not configured")
        if not self.status_queue:
            raise AssertionError("status_queue drained")
        entry = self.status_queue.pop(0)
        if isinstance(entry, BaseException):
            raise entry
        return entry

    async def aclose(self) -> None:
        return None


@dataclass
class _FakeConsumer:
    """No-op stand-in for :class:`PairingFrameConsumer`."""

    enable_calls: int = 0
    disable_calls: int = 0
    close_calls: int = 0

    def enable(self) -> None:
        self.enable_calls += 1

    def disable(self) -> None:
        self.disable_calls += 1

    async def aclose(self) -> None:
        self.close_calls += 1


def _settings(**overrides: Any) -> PairingSettings:
    data: dict[str, Any] = {
        "enabled": True,
        "session_timeout_s": 30.0,
        "enroll_poll_interval_s": 0.01,
        "enroll_poll_timeout_s": 2.0,
    }
    data.update(overrides)
    return PairingSettings(**data)


def _valid_qr(expires_in_s: int = 120) -> QrDetection:
    exp = (datetime.now(timezone.utc) + timedelta(seconds=expires_in_s)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    payload = json.dumps(
        {
            "v": 1,
            "url": "https://frostoria.robomon.cn",
            "code": "99415283",
            "exp": exp,
            "fp_hint": "客厅炉边",
        },
        ensure_ascii=False,
    )
    return QrDetection(data=payload, points=None)


async def _wait_for_state(
    service: PairingService, target: str, timeout_s: float = 2.0
) -> None:
    """Poll the snapshot until we hit ``target``. Tests prefer this over
    sleeping for a fixed time because poll_interval is 10ms."""
    deadline = asyncio.get_event_loop().time() + timeout_s
    while asyncio.get_event_loop().time() < deadline:
        if service.snapshot().state == target:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(
        f"state never reached {target!r}; last snapshot={service.snapshot().model_dump()}"
    )


# ----------------------------------------------------------------------
# Happy path
# ----------------------------------------------------------------------


class TestHappyPath:
    async def test_idle_to_success(self) -> None:
        fake = _FakeClient(
            submit_result=DeviceRuntimeSubmitResult(accepted=True, job_id="job-1"),
            status_queue=[
                EnrollSnapshot(
                    state="pending",
                    job_id="job-1",
                    started_at=None,
                    finished_at=None,
                    result=None,
                    error=None,
                    raw={},
                ),
                EnrollSnapshot(
                    state="success",
                    job_id="job-1",
                    started_at=1.0,
                    finished_at=2.5,
                    result={
                        "deviceId": "01K-DEV-1",
                        "familyId": "01K-FAM-1",
                        "mqttClientId": "butler-01K-DEV-1",
                        "mqttBrokerUrl": "mqtts://mqtt.robomon.cn:8883",
                        "restartScheduled": True,
                    },
                    error=None,
                    raw={},
                ),
            ],
        )
        consumer = _FakeConsumer()
        svc = PairingService(
            settings=_settings(),
            frame_consumer=consumer,  # type: ignore[arg-type]
            device_runtime=fake,  # type: ignore[arg-type]
        )
        try:
            snap = await svc.start_session()
            assert snap.state == "scanning"
            assert consumer.enable_calls == 1
            await svc.on_qr_detected(_valid_qr())
            await _wait_for_state(svc, "success")
            assert fake.submit_calls == [
                {
                    "code": "99415283",
                    "url": "https://frostoria.robomon.cn",
                    "device_nickname": "客厅炉边",
                }
            ]
            final = svc.snapshot()
            assert final.result is not None
            assert final.result.device_id == "01K-DEV-1"
            assert final.result.family_id == "01K-FAM-1"
            assert final.result.mqtt_client_id == "butler-01K-DEV-1"
            assert final.result.restart_scheduled is True
            assert consumer.disable_calls >= 1  # Decoder turned off before submit
        finally:
            await svc.aclose()


# ----------------------------------------------------------------------
# Validation failures (QR_* family)
# ----------------------------------------------------------------------


class TestQrValidationFailures:
    async def test_expired_qr_fails_fast(self) -> None:
        fake = _FakeClient(
            submit_result=DeviceRuntimeSubmitResult(accepted=True, job_id="never"),
        )
        svc = PairingService(
            settings=_settings(),
            frame_consumer=_FakeConsumer(),  # type: ignore[arg-type]
            device_runtime=fake,  # type: ignore[arg-type]
        )
        try:
            await svc.start_session()
            await svc.on_qr_detected(_valid_qr(expires_in_s=-1))
            await _wait_for_state(svc, "failed")
            snap = svc.snapshot()
            assert snap.error is not None
            assert snap.error.code == "QR_EXPIRED"
            assert fake.submit_calls == []  # never hit the backend
        finally:
            await svc.aclose()

    async def test_non_json_qr_reports_not_json(self) -> None:
        svc = PairingService(
            settings=_settings(),
            frame_consumer=_FakeConsumer(),  # type: ignore[arg-type]
            device_runtime=_FakeClient(),  # type: ignore[arg-type]
        )
        try:
            await svc.start_session()
            await svc.on_qr_detected(QrDetection(data="hello world", points=None))
            await _wait_for_state(svc, "failed")
            assert svc.snapshot().error is not None
            assert svc.snapshot().error.code == "QR_NOT_JSON"  # type: ignore[union-attr]
        finally:
            await svc.aclose()


# ----------------------------------------------------------------------
# IPC failures
# ----------------------------------------------------------------------


class TestIpcFailures:
    async def test_submit_raising_maps_to_unreachable(self) -> None:
        fake = _FakeClient(
            submit_side_effect=ConnectionRefusedError("loopback nope"),
        )
        svc = PairingService(
            settings=_settings(),
            frame_consumer=_FakeConsumer(),  # type: ignore[arg-type]
            device_runtime=fake,  # type: ignore[arg-type]
        )
        try:
            await svc.start_session()
            await svc.on_qr_detected(_valid_qr())
            await _wait_for_state(svc, "failed")
            err = svc.snapshot().error
            assert err is not None
            assert err.code == "DEVICE_RUNTIME_UNREACHABLE"
        finally:
            await svc.aclose()

    async def test_enroll_failure_snapshot_surfaces_code(self) -> None:
        fake = _FakeClient(
            submit_result=DeviceRuntimeSubmitResult(accepted=True, job_id="job-x"),
            status_queue=[
                EnrollSnapshot(
                    state="failed",
                    job_id="job-x",
                    started_at=1.0,
                    finished_at=1.5,
                    result=None,
                    error={
                        "code": "ENROLL_REJECTED",
                        "message": "pair code already consumed",
                    },
                    raw={},
                ),
            ],
        )
        svc = PairingService(
            settings=_settings(),
            frame_consumer=_FakeConsumer(),  # type: ignore[arg-type]
            device_runtime=fake,  # type: ignore[arg-type]
        )
        try:
            await svc.start_session()
            await svc.on_qr_detected(_valid_qr())
            await _wait_for_state(svc, "failed")
            err = svc.snapshot().error
            assert err is not None
            assert err.code == "ENROLL_REJECTED"
            assert "pair code already consumed" in err.message
        finally:
            await svc.aclose()


# ----------------------------------------------------------------------
# Session lifecycle
# ----------------------------------------------------------------------


class TestSessionLifecycle:
    async def test_stop_from_scanning_returns_to_idle(self) -> None:
        svc = PairingService(
            settings=_settings(),
            frame_consumer=_FakeConsumer(),  # type: ignore[arg-type]
            device_runtime=_FakeClient(),  # type: ignore[arg-type]
        )
        try:
            await svc.start_session()
            assert svc.snapshot().state == "scanning"
            await svc.stop_session()
            assert svc.snapshot().state == "idle"
            assert svc.snapshot().session_id is None
        finally:
            await svc.aclose()

    async def test_double_start_is_noop(self) -> None:
        svc = PairingService(
            settings=_settings(),
            frame_consumer=_FakeConsumer(),  # type: ignore[arg-type]
            device_runtime=_FakeClient(),  # type: ignore[arg-type]
        )
        try:
            first = await svc.start_session()
            second = await svc.start_session()
            assert first.session_id == second.session_id
        finally:
            await svc.aclose()

    async def test_auto_expiry_transitions_to_failed(self) -> None:
        svc = PairingService(
            settings=_settings(session_timeout_s=0.05),
            frame_consumer=_FakeConsumer(),  # type: ignore[arg-type]
            device_runtime=_FakeClient(),  # type: ignore[arg-type]
        )
        try:
            await svc.start_session()
            await _wait_for_state(svc, "failed", timeout_s=1.0)
            err = svc.snapshot().error
            assert err is not None
            assert err.code == "SESSION_EXPIRED"
        finally:
            await svc.aclose()

    async def test_disabled_setting_rejects_start(self) -> None:
        svc = PairingService(
            settings=_settings(enabled=False),
            frame_consumer=_FakeConsumer(),  # type: ignore[arg-type]
            device_runtime=_FakeClient(),  # type: ignore[arg-type]
        )
        try:
            with pytest.raises(RuntimeError, match="pairing disabled"):
                await svc.start_session()
        finally:
            await svc.aclose()
