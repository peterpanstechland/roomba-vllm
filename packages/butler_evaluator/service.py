"""Butler evaluator orchestration — the end-to-end "start → settle" glue.

One :class:`ButlerEvaluatorService` instance lives per gateway process; it
accepts :class:`IpcEvaluationStartRequest`s from
``POST /ipc/v1/evaluations/start`` and, for each one, runs a background
asyncio task that:

1. Grabs the latest frame from ``PerceptionHost.vlm_frame_source``.
2. Compresses to JPEG base64 under 150 KB.
3. Invokes the configured :class:`VlmAdapter` (stub by default in Phase 1).
4. POSTs a terminal :class:`EvaluationResultPayload` to the callback URL
   device_runtime embedded in the request.

The service is deliberately not a state machine in the pairing sense —
evaluations are independent; there's no shared "session" to coordinate.
Each in-flight job is an ``asyncio.Task`` in :attr:`_jobs` keyed by
``evaluation_id``; we cancel everything in :meth:`aclose`.

Failure semantics (one synthetic result per evaluation, no matter what):

- Frame capture timeout → ``CAMERA_UNAVAILABLE`` error, 503-ish.
- Keyframe encoding blew the size ladder → ``KEYFRAME_ENCODING_FAILED``.
- VLM adapter raised → ``VLM_FAILED`` with the repr of the exception.
- Callback POST failed terminally → we log and drop; device_runtime's
  watchdog will eventually publish a timeout event. We do *not* keep
  retrying outside the callback client — that's its job.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from PIL import Image

from perception.frame_source_adapter import CameraFrameSource

from butler_evaluator.device_runtime_client import (
    DeviceRuntimeCallbackClient,
    DeviceRuntimeCallbackError,
)
from butler_evaluator.keyframe import (
    EncodedKeyframe,
    KeyframeTooLarge,
    encode_jpeg_keyframe,
)
from butler_evaluator.schemas import (
    ErrorBody,
    EvaluationResultPayload,
    IpcEvaluationStartRequest,
    IpcStartAccepted,
    Keyframe,
    VlmMeta,
)
from butler_evaluator.vlm_adapter import VlmAdapter, VlmVerdict

logger = logging.getLogger(__name__)


JobOutcome = Literal["settled", "error", "cancelled"]


@dataclass(slots=True)
class _JobRecord:
    """In-process view of one evaluation we're running.

    Populated as the job progresses; terminal fields (``outcome``,
    ``settled_at``) are set when the background task completes. Kept even
    after completion for a short window so the IPC smoke tests + eventual
    ``/api/butler/evaluations/status`` route can introspect recent jobs
    without racing the task cleanup.
    """

    evaluation_id: str
    started_at_wall: float
    started_at_iso: str
    task: asyncio.Task[None] = field(repr=False)
    outcome: JobOutcome | None = None
    settled_at_iso: str | None = None
    verdict: str | None = None
    error_code: str | None = None


class EvaluatorOverloaded(RuntimeError):
    """Raised by :meth:`ButlerEvaluatorService.submit` when the per-device
    concurrency soft cap is exceeded. The gateway route catches this and
    maps it to ``HTTP 429 BUTLER_DEVICE_OVERLOADED`` so device_runtime can
    translate it to a MQTT ``OVERLOADED`` synthetic result.
    """


@dataclass(slots=True, frozen=True)
class _EvaluationTimings:
    """Internal latency accounting for one evaluation run."""

    capture_ms: int
    vlm_ms: int
    total_ms: int


class ButlerEvaluatorService:
    """Gateway-side owner of the evaluation flow.

    Wiring (see ``packages/gateway/butler_ipc.py``):

    1. Gateway constructs a :class:`DeviceRuntimeCallbackClient` and a
       :class:`VlmAdapter` (stub for Phase 1).
    2. Gateway constructs this service with the callback client, adapter,
       a frame-source provider (a zero-arg callable that returns the
       current :class:`CameraFrameSource` from ``PerceptionHost``), and
       settings.
    3. Route handler calls :meth:`submit` with a parsed
       :class:`IpcEvaluationStartRequest`.
    4. Gateway lifespan shutdown calls :meth:`aclose`.

    Not owning the frame source directly (instead taking a provider
    callable) lets us decouple construction order: the service can be
    instantiated before perception has started. The provider is called
    lazily inside each job, so if perception is not yet up we get a clean
    timeout + error rather than a crash.
    """

    def __init__(
        self,
        *,
        callback_client: DeviceRuntimeCallbackClient,
        vlm_adapter: VlmAdapter,
        frame_source_provider: Callable[[], CameraFrameSource | None],
        keyframe_grab_timeout_s: float = 5.0,
        max_concurrent: int = 4,
        target_max_edge: int = 640,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be >= 1")
        self._cb = callback_client
        self._vlm = vlm_adapter
        self._frames = frame_source_provider
        self._grab_timeout_s = keyframe_grab_timeout_s
        self._max_concurrent = max_concurrent
        self._target_max_edge = target_max_edge
        self._wall_clock = clock
        self._monotonic_clock = monotonic
        self._jobs: dict[str, _JobRecord] = {}
        self._lock = asyncio.Lock()
        self._closed = False

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def active_count(self) -> int:
        """Number of background jobs not yet terminal. Safe to read without
        the lock; the gateway uses it for ``/health`` snapshots."""
        return sum(1 for j in self._jobs.values() if j.outcome is None)

    async def aclose(self) -> None:
        """Cancel every in-flight evaluation and close the callback client.

        We *do* wait for the tasks to finish their cancellation —
        otherwise the callback client might close mid-POST and the task
        would resurface a confusing ``RuntimeError`` on the next event
        loop iteration. Phase 1 evaluations take <5s total so the wait is
        bounded.
        """
        if self._closed:
            return
        self._closed = True
        tasks: list[asyncio.Task[None]] = []
        async with self._lock:
            for record in self._jobs.values():
                if not record.task.done():
                    record.task.cancel()
                    tasks.append(record.task)
        for t in tasks:
            with _suppress_cancelled():
                await t
        await self._cb.aclose()

    async def submit(
        self,
        request: IpcEvaluationStartRequest,
    ) -> IpcStartAccepted:
        """Accept a start request; return the 202 body. Raises
        :class:`EvaluatorOverloaded` if the concurrency cap is already at
        the limit, :class:`RuntimeError` if the service is closed.

        Idempotency: repeated submit with the same ``evaluation_id`` while
        the original is still in-flight returns the original accept body
        (matches device_runtime's broker-redelivery story). After the
        original completes, a resubmit is treated as a new job — we don't
        keep a terminal-outcome cache here because device_runtime has
        already moved on.
        """
        if self._closed:
            raise RuntimeError("ButlerEvaluatorService: closed")
        async with self._lock:
            existing = self._jobs.get(request.evaluation_id)
            if existing is not None and existing.outcome is None:
                logger.info(
                    "butler-eval: duplicate submit for evaluation_id=%s; "
                    "attaching to existing job",
                    request.evaluation_id,
                )
                return IpcStartAccepted(
                    evaluation_id=request.evaluation_id,
                    started_at=existing.started_at_iso,
                )
            active = sum(1 for j in self._jobs.values() if j.outcome is None)
            if active >= self._max_concurrent:
                raise EvaluatorOverloaded(
                    f"{active} evaluations in flight "
                    f"(max_concurrent={self._max_concurrent})"
                )
            started_at_wall = self._wall_clock()
            started_at_iso = _iso_utc(started_at_wall)
            task = asyncio.create_task(
                self._run_evaluation(request, started_at_wall, started_at_iso),
                name=f"butler-eval-{request.evaluation_id}",
            )
            self._jobs[request.evaluation_id] = _JobRecord(
                evaluation_id=request.evaluation_id,
                started_at_wall=started_at_wall,
                started_at_iso=started_at_iso,
                task=task,
            )
        return IpcStartAccepted(
            evaluation_id=request.evaluation_id,
            started_at=started_at_iso,
        )

    def get_record(self, evaluation_id: str) -> _JobRecord | None:
        """Introspection hook for tests + the optional status route."""
        return self._jobs.get(evaluation_id)

    # ------------------------------------------------------------------
    # Internal: the job body
    # ------------------------------------------------------------------

    async def _run_evaluation(
        self,
        request: IpcEvaluationStartRequest,
        started_at_wall: float,
        started_at_iso: str,
    ) -> None:
        t_start = self._monotonic_clock()
        try:
            capture_result = await self._grab_keyframe()
        except _CaptureFailed as exc:
            await self._finalise_error(
                request=request,
                started_at_iso=started_at_iso,
                error_code=exc.code,
                error_message=exc.message,
                timings=_EvaluationTimings(
                    capture_ms=int((self._monotonic_clock() - t_start) * 1000),
                    vlm_ms=0,
                    total_ms=int((self._monotonic_clock() - t_start) * 1000),
                ),
            )
            return
        t_after_capture = self._monotonic_clock()

        try:
            verdict = await self._vlm.evaluate(
                image=capture_result.pil_image,
                task_description=request.task_description,
                success_criteria=request.success_criteria,
                location_hint=request.location_hint,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — the adapter boundary is intentionally broad
            await self._finalise_error(
                request=request,
                started_at_iso=started_at_iso,
                error_code="VLM_FAILED",
                error_message=f"vlm adapter raised {type(exc).__name__}: {exc}",
                timings=_EvaluationTimings(
                    capture_ms=int((t_after_capture - t_start) * 1000),
                    vlm_ms=0,
                    total_ms=int((self._monotonic_clock() - t_start) * 1000),
                ),
            )
            return
        t_after_vlm = self._monotonic_clock()

        payload = EvaluationResultPayload(
            evaluation_id=request.evaluation_id,
            verdict=verdict.verdict,
            reasoning=verdict.reasoning,
            key_frame=Keyframe(
                width=capture_result.encoded.width,
                height=capture_result.encoded.height,
                base64=capture_result.encoded.base64_data,
            ),
            vlm_meta=VlmMeta(
                model=verdict.model,
                latency_ms=verdict.latency_ms,
            ),
            started_at=started_at_iso,
            settled_at=_iso_utc(self._wall_clock()),
            error=None,
        )
        await self._finalise_payload(
            request=request,
            started_at_iso=started_at_iso,
            payload=payload,
            timings=_EvaluationTimings(
                capture_ms=int((t_after_capture - t_start) * 1000),
                vlm_ms=int((t_after_vlm - t_after_capture) * 1000),
                total_ms=int((self._monotonic_clock() - t_start) * 1000),
            ),
            verdict=verdict,
        )

    async def _grab_keyframe(self) -> "_CaptureResult":
        source = self._frames()
        if source is None:
            raise _CaptureFailed(
                code="CAMERA_UNAVAILABLE",
                message="perception host is not running; no frame source",
            )
        frame = await source.peek_latest(timeout_s=self._grab_timeout_s)
        if frame is None:
            raise _CaptureFailed(
                code="CAMERA_UNAVAILABLE",
                message=(
                    f"no frame produced within {self._grab_timeout_s:.1f}s; "
                    "camera may be disconnected"
                ),
            )
        try:
            encoded = encode_jpeg_keyframe(
                frame.image,
                target_max_edge=self._target_max_edge,
            )
        except KeyframeTooLarge as exc:
            raise _CaptureFailed(
                code="KEYFRAME_ENCODING_FAILED",
                message=str(exc),
            ) from exc
        except ValueError as exc:
            raise _CaptureFailed(
                code="KEYFRAME_ENCODING_FAILED",
                message=f"keyframe encode rejected input: {exc}",
            ) from exc
        return _CaptureResult(pil_image=frame.image, encoded=encoded)

    async def _finalise_payload(
        self,
        *,
        request: IpcEvaluationStartRequest,
        started_at_iso: str,
        payload: EvaluationResultPayload,
        timings: _EvaluationTimings,
        verdict: VlmVerdict,
    ) -> None:
        logger.info(
            "butler-eval settled: id=%s verdict=%s capture=%dms vlm=%dms total=%dms",
            request.evaluation_id,
            verdict.verdict,
            timings.capture_ms,
            timings.vlm_ms,
            timings.total_ms,
        )
        await self._send_callback(request=request, payload=payload)
        async with self._lock:
            record = self._jobs.get(request.evaluation_id)
            if record is not None:
                record.outcome = "settled"
                record.settled_at_iso = payload.settled_at
                record.verdict = verdict.verdict

    async def _finalise_error(
        self,
        *,
        request: IpcEvaluationStartRequest,
        started_at_iso: str,
        error_code: str,
        error_message: str,
        timings: _EvaluationTimings,
    ) -> None:
        logger.warning(
            "butler-eval failed: id=%s code=%s capture=%dms total=%dms (%s)",
            request.evaluation_id,
            error_code,
            timings.capture_ms,
            timings.total_ms,
            error_message,
        )
        payload = EvaluationResultPayload(
            evaluation_id=request.evaluation_id,
            verdict=None,
            reasoning=None,
            key_frame=None,
            vlm_meta=None,
            started_at=started_at_iso,
            settled_at=_iso_utc(self._wall_clock()),
            error=ErrorBody(
                code=error_code,
                message=error_message,
                source="roomba_vllm",
            ),
        )
        await self._send_callback(request=request, payload=payload)
        async with self._lock:
            record = self._jobs.get(request.evaluation_id)
            if record is not None:
                record.outcome = "error"
                record.settled_at_iso = payload.settled_at
                record.error_code = error_code

    async def _send_callback(
        self,
        *,
        request: IpcEvaluationStartRequest,
        payload: EvaluationResultPayload,
    ) -> None:
        try:
            await self._cb.post_result(
                url=request.result_callback_url,
                payload=payload,
            )
        except DeviceRuntimeCallbackError as exc:
            logger.warning(
                "butler-eval: callback POST failed for id=%s after %d attempt(s) "
                "(status=%s body=%r)",
                request.evaluation_id,
                exc.attempts,
                exc.status_code,
                exc.last_body,
            )


@dataclass(slots=True, frozen=True)
class _CaptureResult:
    pil_image: Image.Image
    encoded: EncodedKeyframe


class _CaptureFailed(Exception):
    """Internal error code carrier for failed frame grab / encode."""

    def __init__(self, *, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _iso_utc(epoch_s: float) -> str:
    """Render a wall-clock timestamp as ISO-8601 UTC with millisecond precision.

    Matches the device_runtime side's formatter so round-trips don't drop
    precision (``datetime.isoformat`` with ``timespec='milliseconds'``).
    """
    return (
        datetime.fromtimestamp(epoch_s, tz=UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


class _suppress_cancelled:
    """Context-manager equivalent of ``contextlib.suppress(CancelledError)``
    that keeps mypy / ruff happy about awaits inside the with block."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type, exc, tb) -> bool:  # type: ignore[no-untyped-def]
        return exc_type is not None and issubclass(exc_type, asyncio.CancelledError)
