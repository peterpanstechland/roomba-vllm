"""Env-driven configuration for butler task evaluation.

All knobs live under the ``BUTLER_EVAL_`` prefix so they don't collide with
pairing (``PAIRING_``), perception (``PERCEPTION_``), vision (``VISION_``),
or agent (``AGENT_``) settings.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ButlerEvaluatorSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BUTLER_EVAL_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    enabled: bool = True
    """If False, ``POST /ipc/v1/evaluations/start`` returns 503 and the
    host's start/stop hooks are no-ops. Lets operators ship the package
    without accepting evaluation cmds from device_runtime."""

    device_runtime_url: str = "http://127.0.0.1:18080"
    """Base URL of device_runtime's IPC server. We POST result/progress
    callbacks here at the paths ``device_runtime`` embeds in the start
    request, so this only matters for loopback sanity + shared defaults."""

    callback_timeout_s: float = 5.0
    """Per-request httpx timeout for callback POSTs. Loopback IPC — tight."""

    callback_retry_attempts: int = 3
    """Total attempts (including the first) for the result callback. We only
    retry on connect/5xx/timeout — never on 4xx (device_runtime told us the
    body was wrong and won't accept a retry)."""

    callback_retry_backoff_s: float = 0.5
    """Base backoff between retries. Actual delay = ``base * 2**(attempt-1)``,
    capped to ``callback_retry_max_backoff_s``."""

    callback_retry_max_backoff_s: float = 4.0
    """Upper bound for exponential backoff between callback retries."""

    keyframe_grab_timeout_s: float = 5.0
    """How long :meth:`ButlerEvaluatorService._grab_keyframe` waits for the
    first frame from ``PerceptionHost.vlm_frame_source``. On a running
    perception host it always completes in <100ms; timeout only hits when
    perception is down or just started."""

    max_concurrent_evaluations: int = Field(default=4, ge=1, le=32)
    """Hard cap on in-flight evaluations. Above this, ``/ipc/v1/evaluations/start``
    returns 429 and device_runtime translates that to a MQTT OVERLOADED event."""

    vlm_adapter: Literal["stub", "openai"] = "stub"
    """Phase 1 default is ``stub`` (deterministic verdict, no VLM call). Flip
    to ``openai`` once ``packages/butler_evaluator/vlm_adapter.py`` gets a
    real adapter wired to :class:`vlm_client.VLMService`."""

    stub_verdict: Literal["complete", "partial", "incomplete", "unknown"] = "incomplete"
    """Verdict the ``stub`` adapter always returns. ``incomplete`` matches the
    "keep chores uncompleted until a real VLM verifies them" fail-safe
    default per INTEGRATION-BUTLER-EVALUATION.md §6.3."""

    stub_confidence: float = Field(default=0.35, ge=0.0, le=1.0)
    """Confidence the ``stub`` adapter reports."""

    stub_latency_ms: int = Field(default=0, ge=0)
    """Optional fake ``vlm_latency_ms`` for stub adapter (lets us unit-test
    that latency is surfaced without a real model)."""

    @field_validator("device_runtime_url")
    @classmethod
    def _strip_trailing_slash(cls, v: str) -> str:
        return v.rstrip("/") if v else v
