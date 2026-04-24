"""HTTP client for the result/progress callback URLs embedded in the start
request.

device_runtime hands us a fully-qualified ``result_callback_url`` per
evaluation (e.g. ``http://127.0.0.1:18080/v1/evaluations/eval_abc123/result``)
and this module POSTs the terminal payload there.

Design choices:

- **Per-callback URL, not per-client base URL**: the URL arrives with the
  request, so we don't build the path ourselves. That keeps the evaluator
  agnostic to changes in device_runtime's IPC route layout.
- **Retries on transport errors only**: a 4xx means device_runtime already
  decided what to do with this ``evaluation_id``
  (``409 already_settled`` / ``404 unknown`` / ``400 bad body``) — replaying
  won't change the answer. We retry on connect/timeouts/5xx.
- **Exponential backoff with jitter-free ladder**: deterministic backoffs
  (``0.5s → 1.0s → 2.0s``) are easier to unit test. The loopback path
  effectively never contends, so jitter isn't useful.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

import httpx

from butler_evaluator.schemas import (
    EvaluationProgressPayload,
    EvaluationResultPayload,
)

logger = logging.getLogger(__name__)


class DeviceRuntimeCallbackError(RuntimeError):
    """Raised when all retry attempts have been exhausted, or when
    device_runtime returned a 4xx (not retryable).

    ``status_code`` is ``None`` for transport-level failures (connect error,
    timeout, DNS, ...) and ``0..599`` for HTTP responses. The service logs
    this and moves on — it's not the evaluator's job to fight device_runtime.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None,
        attempts: int,
        last_body: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.attempts = attempts
        self.last_body = last_body


@dataclass(slots=True, frozen=True)
class _RetryPolicy:
    attempts: int
    base_backoff_s: float
    max_backoff_s: float


class DeviceRuntimeCallbackClient:
    """Tiny wrapper around ``httpx.AsyncClient`` dedicated to the two
    callback endpoints.

    One instance per evaluator host — httpx keeps a connection pool open so
    back-to-back evaluations don't pay connect cost each time. Call
    :meth:`aclose` in the gateway's lifespan shutdown.
    """

    def __init__(
        self,
        *,
        timeout_s: float = 5.0,
        retry_attempts: int = 3,
        retry_backoff_s: float = 0.5,
        retry_max_backoff_s: float = 4.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if retry_attempts < 1:
            raise ValueError("retry_attempts must be >= 1")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout_s)
        self._policy = _RetryPolicy(
            attempts=retry_attempts,
            base_backoff_s=retry_backoff_s,
            max_backoff_s=retry_max_backoff_s,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def post_result(
        self,
        *,
        url: str,
        payload: EvaluationResultPayload,
    ) -> None:
        """POST the terminal result. Succeeds on any 2xx; raises on others.

        device_runtime returns ``204 No Content`` on success, ``404`` if the
        evaluator somehow learned about an evaluation_id it doesn't track,
        and ``409`` if the job was already settled (late callback). The
        service logs + drops those — nothing to retry.
        """
        await self._post_json_with_retry(url=url, json_body=payload.model_dump(mode="json"))

    async def post_progress(
        self,
        *,
        url: str,
        payload: EvaluationProgressPayload,
    ) -> None:
        """POST an optional progress update. Best-effort; we never retry
        progress — if it fails, the next progress update or the final
        result will tell device_runtime what's going on anyway.
        """
        try:
            resp = await self._client.post(url, json=payload.model_dump(mode="json"))
        except httpx.HTTPError as exc:
            logger.debug("post_progress: best-effort send failed: %s", exc)
            return
        if resp.status_code >= 400:
            logger.debug(
                "post_progress: device_runtime returned %d (body=%r) — dropping",
                resp.status_code,
                resp.text[:200],
            )

    async def _post_json_with_retry(
        self,
        *,
        url: str,
        json_body: dict,
    ) -> None:
        attempt = 0
        last_status: int | None = None
        last_body: str | None = None
        while attempt < self._policy.attempts:
            attempt += 1
            try:
                resp = await self._client.post(url, json=json_body)
            except httpx.HTTPError as exc:
                logger.warning(
                    "device_runtime callback transport error (attempt %d/%d): %s",
                    attempt,
                    self._policy.attempts,
                    exc,
                )
                if attempt >= self._policy.attempts:
                    raise DeviceRuntimeCallbackError(
                        f"device_runtime callback unreachable: {exc}",
                        status_code=None,
                        attempts=attempt,
                    ) from exc
                await asyncio.sleep(self._backoff_for(attempt))
                continue

            last_status = resp.status_code
            last_body = resp.text[:500] if resp.content else None
            if 200 <= resp.status_code < 300:
                return
            if 400 <= resp.status_code < 500:
                # Not retryable — the body is wrong or the id has moved on.
                raise DeviceRuntimeCallbackError(
                    (
                        f"device_runtime rejected callback with {resp.status_code}: "
                        f"{last_body or '<empty>'}"
                    ),
                    status_code=resp.status_code,
                    attempts=attempt,
                    last_body=last_body,
                )
            logger.warning(
                "device_runtime callback returned %d (attempt %d/%d)",
                resp.status_code,
                attempt,
                self._policy.attempts,
            )
            if attempt >= self._policy.attempts:
                break
            await asyncio.sleep(self._backoff_for(attempt))
        raise DeviceRuntimeCallbackError(
            (
                f"device_runtime callback failed after {self._policy.attempts} "
                f"attempts (last status={last_status})"
            ),
            status_code=last_status,
            attempts=self._policy.attempts,
            last_body=last_body,
        )

    def _backoff_for(self, attempt: int) -> float:
        """Exponential ladder capped at ``max_backoff_s``.

        attempt=1 → base, attempt=2 → base*2, attempt=3 → base*4, ...
        """
        delay = self._policy.base_backoff_s * (2 ** (attempt - 1))
        return min(delay, self._policy.max_backoff_s)
