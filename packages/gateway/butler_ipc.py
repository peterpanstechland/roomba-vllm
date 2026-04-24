"""Gateway surface for the butler evaluation IPC.

One route: ``POST /ipc/v1/evaluations/start`` — loopback-only, accepts a
start request from device_runtime, returns ``202``. All the actual work
(frame grab, VLM, callback) happens asynchronously inside
:class:`butler_evaluator.ButlerEvaluatorService`.

Security posture: the IPC prefix is intentionally distinct from the
operator-facing ``/api/*`` surface. The loopback guard (``_require_loopback``)
rejects any non-127.0.0.1 / non-::1 client so a misconfigured reverse proxy
can't accidentally expose the control plane. Deliberate LAN-side access to
``/ipc/v1/*`` is not a supported configuration; operators who need that
should ssh-tunnel the loopback port.
"""

from __future__ import annotations

import ipaddress
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import ValidationError

from butler_evaluator import (
    ButlerEvaluatorService,
    ButlerEvaluatorSettings,
    DeviceRuntimeCallbackClient,
    EvaluatorOverloaded,
    IpcEvaluationStartRequest,
    IpcStartAccepted,
    StubVlmAdapter,
    VlmAdapter,
)
from perception import PerceptionHost

logger = logging.getLogger(__name__)

router = APIRouter()


class ButlerEvaluatorHost:
    """Owns the single :class:`ButlerEvaluatorService` instance.

    Wiring order (``main.py`` lifespan):

    1. Instantiate :class:`DeviceRuntimeCallbackClient` with timeout +
       retry knobs from :class:`ButlerEvaluatorSettings`.
    2. Instantiate a :class:`VlmAdapter` (stub in Phase 1, selectable via
       ``BUTLER_EVAL_VLM_ADAPTER``).
    3. Instantiate :class:`ButlerEvaluatorService` over the client +
       adapter + a frame-source provider that returns
       ``PerceptionHost.vlm_frame_source`` when perception is up.
    4. Inject the host into ``router`` via :func:`init_host`.

    Shutdown is symmetric: call :meth:`stop` from lifespan cleanup to
    cancel running jobs and close the httpx pool. Safe to call even if
    :meth:`start` was a no-op (``BUTLER_EVAL_ENABLED=false``).
    """

    def __init__(
        self,
        *,
        settings: ButlerEvaluatorSettings,
        perception: PerceptionHost,
        vlm_adapter: VlmAdapter | None = None,
    ) -> None:
        self._settings = settings
        self._perception = perception
        self._callback_client = DeviceRuntimeCallbackClient(
            timeout_s=settings.callback_timeout_s,
            retry_attempts=settings.callback_retry_attempts,
            retry_backoff_s=settings.callback_retry_backoff_s,
            retry_max_backoff_s=settings.callback_retry_max_backoff_s,
        )
        self._adapter: VlmAdapter = vlm_adapter or self._build_default_adapter(settings)
        self._service = ButlerEvaluatorService(
            callback_client=self._callback_client,
            vlm_adapter=self._adapter,
            frame_source_provider=self._provide_frame_source,
            keyframe_grab_timeout_s=settings.keyframe_grab_timeout_s,
            max_concurrent=settings.max_concurrent_evaluations,
        )
        self._started = False

    @staticmethod
    def _build_default_adapter(settings: ButlerEvaluatorSettings) -> VlmAdapter:
        if settings.vlm_adapter == "stub":
            return StubVlmAdapter(
                verdict=settings.stub_verdict,
                latency_ms=settings.stub_latency_ms,
            )
        # Placeholder for Phase 2 — a real OpenAI-compat adapter (wired to
        # ``vlm_client.VLMService``) lands in a separate PR. Falling back to
        # stub with a loud warning is friendlier than crashing on boot.
        logger.warning(
            "BUTLER_EVAL_VLM_ADAPTER=%r not yet implemented; falling back to stub",
            settings.vlm_adapter,
        )
        return StubVlmAdapter(
            verdict=settings.stub_verdict,
            latency_ms=settings.stub_latency_ms,
        )

    @property
    def settings(self) -> ButlerEvaluatorSettings:
        return self._settings

    @property
    def service(self) -> ButlerEvaluatorService:
        return self._service

    def _provide_frame_source(self):
        """Lazy accessor — perception may not be started yet at construction."""
        if not self._perception.started:
            return None
        try:
            return self._perception.vlm_frame_source
        except RuntimeError:
            return None

    async def start(self) -> None:
        if not self._settings.enabled:
            logger.info("butler evaluator disabled (BUTLER_EVAL_ENABLED=false)")
            return
        self._started = True
        logger.info(
            "butler evaluator started (vlm_adapter=%s max_concurrent=%d)",
            self._settings.vlm_adapter,
            self._settings.max_concurrent_evaluations,
        )

    async def stop(self) -> None:
        await self._service.aclose()


