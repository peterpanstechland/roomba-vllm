"""Pairing session state machine — the orchestration layer.

The gateway router is a thin passthrough over this class: route handlers
call :meth:`start_session` / :meth:`stop_session` / :meth:`status` and
subscribe to the event stream; everything else — decode callbacks,
device_runtime IPC, self-expiry, logging — lives here.

State transitions form a linear graph::

    idle → scanning → enrolling → (success | failed) → idle

- ``idle → scanning``     operator clicked the pair button (or curl).
- ``scanning → enrolling`` decoder produced a well-formed QR; enrollment
                            is submitted to device_runtime.
- ``enrolling → success`` device_runtime's job store reported ``success``.
- ``enrolling → failed``  device_runtime's job store reported ``failed``,
                            or the submit HTTP call raised.
- ``scanning → failed``   decoder produced a payload that failed validation
                            (JSON / version / expiry / missing fields).
- ``* → idle``            wall-clock session timeout, operator cancel, or
                            service shutdown.

Two background tasks may be alive at any point:

- The decode worker (owned by :class:`PairingFrameConsumer`) — attached for
  the lifetime of the service.
- The poll task — spawned when we enter ``enrolling``, cancelled on any
  transition out of it.

Every state change goes through :meth:`_transition`, which holds ``_lock``
while updating local state and emitting the new status snapshot onto the
event queue. That's the single place where the wire-visible state flips.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from shared.schemas.pairing import (
    PairingError,
    PairingErrorCode,
    PairingEvent,
    PairingLog,
    PairingState,
    PairingStatus,
    PairingSuccess,
)

from pairing.device_runtime_client import (
    DeviceRuntimeClient,
    EnrollJobState,
    EnrollSnapshot,
)
from pairing.frame_consumer import PairingFrameConsumer
from pairing.payload import PairingPayloadError, QrPayload, parse_qr_payload
from pairing.qr_decoder import QrDetection
from pairing.settings import PairingSettings

logger = logging.getLogger(__name__)

_DEVICE_RUNTIME_ERROR_MAP: dict[str, PairingErrorCode] = {
    "BASE_URL_UNKNOWN": "BASE_URL_UNKNOWN",
    "FINGERPRINT_UNKNOWN": "FINGERPRINT_UNKNOWN",
    "ENROLL_REJECTED": "ENROLL_REJECTED",
    "CONFIG_WRITE_FAILED": "CONFIG_WRITE_FAILED",
    "CONFIG_INVALID": "CONFIG_INVALID",
    "UNEXPECTED_ERROR": "UNEXPECTED_ERROR",
}


class PairingService:
    """Single-session pairing orchestrator.

    Holds the state machine, owns the background tasks, and exposes an
    event stream for the gateway router to forward to WebSocket clients.

    Thread-safety: all public coroutines acquire ``_lock`` internally;
    callers don't need to synchronise between start/stop/status.
    """

    def __init__(
        self,
        *,
        settings: PairingSettings,
        frame_consumer: PairingFrameConsumer,
        device_runtime: DeviceRuntimeClient,
    ) -> None:
        self._settings = settings
        self._frame_consumer = frame_consumer
        self._device_runtime = device_runtime

        self._lock = asyncio.Lock()
        self._state: PairingState = "idle"
        self._session_id: str | None = None
        self._started_at: float | None = None
        self._expires_at: float | None = None
        self._job_id: str | None = None
        self._error: PairingError | None = None
        self._result: PairingSuccess | None = None

        self._expiry_task: asyncio.Task[None] | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._subscribers: set[asyncio.Queue[PairingEvent]] = set()

    @property
    def settings(self) -> PairingSettings:
        return self._settings

    async def aclose(self) -> None:
        """Shut down the service: cancel session, stop frame consumer, close IPC."""
        async with self._lock:
            await self._reset_to_idle_locked(reason=None)
        await self._frame_consumer.aclose()
        await self._device_runtime.aclose()

    def snapshot(self) -> PairingStatus:
        """Current status; safe to call without awaiting the lock.

        Fields are read atomically-enough for the wire: any mid-transition
        observer gets a self-consistent snapshot because :meth:`_transition`
        assigns them in one critical section.
        """
        return PairingStatus(
            state=self._state,
            session_id=self._session_id,
            started_at=self._started_at,
            expires_at=self._expires_at,
            job_id=self._job_id,
            error=self._error,
            result=self._result,
        )

    # ------------------------------------------------------------------
    # Public API: the gateway router calls these three.
    # ------------------------------------------------------------------

    async def start_session(self) -> PairingStatus:
        """Enter ``scanning``. No-op-ish if a session is already active: we
        surface the current status so the UI can reconcile.

        Raises :class:`RuntimeError` if :attr:`PairingSettings.enabled` is False.
        """
        if not self._settings.enabled:
            raise RuntimeError("pairing disabled via PAIRING_ENABLED=false")
        async with self._lock:
            if self._state != "idle":
                return self.snapshot()
            session_id = uuid.uuid4().hex
            now = time.time()
            await self._transition_locked(
                state="scanning",
                session_id=session_id,
                started_at=now,
                expires_at=now + self._settings.session_timeout_s,
                job_id=None,
                error=None,
                result=None,
            )
            self._frame_consumer.enable()
            self._expiry_task = asyncio.create_task(
                self._watch_expiry(session_id),
                name=f"pairing-expiry-{session_id}",
            )
            await self._emit_log("等待摄像头对准二维码…", level="info")
            return self.snapshot()

    async def stop_session(self, *, reason: str = "operator cancel") -> PairingStatus:
        """Exit any active session back to ``idle``. Idempotent."""
        async with self._lock:
            if self._state == "idle":
                return self.snapshot()
            await self._reset_to_idle_locked(reason=reason)
            return self.snapshot()

    async def subscribe(self) -> asyncio.Queue[PairingEvent]:
        """Register a new WebSocket-style subscriber. The caller is
        responsible for invoking :meth:`unsubscribe` in its finally block."""
        q: asyncio.Queue[PairingEvent] = asyncio.Queue(maxsize=32)
        async with self._lock:
            self._subscribers.add(q)
            initial = self.snapshot()
        try:
            q.put_nowait(initial)
        except asyncio.QueueFull:  # pragma: no cover — only 1 item on a 32-slot queue
            pass
        return q

    async def unsubscribe(self, q: asyncio.Queue[PairingEvent]) -> None:
        async with self._lock:
            self._subscribers.discard(q)

    async def stream(self) -> AsyncIterator[PairingEvent]:
        """Convenience helper for in-process consumers (not the WS handler).

        Yields an initial status + every subsequent event until caller breaks.
        """
        q = await self.subscribe()
        try:
            while True:
                yield await q.get()
        finally:
            await self.unsubscribe(q)

    # ------------------------------------------------------------------
    # Frame-consumer callback: decoder hands us a successful detection.
    # ------------------------------------------------------------------

    async def on_qr_detected(self, detection: QrDetection) -> None:
        async with self._lock:
            if self._state != "scanning":
                return
            try:
                payload = parse_qr_payload(detection.data)
            except PairingPayloadError as exc:
                await self._fail_locked(
                    code=exc.code,
                    message=exc.message,
                    # Stay in failed until operator cancels or session expires;
                    # don't auto-revert so they can read the message.
                )
                self._frame_consumer.disable()
                return
            await self._on_valid_qr_locked(payload)

    # ------------------------------------------------------------------
    # Internal transitions / helpers.
    # ------------------------------------------------------------------

    async def _on_valid_qr_locked(self, payload: QrPayload) -> None:
        """Callers must hold ``_lock``. Submits enrollment and arms the poll."""
        await self._emit_log(
            f"已识别配对码（{payload.url}），正在提交给 device_runtime…",
            level="info",
        )
        self._frame_consumer.disable()
        try:
            submit = await self._device_runtime.submit_enroll(
                code=payload.code,
                url=payload.url,
                device_nickname=payload.fp_hint,
            )
        except Exception as exc:  # noqa: BLE001 — any httpx/OS error turns into IPC failure
            logger.warning("pairing: device_runtime unreachable", exc_info=True)
            await self._fail_locked(
                code="DEVICE_RUNTIME_UNREACHABLE",
                message=f"device_runtime 无响应: {exc}",
            )
            return
        if not submit.accepted:
            # 409: another enroll is in flight. Attach to its job rather
            # than erroring — it's usually a stale session cleaning up.
            await self._emit_log(
                "检测到已有 enroll 任务在进行，附加到现有 jobId…",
                level="warn",
            )
        await self._transition_locked(
            state="enrolling",
            session_id=self._session_id,
            started_at=self._started_at,
            expires_at=self._expires_at,
            job_id=submit.job_id,
            error=None,
            result=None,
        )
        self._poll_task = asyncio.create_task(
            self._poll_enroll_job(submit.job_id, self._session_id),
            name=f"pairing-poll-{submit.job_id}",
        )

    async def _poll_enroll_job(self, job_id: str, session_id: str | None) -> None:
        """Poll ``/v1/enroll-status/{job_id}`` until terminal or timeout.

        Runs as a standalone task. We acquire ``_lock`` only while applying
        each transition so the HTTP request itself doesn't hold the lock.
        """
        deadline = time.monotonic() + self._settings.enroll_poll_timeout_s
        interval = self._settings.enroll_poll_interval_s
        try:
            while True:
                try:
                    snapshot = await self._device_runtime.get_status(job_id)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("pairing: status poll raised", exc_info=True)
                    async with self._lock:
                        if self._should_skip_poll_update(session_id, job_id):
                            return
                        await self._fail_locked(
                            code="DEVICE_RUNTIME_UNREACHABLE",
                            message=f"status 轮询失败: {exc}",
                        )
                    return

                async with self._lock:
                    if self._should_skip_poll_update(session_id, job_id):
                        return
                    done = await self._apply_snapshot_locked(snapshot)
                if done:
                    return
                if time.monotonic() >= deadline:
                    async with self._lock:
                        if self._should_skip_poll_update(session_id, job_id):
                            return
                        await self._fail_locked(
                            code="ENROLL_TIMEOUT",
                            message=(
                                "device_runtime 在 "
                                f"{int(self._settings.enroll_poll_timeout_s)}s 内没有返回最终结果"
                            ),
                        )
                    return
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            raise

    def _should_skip_poll_update(
        self, session_id: str | None, job_id: str
    ) -> bool:
        """True if the session/job we're polling for is no longer active."""
        if self._state in ("idle", "success", "failed"):
            return True
        if self._session_id != session_id:
            return True
        if self._job_id != job_id:
            return True
        return False

    async def _apply_snapshot_locked(self, snap: EnrollSnapshot) -> bool:
        """Apply a poll result to the state machine. Returns True if terminal.

        Callers must hold ``_lock``.
        """
        state: EnrollJobState = snap.state
        if state in ("pending", "running"):
            return False
        if state == "success":
            result = _build_success(snap)
            await self._transition_locked(
                state="success",
                session_id=self._session_id,
                started_at=self._started_at,
                expires_at=self._expires_at,
                job_id=snap.job_id,
                error=None,
                result=result,
            )
            await self._emit_log(
                "配对成功，device_runtime 即将重启加载新凭证…",
                level="info",
            )
            return True
        code, message = _extract_error(snap)
        await self._fail_locked(code=code, message=message)
        return True

    async def _fail_locked(self, *, code: PairingErrorCode, message: str) -> None:
        """Transition into ``failed``. Caller holds ``_lock``."""
        err = PairingError(code=code, message=message)
        await self._transition_locked(
            state="failed",
            session_id=self._session_id,
            started_at=self._started_at,
            expires_at=self._expires_at,
            job_id=self._job_id,
            error=err,
            result=None,
        )
        await self._emit_log(f"配对失败: {message}", level="error")

    async def _reset_to_idle_locked(self, *, reason: str | None) -> None:
        """Cancel tasks + disable consumer + zero state. Caller holds ``_lock``."""
        if self._expiry_task is not None:
            self._expiry_task.cancel()
            self._expiry_task = None
        if self._poll_task is not None:
            self._poll_task.cancel()
            self._poll_task = None
        self._frame_consumer.disable()
        if reason is not None and self._state != "idle":
            await self._emit_log(f"会话结束: {reason}", level="info")
        await self._transition_locked(
            state="idle",
            session_id=None,
            started_at=None,
            expires_at=None,
            job_id=None,
            error=None,
            result=None,
        )

    async def _transition_locked(
        self,
        *,
        state: PairingState,
        session_id: str | None,
        started_at: float | None,
        expires_at: float | None,
        job_id: str | None,
        error: PairingError | None,
        result: PairingSuccess | None,
    ) -> None:
        """Single critical section that flips the wire-visible state."""
        self._state = state
        self._session_id = session_id
        self._started_at = started_at
        self._expires_at = expires_at
        self._job_id = job_id
        self._error = error
        self._result = result
        await self._broadcast_locked(self.snapshot())

    async def _emit_log(self, message: str, *, level: str = "info") -> None:
        level_literal: Any = level if level in ("info", "warn", "error") else "info"
        log = PairingLog(ts=time.time(), level=level_literal, message=message)
        await self._broadcast_locked(log)

    async def _broadcast_locked(self, event: PairingEvent) -> None:
        """Fan out to every subscriber. Full queues → drop (status is eventual)."""
        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                logger.warning("pairing: subscriber queue full; dropping event")

    async def _watch_expiry(self, session_id: str) -> None:
        """Auto-cancel the session when the wall-clock expiry hits."""
        try:
            await asyncio.sleep(self._settings.session_timeout_s)
        except asyncio.CancelledError:
            raise
        async with self._lock:
            if self._session_id != session_id:
                return
            if self._state in ("idle", "success"):
                return
            await self._fail_locked(
                code="SESSION_EXPIRED",
                message=(
                    "配对窗口超时 "
                    f"({int(self._settings.session_timeout_s)}s)，请重新开始"
                ),
            )


def _build_success(snap: EnrollSnapshot) -> PairingSuccess:
    """Extract the non-secret fields from device_runtime's success envelope."""
    result = snap.result or {}
    return PairingSuccess(
        device_id=str(result.get("deviceId", "")),
        family_id=str(result.get("familyId", "")),
        mqtt_broker_url=_opt_str(result.get("mqttBrokerUrl")),
        mqtt_client_id=_opt_str(result.get("mqttClientId")),
        restart_scheduled=bool(result.get("restartScheduled", True)),
    )


def _extract_error(snap: EnrollSnapshot) -> tuple[PairingErrorCode, str]:
    """Map a ``state=failed`` snapshot to a pairing error.

    device_runtime's ``EnrollFlowError.code`` → :class:`PairingErrorCode`
    when recognised, else fall back to ``DEVICE_RUNTIME_REJECTED`` so the
    UI can still branch sensibly.
    """
    err = snap.error or {}
    code_raw = str(err.get("code", ""))
    mapped = _DEVICE_RUNTIME_ERROR_MAP.get(code_raw, "DEVICE_RUNTIME_REJECTED")
    message = str(err.get("message") or f"device_runtime reported {code_raw or 'unknown error'}")
    return mapped, message


def _opt_str(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s or None
