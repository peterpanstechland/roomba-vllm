from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class PerceptionSettings(BaseSettings):
    """Camera + WebRTC config; all env-driven."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    enabled: bool = Field(
        default=True,
        validation_alias="PERCEPTION_ENABLED",
        description="Master switch for the perception subsystem (camera + WebRTC).",
    )
    kind: str = Field(
        default="synthetic",
        validation_alias="PERCEPTION_KIND",
        description="'synthetic' (cycle PNG fixtures with timestamp overlay) or 'v4l2'.",
    )
    device: str = Field(
        default="/dev/video0",
        validation_alias="PERCEPTION_DEVICE",
        description="V4L2 device path (only used when kind=v4l2).",
    )
    width: int = Field(
        default=640,
        validation_alias="PERCEPTION_WIDTH",
        description="Capture width.",
    )
    height: int = Field(
        default=480,
        validation_alias="PERCEPTION_HEIGHT",
        description="Capture height.",
    )
    framerate: int = Field(
        default=15,
        validation_alias="PERCEPTION_FRAMERATE",
        description="Camera capture fps (also paces the synthetic source).",
    )
    pixel_format: str = Field(
        default="yuyv422",
        validation_alias="PERCEPTION_PIXEL_FORMAT",
        description="V4L2 pixel format (yuyv422 / mjpeg). Only consulted for kind=v4l2.",
    )
    synthetic_glob: str = Field(
        default="tests/fixtures/vlm/_generated/*.png",
        validation_alias="PERCEPTION_SYNTHETIC_GLOB",
        description="Glob for SyntheticCameraSource fixture frames.",
    )
    synthetic_dwell_s: float = Field(
        default=4.0,
        validation_alias="PERCEPTION_SYNTHETIC_DWELL_S",
        description="How long each fixture stays before cycling to the next one.",
    )
    vlm_fps: float = Field(
        default=1.5,
        validation_alias="PERCEPTION_VLM_FPS",
        description=(
            "Downsampled fps for the CameraFrameSource handed to VisionWorker. "
            "Typically much lower than camera framerate to leave WebRTC with native fps."
        ),
    )
    reconnect_backoff_s: float = Field(
        default=1.0,
        validation_alias="PERCEPTION_RECONNECT_BACKOFF_S",
        description="Initial backoff between V4L2 (re)open attempts; doubles each failure up to 8s.",
    )
