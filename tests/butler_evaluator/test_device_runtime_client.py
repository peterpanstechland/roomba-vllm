"""Tests for :class:`DeviceRuntimeCallbackClient`.

Uses :class:`httpx.MockTransport` to script device_runtime's responses.
That keeps tests fast, deterministic, and loopback-free — the transport
layer is the actual unit under test, so we want no real socket in the way.
"""

from __future__ import annotations

import pytest
import httpx

from butler_evaluator.device_runtime_client import (
    DeviceRuntimeCallbackClient,
    DeviceRuntimeCallbackError,
)
from butler_evaluator.schemas import (
    ErrorBody,
    EvaluationProgressPayload,
    EvaluationResultPayload,
)


def _sample_result() -> EvaluationResultPayload:
    return EvaluationResultPayload(
        evaluation_id="eval_abc",
        verdict="complete",
        reasoning="ok",
        key_frame=None,
        vlm_meta=None,
        started_at="2026-04-24T12:00:00Z",
        settled_at="2026-04-24T12:00:03Z",
        error=None,
    )


class TestPostResult:
    async def test_happy_path_204(self) -> None:
        calls: list[tuple[str, dict]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((str(request.url), request.read().decode()))
            return httpx.Response(204)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = DeviceRuntimeCallbackClient(client=http)
            await client.post_result(
                url="http://127.0.0.1:18080/v1/evaluations/eval_abc/result",
                payload=_sample_result(),
            )
        assert len(calls) == 1
        assert calls[0][0].endswith("/result")

    async def test_4xx_not_retried(self) -> None:
        call_count = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            return httpx.Response(404, text='{"detail":"unknown id"}')

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = DeviceRuntimeCallbackClient(
                client=http,
                retry_attempts=3,
                retry_backoff_s=0.01,
            )
            with pytest.raises(DeviceRuntimeCallbackError) as ei:
                await client.post_result(
                    url="http://x/y",
                    payload=_sample_result(),
                )
        # Exactly one attempt — 404 means device_runtime has decided.
        assert call_count == 1
        assert ei.value.status_code == 404
        assert ei.value.attempts == 1

    async def test_5xx_retried_and_eventually_succeeds(self) -> None:
        attempts = [500, 502, 204]
        idx = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal idx
            status = attempts[idx]
            idx += 1
            return httpx.Response(status)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = DeviceRuntimeCallbackClient(
                client=http,
                retry_attempts=3,
                retry_backoff_s=0.0,  # keep the test fast
            )
            await client.post_result(url="http://x/y", payload=_sample_result())
        assert idx == 3

    async def test_5xx_exhausts_retries_and_raises(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = DeviceRuntimeCallbackClient(
                client=http,
                retry_attempts=2,
                retry_backoff_s=0.0,
            )
            with pytest.raises(DeviceRuntimeCallbackError) as ei:
                await client.post_result(url="http://x/y", payload=_sample_result())
        assert ei.value.attempts == 2
        assert ei.value.status_code == 503

    async def test_transport_error_retried(self) -> None:
        call_count = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise httpx.ConnectError("connection refused")
            return httpx.Response(204)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = DeviceRuntimeCallbackClient(
                client=http,
                retry_attempts=3,
                retry_backoff_s=0.0,
            )
            await client.post_result(url="http://x/y", payload=_sample_result())
        assert call_count == 2

    async def test_sends_json_body_matching_payload(self) -> None:
        captured: dict | None = None

        def handler(request: httpx.Request) -> httpx.Response:
            import json

            nonlocal captured
            captured = json.loads(request.read())
            return httpx.Response(204)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = DeviceRuntimeCallbackClient(client=http)
            await client.post_result(
                url="http://x/y",
                payload=EvaluationResultPayload(
                    evaluation_id="eval_abc",
                    verdict=None,
                    reasoning=None,
                    key_frame=None,
                    vlm_meta=None,
                    started_at="2026-04-24T12:00:00Z",
                    settled_at="2026-04-24T12:00:03Z",
                    error=ErrorBody(code="VLM_FAILED", message="boom"),
                ),
            )
        assert captured is not None
        assert captured["evaluation_id"] == "eval_abc"
        assert captured["verdict"] is None
        assert captured["error"]["code"] == "VLM_FAILED"


class TestPostProgress:
    async def test_swallows_transport_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = DeviceRuntimeCallbackClient(client=http)
            # Must not raise — progress is best-effort.
            await client.post_progress(
                url="http://x/y",
                payload=EvaluationProgressPayload(
                    phase="observing", message="cam up", ts="2026-04-24T12:00:01Z"
                ),
            )

    async def test_swallows_4xx(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, text="nope")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = DeviceRuntimeCallbackClient(client=http)
            await client.post_progress(
                url="http://x/y",
                payload=EvaluationProgressPayload(
                    phase="observing", ts="2026-04-24T12:00:01Z"
                ),
            )


class TestBackoff:
    def test_exponential_capped(self) -> None:
        c = DeviceRuntimeCallbackClient(
            retry_attempts=5,
            retry_backoff_s=1.0,
            retry_max_backoff_s=3.5,
        )
        assert c._backoff_for(1) == 1.0
        assert c._backoff_for(2) == 2.0
        assert c._backoff_for(3) == 3.5  # capped from 4.0
        assert c._backoff_for(4) == 3.5
