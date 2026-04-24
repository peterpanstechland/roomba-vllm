"""QR-code pairing: camera-side scanner + IPC client to device_runtime.

Why a package (not inline in gateway): three conceptually independent pieces
must coexist — a camera frame consumer, a QR decoder, and an HTTP client
against the Frostoria edge runtime. Keeping them together behind
``PairingService`` means gateway wiring is just ``service.start()`` /
``service.stop()``, and tests can mock the device_runtime client without
pulling fastapi / perception / opencv into the test harness.

The only public surface consumers outside this package should touch:

- :class:`PairingService` — state machine + orchestration
- :class:`PairingSettings` — env-driven configuration
- :class:`PairingFrameConsumer` — the 3rd ``PerceptionHost._dispatch`` target
- :func:`parse_qr_payload` / :class:`QrPayload` — for unit tests only
"""

from pairing.device_runtime_client import (
    DeviceRuntimeClient,
    DeviceRuntimeSubmitResult,
    EnrollSnapshot,
)
from pairing.frame_consumer import PairingFrameConsumer
from pairing.payload import (
    PAIRING_QR_PROTOCOL_VERSION,
    PairingPayloadError,
    QrPayload,
    parse_qr_payload,
)
from pairing.service import PairingService
from pairing.settings import PairingSettings

__all__ = [
    "DeviceRuntimeClient",
    "DeviceRuntimeSubmitResult",
    "EnrollSnapshot",
    "PAIRING_QR_PROTOCOL_VERSION",
    "PairingFrameConsumer",
    "PairingPayloadError",
    "PairingService",
    "PairingSettings",
    "QrPayload",
    "parse_qr_payload",
]
