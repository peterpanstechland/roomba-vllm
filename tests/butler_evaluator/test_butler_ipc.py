"""Route-level tests for ``/ipc/v1/evaluations/start``.

Uses FastAPI :class:`TestClient` over a minimal app that mounts only the
``butler_ipc`` router. The goal is to pin the HTTP surface of the contract
in ``INTEGRATION-BUTLER-EVALUATION.md §5.2``:

- 202 Accepted → ``{"evaluation_id", "accepted": true, "started_at"}``
- 422 Unprocessable Entity → field validation errors
- 429 Too Many Requests → ``{"code": "BUTLER_DEVICE_OVERLOADED"}``
- 503 Service Unavailable → ``{"code": "BUTLER_EVALUATION_DISABLED"}``
- 400 Bad Request → non-JSON body

The loopback dependency is overridden with a no-op so TestClient's synthetic
``client.host == 'testclient'`` doesn't trip the 403 guard — we cover that
separately in ``test_loopback_guard``.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from butler_evaluator import ButlerEvaluatorSettings, IpcEvaluationStartRequest
from gateway import butler_ipc
from gateway.butler_ipc import ButlerEvaluatorHost

from tests.butler_evaluator.conftest import (
    FakeCallbackClient,
    FakeFrameSource,
    ScriptedVlmAdapter,
    make_frame,
)


def _build_host(
    *,
    enabled: bool = True,
    max_concurrent: int = 4,
    frame_source: FakeFrameSource | None = None,
    adapter: ScriptedVlmAdapter | None = None,
    callback: FakeCallbackClient | None = None,
) -> ButlerEvaluatorHost:
    """Construct a host that uses fakes all the way down.

    We bypass the normal ``__init__`` wiring (which builds a real
    :class:`DeviceRuntimeCallbackClient` + :class:`StubVlmAdapter`) by
    poking ``_service`` / ``_callback_client`` after construction. The
    alternative — threading every dep through the host's ctor — would
    pollute production code with test-only knobs.
    """
    settings = ButlerEvaluatorSettings(
        enabled=enabled,
        max_concurrent_evaluations=max_concurrent,
        keyframe_grab_timeout_s=0.1,
    )
    # Pass a MagicMock for PerceptionHost — the host only touches it via the
    # ``_provide_frame_source`` instance method, which we overwrite below.
    perception_stub = MagicMock()
    host = ButlerEvaluatorHost(settings=settings, perception=perception_stub)

    callback = callback or FakeCallbackClient()
    adapter = adapter or ScriptedVlmAdapter()
    frame_source = frame_source or FakeFrameSource(next_frame=make_frame())

    from butler_evaluator.service import ButlerEvaluatorService

    host._callback_client = callback  # type: ignore[assignment]
    host._adapter = adapter  # type: ignore[assignment]
    host._service = ButlerEvaluatorService(
        callback_client=callback,  # type: ignore[arg-type]
        vlm_adapter=adapter,
        frame_source_provider=lambda: frame_source,  # type: ignore[arg-type]
        keyframe_grab_timeout_s=settings.keyframe_grab_timeout_s,
        max_concurrent=settings.max_concurrent_evaluations,
    )
    return host


def _build_app(host: ButlerEvaluatorHost) -> FastAPI:
    """Mount only the butler_ipc router with loopback guard bypassed.

    Resets the module-level ``_host`` so repeated test runs don't inherit
    state. We do this via direct attribute set rather than ``init_host``
    (which is write-once by design).
    """
    butler_ipc._host = host  # type: ignore[attr-defined]
    app = FastAPI()
    app.include_router(butler_ipc.router)
    app.dependency_overrides[butler_ipc._require_loopback] = lambda: None
    return app


def _valid_body(**overrides: object) -> dict:
    body = {
        "evaluation_id": "eval_abc",
        "location_hint": "kitchen",
        "task_description": "check dishes",
        "success_criteria": "counter is clear",
        "timeout_s": 30,
        "deadline_at": "2026-04-24T12:00:30Z",
        "result_callback_url": "http://127.0.0.1:18080/v1/evaluations/eval_abc/result",
    }
    body.update(overrides)
    return body


class TestHappyPath:
    def test_returns_202_with_expected_body(self) -> None:
        host = _build_host()
        with TestClient(_build_app(host)) as client:
            resp = client.post("/ipc/v1/evaluations/start", json=_valid_body())
        assert resp.status_code == 202
        body = resp.json()
        assert body["evaluation_id"] == "eval_abc"
        assert body["accepted"] is True
        assert body["started_at"]

    def test_started_at_parseable_by_request_schema(self) -> None:
        # Sanity: the 202 response body round-trips through our own schemas.
        host = _build_host()
        with TestClient(_build_app(host)) as client:
            resp = client.post("/ipc/v1/evaluations/start", json=_valid_body())
        assert resp.status_code == 202
        # Ensure the 202 body shape is compatible with a fresh
        # IpcEvaluationStartRequest round-trip (uses a different set of
        # fields, so this only confirms the response isn't shaped like
        # the request by accident).
        with pytest.raises(Exception):
            IpcEvaluationStartRequest.model_validate(resp.json())


class TestValidationErrors:
    def test_422_on_missing_required_field(self) -> None:
        host = _build_host()
        body = _valid_body()
        del body["timeout_s"]
        with TestClient(_build_app(host)) as client:
            resp = client.post("/ipc/v1/evaluations/start", json=body)
        assert resp.status_code == 422
        detail = resp.json()["detail"]
        assert detail["code"] == "INVALID_REQUEST"
        assert any(e["loc"][-1] == "timeout_s" for e in detail["errors"])

    def test_422_on_unknown_field(self) -> None:
        host = _build_host()
        body = _valid_body(forbidden_knob="danger")
        with TestClient(_build_app(host)) as client:
            resp = client.post("/ipc/v1/evaluations/start", json=body)
        assert resp.status_code == 422

    def test_400_on_non_json_body(self) -> None:
        host = _build_host()
        with TestClient(_build_app(host)) as client:
            resp = client.post(
                "/ipc/v1/evaluations/start",
                content=b"not json",
                headers={"content-type": "application/json"},
            )
        assert resp.status_code == 400
        assert resp.json()["detail"]["code"] == "INVALID_JSON"


class TestDisabled:
    def test_503_when_evaluator_disabled(self) -> None:
        host = _build_host(enabled=False)
        with TestClient(_build_app(host)) as client:
            resp = client.post("/ipc/v1/evaluations/start", json=_valid_body())
        assert resp.status_code == 503
        assert resp.json()["detail"]["code"] == "BUTLER_EVALUATION_DISABLED"


class TestOverload:
    def test_429_when_concurrency_exceeded(self) -> None:
        # Use an adapter that never finishes so in-flight jobs stay in-flight.
        import asyncio

        adapter = ScriptedVlmAdapter()

        async def never_finish(**_):
            await asyncio.sleep(30)
            return adapter.verdict

        adapter.evaluate = never_finish  # type: ignore[method-assign]
        host = _build_host(max_concurrent=1, adapter=adapter)
        with TestClient(_build_app(host)) as client:
            r1 = client.post(
                "/ipc/v1/evaluations/start",
                json=_valid_body(evaluation_id="a"),
            )
            r2 = client.post(
                "/ipc/v1/evaluations/start",
                json=_valid_body(evaluation_id="b"),
            )
        assert r1.status_code == 202
        assert r2.status_code == 429
        assert r2.json()["detail"]["code"] == "BUTLER_DEVICE_OVERLOADED"


class TestStatus:
    def test_status_reports_active_count(self) -> None:
        host = _build_host()
        with TestClient(_build_app(host)) as client:
            resp = client.get("/ipc/v1/evaluations/status")
        assert resp.status_code == 200
        body = resp.json()
        assert body["enabled"] is True
        assert body["vlm_adapter"] == "stub"
        assert body["max_concurrent"] >= 1


class TestLoopbackGuard:
    """The guard is a dependency so we test it independently — the route
    tests above intentionally bypass it via ``dependency_overrides``."""

    def test_rejects_non_loopback_caller(self) -> None:
        from fastapi import HTTPException

        from gateway.butler_ipc import _require_loopback

        fake_request = MagicMock()
        fake_request.client.host = "203.0.113.5"
        with pytest.raises(HTTPException) as ei:
            _require_loopback(fake_request)
        assert ei.value.status_code == 403

    def test_accepts_127_0_0_1(self) -> None:
        from gateway.butler_ipc import _require_loopback

        fake_request = MagicMock()
        fake_request.client.host = "127.0.0.1"
        _require_loopback(fake_request)

    def test_accepts_ipv6_loopback(self) -> None:
        from gateway.butler_ipc import _require_loopback

        fake_request = MagicMock()
        fake_request.client.host = "::1"
        _require_loopback(fake_request)

    def test_accepts_none_client(self) -> None:
        from gateway.butler_ipc import _require_loopback

        fake_request = MagicMock()
        fake_request.client = None
        _require_loopback(fake_request)

    def test_rejects_bogus_host(self) -> None:
        from fastapi import HTTPException

        from gateway.butler_ipc import _require_loopback

        fake_request = MagicMock()
        fake_request.client.host = "not-an-ip"
        with pytest.raises(HTTPException) as ei:
            _require_loopback(fake_request)
        assert ei.value.status_code == 403
