"""Vision worker — wires a frame source to a VLM session and emits events.

Stays backend-agnostic: ``FrameSource`` decides where pixels come from
(synthetic fixture, V4L2 camera, RTSP), ``VLMSession`` decides how the model
chews them, ``VisionWorker`` orchestrates and forwards events to the caller
(gateway WS, MQTT bridge, stdout — anything that takes the callbacks).
"""

from vision.frame_bus import FrameBus, FrameSnapshot
from vision.frame_source import (
    FixtureFrameSource,
    Frame,
    FrameSource,
    LabeledImage,
)
from vision.settings import VisionSettings
from vision.worker import VisionWorker, VisionWorkerCallbacks

__all__ = [
    "FixtureFrameSource",
    "Frame",
    "FrameBus",
    "FrameSnapshot",
    "FrameSource",
    "LabeledImage",
    "VisionSettings",
    "VisionWorker",
    "VisionWorkerCallbacks",
]
