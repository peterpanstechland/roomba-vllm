"""Pluggable frame sources for the vision worker.

Today: ``FixtureFrameSource`` (cycles PNGs at fixed FPS) — lets us validate
the entire video → VLM → WS pipeline without a real camera. Tomorrow (P2.1):
``V4L2FrameSource`` (PyAV /dev/video0). Same interface.
"""

from __future__ import annotations

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass
from glob import glob
from pathlib import Path

from PIL import Image

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class LabeledImage:
    """An image plus a human-readable label (filename, RTSP url, etc.)."""

    image: Image.Image
    label: str


@dataclass(slots=True)
class Frame:
    """One frame yielded by a FrameSource."""

    id: int
    image: Image.Image
    label: str
    monotonic_ts: float


class FrameSource(ABC):
    """Asynchronous producer of frames at (approximately) ``fps``."""

    kind: str = "abstract"

    def __init__(self, fps: float) -> None:
        if fps <= 0:
            raise ValueError("fps must be > 0")
        self.fps = fps

    @abstractmethod
    async def frames(self) -> AsyncIterator[Frame]:
        """Yield frames forever (or until cancelled)."""
        raise NotImplementedError

    async def aclose(self) -> None:  # noqa: B027 — default no-op
        """Release any underlying resources (cameras, file handles)."""


class FixtureFrameSource(FrameSource):
    """Cycles a fixed list of PNGs at constant FPS — for dev/test without a camera.

    Images are loaded **once** (eagerly) and reused; no per-frame disk IO.
    """

    kind = "fixture"

    def __init__(self, paths: Iterable[Path], *, fps: float) -> None:
        super().__init__(fps=fps)
        path_list = sorted(Path(p) for p in paths)
        if not path_list:
            raise FileNotFoundError("FixtureFrameSource needs at least one path")
        self._items: list[LabeledImage] = []
        for p in path_list:
            if not p.is_file():
                raise FileNotFoundError(f"FixtureFrameSource: {p} is not a file")
            img = Image.open(p)
            img.load()  # decode now so iter is allocation-free
            self._items.append(LabeledImage(image=img, label=p.name))
        logger.info(
            "FixtureFrameSource loaded %d images (fps=%.2f)",
            len(self._items),
            fps,
        )

    @classmethod
    def from_glob(
        cls,
        pattern: str,
        *,
        fps: float,
        base_dir: Path | None = None,
    ) -> FixtureFrameSource:
        """Resolve ``pattern`` (relative to ``base_dir`` or CWD) and build."""
        if Path(pattern).is_absolute():
            resolved = pattern
        else:
            base = base_dir or Path.cwd()
            resolved = str((base / pattern).resolve())
        paths = [Path(p) for p in glob(resolved)]
        if not paths:
            raise FileNotFoundError(f"FixtureFrameSource found no files matching {resolved!r}")
        return cls(paths, fps=fps)

    async def frames(self) -> AsyncIterator[Frame]:
        interval = 1.0 / self.fps
        n = len(self._items)
        i = 0
        frame_id = 0
        while True:
            item = self._items[i % n]
            frame_id += 1
            yield Frame(
                id=frame_id,
                image=item.image,
                label=item.label,
                monotonic_ts=time.monotonic(),
            )
            i += 1
            await asyncio.sleep(interval)
