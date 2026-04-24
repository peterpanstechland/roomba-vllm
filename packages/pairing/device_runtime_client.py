"""HTTP client for the Frostoria edge runtime's pairing IPC.

The device_runtime exposes two endpoints on ``127.0.0.1:18080`` (see
``ansible-infra/playbooks/roomba_edge/PAIRING-QR.md``):

- ``POST /v1/enroll-from-qr``      — start an enrollment job
- ``GET  /v1/enroll-status/{id}``  — poll the job

This module is the thin, typed wrapper the gateway + service layer use to
talk to those endpoints. It does not own any polling loop or state machine —
that's :class:`PairingService`.

All responses are parsed as ``dict[str, Any]`` (we don't share the
device_runtime pydantic models across repos); we only surface the subset of
fields the gateway / UI care about plus a ``raw`` escape hatch for debugging.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal

import httpx

logger = logging.getLogger(__name__)

EnrollJobState = Literal["pending", "running", "success", "failed"]


@dataclass(slots=True, frozen=True)
class DeviceRuntimeSubmitResult:
    """Outcome of ``POST /v1/enroll-from-qr``.

    ``accepted=True`` — 202, a fresh job was created. ``job_id`` is the handle.
    ``accepted=False`` — 409 collision; another enrollment is already in
    flight. We still hand back its ``job_id`` so the UI can observe the
    existing job rather than error out.
    """

    accepted: bool
    job_id: str
    status_url: str | None = None


@dataclass(slots=True, frozen=True)
class EnrollSnapshot:
    """Parsed ``GET /v1/enroll-status/{id}`` response.

    ``result`` and ``error`` are the raw dicts device_runtime returns (already
    secret-scrubbed server-side). The service layer forwards them to the UI
    after translating the error code into the shared ``PairingErrorCode``
    namespace."""

    state: EnrollJobState
    job_id: str
    started_at: float | None
    finished_at: float | None
    result: dict[str, Any] | None
    error: dict[str, Any] | None
    raw: dict[str, Any]


class DeviceRuntimeClient:
    """Reusable AsyncClient against ``http://127.0.0.1:18080``.

    Call ``aclose()`` in shutdown — httpx keeps a connection pool open."""

    def __init__(self, *, base_url: str, timeout_s: float) -> None:
        self._client = httpx.AsyncClient(base_url=base_url, timeout=timeout_s)
        self._base_url = base_url

    @property
    def base_url(self) -> str:
        return self._base_url

    async def aclose(self) -> None:
        await self._client.aclose()

    async def submit_enroll(
        self,
        *,
        code: str,
        url: str | None,
        device_nickname: str | None,
    ) -> DeviceRuntimeSubmitResult:
        """Kick off an enrollment job on device_runtime.

        Semantics per PAIRING-QR.md §2.1 / device_runtime's health IPC:

        - 202: fresh job, ``accepted=True``
        - 409 ``enroll_in_progress``: return ``accepted=False`` with the
          existing ``jobId`` so the caller can poll it.
        - other non-2xx: raise ``httpx.HTTPStatusError``.
        """
        body: dict[str, Any] = {"code": code}
        if url:
            body["url"] = url
        if device_nickname:
            body["deviceNickname"] = device_nickname
        resp = await self._client.post("/v1/enroll-from-qr", json=body)
        if resp.status_code == httpx.codes.ACCEPTED:
            data = resp.json()
            return DeviceRuntimeSubmitResult(
                accepted=True,
                job_id=str(data["jobId"]),
                status_url=data.get("statusUrl"),
            )
        if resp.status_code == httpx.codes.CONFLICT:
            data = resp.json()
            return DeviceRuntimeSubmitResult(
                accepted=False,
                job_id=str(data.get("jobId", "")),
                status_url=data.get("statusUrl"),
            )
        resp.raise_for_status()
        raise RuntimeError(
            f"device_runtime: unexpected status {resp.status_code} from /v1/enroll-from-qr"
        )

    async def get_status(self, job_id: str) -> EnrollSnapshot:
        """Fetch the latest snapshot for ``job_id``. Raises on 404."""
        resp = await self._client.get(f"/v1/enroll-status/{job_id}")
        resp.raise_for_status()
        data = resp.json()
        state = data.get("state")
        if state not in ("pending", "running", "success", "failed"):
            raise RuntimeError(
                f"device_runtime: unknown state {state!r} in /v1/enroll-status/{job_id}"
            )
        return EnrollSnapshot(
            state=state,
            job_id=str(data.get("jobId", job_id)),
            started_at=_maybe_float(data.get("startedAt")),
            finished_at=_maybe_float(data.get("finishedAt")),
            result=data.get("result"),
            error=data.get("error"),
            raw=data,
        )


def _maybe_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
