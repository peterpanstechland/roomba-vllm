"""Frame providers — how the agent gets a still image to reason about.

Two implementations:

- ``FrameBusProvider`` — production path; reads the latest frame the vision
  worker has published.
- ``StaticFrameProvider`` — tests / CLI; always returns the same image.

Both expose the same minimal API so ``AgentService`` doesn't care.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from vision import FrameBus


@dataclass(slots=True, frozen=True)
class AgentFrame:
    image: Image.Image
    frame_id: int | None
    label: str | None
    age_s: float


class FrameProvider(ABC):
    @abstractmethod
    def latest(self) -> AgentFrame | None:
        """Return the freshest frame, or None if nothing is available yet."""


class FrameBusProvider(FrameProvider):
    def __init__(self, bus: FrameBus) -> None:
        self._bus = bus

    def latest(self) -> AgentFrame | None:
        snap = self._bus.snapshot()
        if snap is None:
            return None
        return AgentFrame(
            image=snap.image,
            frame_id=snap.frame_id,
            label=snap.label,
            age_s=max(0.0, time.monotonic() - snap.monotonic_ts),
        )


class StaticFrameProvider(FrameProvider):
    """Always return the same in-memory image; ``age_s`` resets every call."""

    def __init__(self, image: Image.Image, *, label: str = "static") -> None:
        self._image = image
        self._label = label

    @classmethod
    def from_path(cls, path: str | Path, *, label: str | None = None) -> StaticFrameProvider:
        p = Path(path)
        img = Image.open(p).convert("RGB")
        return cls(img, label=label or p.stem)

    def latest(self) -> AgentFrame | None:
        return AgentFrame(image=self._image, frame_id=None, label=self._label, age_s=0.0)
