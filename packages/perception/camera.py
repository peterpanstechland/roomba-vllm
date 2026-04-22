"""``CameraSource`` ABC — every camera implementation produces ``CameraFrame``s.

The contract is intentionally minimal so a synthetic source and a real V4L2
device share *exactly* the same downstream wiring (relay, WebRTC track, VLM
adapter). Anything that is invariant across cameras (timestamps, format) is
enforced here, anything camera-specific (decoding, format negotiation) lives
in the subclass.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass

import av

logger = logging.getLogger(__name__)


@dataclass(slots=True, frozen=True)
class CameraFrame:
    """One decoded frame plus its monotonic capture timestamp.

    ``av_frame`` keeps the original ``av.VideoFrame`` so downstream consumers
    can either reuse it (WebRTC) or convert lazily (VLM PIL.Image conversion).
    """

    av_frame: av.VideoFrame
    monotonic_ts: float
    sequence: int


class CameraSource(ABC):
    """Single-source-of-truth pipe: opens a camera, yields ``CameraFrame``s.

    Subclasses implement ``frames()`` (async generator) and ``close()`` (idempotent).
    The host owns lifecycle; consumers subscribe through ``aiortc.MediaRelay``.
    """

    @property
    @abstractmethod
    def kind(self) -> str: ...

    @property
    @abstractmethod
    def width(self) -> int: ...

    @property
    @abstractmethod
    def height(self) -> int: ...

    @property
    @abstractmethod
    def framerate(self) -> int: ...

    @abstractmethod
    def frames(self) -> AsyncIterator[CameraFrame]: ...

    @abstractmethod
    async def aclose(self) -> None: ...
