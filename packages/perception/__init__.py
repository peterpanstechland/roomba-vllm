"""Perception — single source of truth for the live camera feed.

A ``CameraSource`` produces ``av.VideoFrame``s at a steady cadence. Two
implementations:

- ``V4L2CameraSource`` — production: opens ``/dev/videoN`` via PyAV.
- ``SyntheticCameraSource`` — fixture: cycles existing PNGs with a moving
  watermark so dev / CI / no-camera hosts can run the *entire* WebRTC + VLM
  stack identically.

Both fan out through one ``aiortc.contrib.media.MediaRelay``, so:

- the WebRTC publisher consumes raw frames at native fps (~30)
- the VLM ``VisionWorker`` consumes a downsampled ``FrameSource`` adapter

…with **one** decode/render path per camera. No duplicate frame work.
"""

from perception.camera import CameraFrame, CameraSource
from perception.frame_source_adapter import CameraFrameSource
from perception.host import PerceptionHost
from perception.settings import PerceptionSettings
from perception.synthetic_camera import SyntheticCameraSource
from perception.track import CameraVideoTrack
from perception.v4l2_camera import V4L2CameraSource

__all__ = [
    "CameraFrame",
    "CameraFrameSource",
    "CameraSource",
    "CameraVideoTrack",
    "PerceptionHost",
    "PerceptionSettings",
    "SyntheticCameraSource",
    "V4L2CameraSource",
]
