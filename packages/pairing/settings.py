"""Env-driven configuration for QR pairing.

All knobs are optional — defaults are tuned for the production Jetson
(device_runtime IPC on ``127.0.0.1:18080``, 5fps QR decode, 5-minute sessions
matched to Frostoria's pair-code TTL).
"""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class PairingSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PAIRING_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    enabled: bool = True
    """If False, ``POST /api/pair/start`` returns 503 and no camera consumer
    is attached. Lets operators disable the feature without removing the
    package (e.g. on headless CI Jetsons)."""

    device_runtime_url: str = "http://127.0.0.1:18080"
    """Base URL of the Frostoria edge runtime's IPC server. The gateway POSTs
    ``/v1/enroll-from-qr`` and polls ``/v1/enroll-status/{jobId}`` here."""

    device_runtime_timeout_s: float = 10.0
    """Per-request httpx timeout. Short — IPC is loopback, anything slower
    than a few seconds means something is wrong."""

    decode_fps: float = 5.0
    """How often the frame consumer wakes to run cv2.QRCodeDetector. The
    camera pumps at 15-30fps; 5fps is plenty for "user is holding a phone
    steady in front of the camera" and keeps CPU budget headroom for
    the concurrent WebRTC + VLM paths."""

    session_timeout_s: float = 300.0
    """Wall-clock seconds before an active pairing session auto-expires back
    to ``idle``. Aligned with Frostoria's pair-code TTL (5 min) so QR codes
    can't outlive their session."""

    enroll_poll_interval_s: float = 0.8
    """Delay between ``GET /v1/enroll-status/{jobId}`` polls once we're in
    the ``enrolling`` state."""

    enroll_poll_timeout_s: float = 45.0
    """How long we're willing to wait for device_runtime to report a
    terminal state before giving up with ``ENROLL_TIMEOUT``. The backend
    enroll call is usually <2s; 45s is headroom for backend stalls."""