_host: ButlerEvaluatorHost | None = None


def init_host(
    settings: ButlerEvaluatorSettings,
    *,
    perception: PerceptionHost,
    vlm_adapter: VlmAdapter | None = None,
) -> ButlerEvaluatorHost:
    global _host
    if _host is None:
        _host = ButlerEvaluatorHost(
            settings=settings,
            perception=perception,
            vlm_adapter=vlm_adapter,
        )
    return _host


def host() -> ButlerEvaluatorHost:
    if _host is None:
        raise RuntimeError(
            "ButlerEvaluatorHost not initialized; call init_host() in lifespan"
        )
    return _host


# ----------------------------------------------------------------------
# Loopback guard
# ----------------------------------------------------------------------


_LOOPBACK_NAMES = frozenset({"localhost", "ip6-localhost"})


def _require_loopback(request: Request) -> None:
    """Reject non-loopback callers with 403.

    device_runtime runs on the same Jetson; there is no legitimate external
    caller for ``/ipc/v1/*``. Rejecting at the route level defends against a
    misconfigured reverse proxy that forwards external traffic to the
    gateway.
    """
    client = request.client
    if client is None:
        # TestClient in some paths sends no ``client`` — treat as loopback
        # so in-process tests don't need to fake a remote addr.
        return
    host_str = client.host
    if host_str in _LOOPBACK_NAMES:
        return
    try:
        addr = ipaddress.ip_address(host_str)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"/ipc/v1 rejects non-loopback caller (unparseable host {host_str!r})",
        ) from exc
    if not addr.is_loopback:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"/ipc/v1 is loopback-only; caller={host_str}",
        )


# ----------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------


@router.post(
    "/ipc/v1/evaluations/start",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(_require_loopback)],
)
async def start_evaluation(request: Request) -> dict:
    """Accept an evaluation start request from device_runtime.

    Response codes:

    - ``202 Accepted`` — the job is running, result will POST back to
      ``result_callback_url`` later.
    - ``422 Unprocessable Entity`` — request body failed validation. Body
      is FastAPI's default validation error (array of field errors).
    - ``429 Too Many Requests`` — concurrency soft cap exceeded. Body is
      ``{"code": "BUTLER_DEVICE_OVERLOADED", "detail": "..."}``.
    - ``503 Service Unavailable`` — evaluator disabled via
      ``BUTLER_EVAL_ENABLED=false``. Body carries the same code so
      device_runtime can translate it to the MQTT error topic.
    - ``403 Forbidden`` — caller is not loopback (see ``_require_loopback``).

    We read the body manually (``await request.json()``) rather than via
    a Pydantic body binding so the 422 response stays consistent with the
    shared error envelope and so we have the raw bytes on hand for debug
    logging when validation fails.
    """
    h = host()
    if not h.settings.enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "BUTLER_EVALUATION_DISABLED",
                "message": "butler evaluator is disabled on this edge",
            },
        )
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_JSON", "message": str(exc)},
        ) from exc

    try:
        parsed = IpcEvaluationStartRequest.model_validate(body)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "INVALID_REQUEST", "errors": exc.errors()},
        ) from exc

    try:
        accepted: IpcStartAccepted = await h.service.submit(parsed)
    except EvaluatorOverloaded as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "BUTLER_DEVICE_OVERLOADED", "message": str(exc)},
        ) from exc

    return accepted.model_dump(mode="json")


@router.get("/ipc/v1/evaluations/status", dependencies=[Depends(_require_loopback)])
async def evaluator_status() -> dict:
    """Debug-only snapshot: active count + recent job IDs.

    Useful when smoking the pipeline ("is device_runtime's start actually
    arriving?"). Not part of the formal contract in
    INTEGRATION-BUTLER-EVALUATION.md; device_runtime should not depend on
    this for anything observable on the MQTT side.
    """
    h = host()
    svc = h.service
    return {
        "enabled": h.settings.enabled,
        "vlm_adapter": h.settings.vlm_adapter,
        "active_count": svc.active_count,
        "max_concurrent": h.settings.max_concurrent_evaluations,
    }
