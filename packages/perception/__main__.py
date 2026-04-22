"""CLI entry: ``python -m perception {probe,capture}``.

Both subcommands consult ``PerceptionSettings`` first (``.env`` /
``PERCEPTION_*`` env vars), so production and dev share one config surface.
Anything passed via ``--device / --width / ...`` is an override only.

Examples::

    # smoke-test the configured camera (env or .env decides kind/device/...)
    uv run python -m perception probe --frames 60

    # save first / mid / last frame as PNG for visual inspection
    uv run python -m perception probe --frames 90 --save-dir reports/perception

    # force v4l2 path with a specific device + format (one-off override)
    uv run python -m perception probe --kind v4l2 --device /dev/video0 \\
        --width 1280 --height 720 --framerate 30 --pixel-format mjpeg --frames 60
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import statistics
import sys
import time
from pathlib import Path

from perception.camera import CameraFrame, CameraSource
from perception.settings import PerceptionSettings
from perception.synthetic_camera import SyntheticCameraSource
from perception.v4l2_camera import V4L2CameraSource

logger = logging.getLogger(__name__)


def _build_settings(args: argparse.Namespace) -> PerceptionSettings:
    base = PerceptionSettings()
    overrides: dict[str, object] = {}
    for attr in (
        "kind",
        "device",
        "width",
        "height",
        "framerate",
        "pixel_format",
        "synthetic_glob",
        "synthetic_dwell_s",
        "vlm_fps",
    ):
        val = getattr(args, attr, None)
        if val is not None:
            overrides[attr] = val
    return base.model_copy(update=overrides) if overrides else base


def _build_camera(s: PerceptionSettings) -> CameraSource:
    kind = s.kind.lower()
    if kind == "synthetic":
        return SyntheticCameraSource.from_glob(
            s.synthetic_glob,
            width=s.width,
            height=s.height,
            framerate=s.framerate,
            dwell_s=s.synthetic_dwell_s,
        )
    if kind == "v4l2":
        return V4L2CameraSource(
            device=s.device,
            width=s.width,
            height=s.height,
            framerate=s.framerate,
            pixel_format=s.pixel_format,
            reconnect_backoff_s=s.reconnect_backoff_s,
        )
    raise SystemExit(f"unknown PERCEPTION_KIND={s.kind!r}; expected synthetic|v4l2")


def _save_png(cf: CameraFrame, path: Path) -> None:
    pil = cf.av_frame.to_image()
    path.parent.mkdir(parents=True, exist_ok=True)
    pil.save(path)


async def _capture_n(
    cam: CameraSource,
    frames: int,
    *,
    timeout_s: float,
    on_frame=None,
) -> list[CameraFrame]:
    """Pull up to ``frames`` from the camera with a hard wall-clock cap."""
    out: list[CameraFrame] = []
    deadline = time.monotonic() + timeout_s

    async def _drain() -> None:
        async for cf in cam.frames():
            out.append(cf)
            if on_frame is not None:
                on_frame(cf)
            if len(out) >= frames:
                return

    try:
        await asyncio.wait_for(_drain(), timeout=max(0.1, deadline - time.monotonic()))
    except asyncio.TimeoutError:
        logger.warning("capture timed out after %.1fs (got %d/%d frames)", timeout_s, len(out), frames)
    return out


def _print_stats(
    s: PerceptionSettings,
    captured: list[CameraFrame],
    *,
    started: float,
    elapsed: float,
) -> None:
    backend_loc = s.device if s.kind == "v4l2" else s.synthetic_glob
    print(f"backend     : kind={s.kind} device={backend_loc}")
    pix_label = s.pixel_format if s.kind == "v4l2" else "rgb"
    print(f"requested   : {s.width}x{s.height}@{s.framerate}fps pix={pix_label}")
    print(f"frames      : {len(captured)}")
    print(f"elapsed     : {elapsed:.2f}s")
    if not captured:
        return
    span = captured[-1].monotonic_ts - captured[0].monotonic_ts
    actual_fps = (len(captured) - 1) / max(1e-6, span) if len(captured) > 1 else 0.0
    first_frame_latency_ms = (captured[0].monotonic_ts - started) * 1000.0
    intervals_ms = [
        (captured[i].monotonic_ts - captured[i - 1].monotonic_ts) * 1000.0
        for i in range(1, len(captured))
    ]
    sample = captured[len(captured) // 2]
    print(f"first frame : {first_frame_latency_ms:.1f} ms after open")
    print(f"actual fps  : {actual_fps:.2f}")
    if len(intervals_ms) >= 20:
        p95 = statistics.quantiles(intervals_ms, n=20)[-1]
        print(
            "interval ms : "
            f"min={min(intervals_ms):.1f} "
            f"med={statistics.median(intervals_ms):.1f} "
            f"max={max(intervals_ms):.1f} "
            f"p95={p95:.1f}"
        )
    elif intervals_ms:
        print(
            "interval ms : "
            f"min={min(intervals_ms):.1f} "
            f"med={statistics.median(intervals_ms):.1f} "
            f"max={max(intervals_ms):.1f}"
        )
    print(f"resolution  : {sample.av_frame.width}x{sample.av_frame.height}")
    print(f"pix_fmt     : {sample.av_frame.format.name}")


async def _cmd_probe(args: argparse.Namespace) -> int:
    s = _build_settings(args)
    cam = _build_camera(s)
    target_frames = max(1, args.frames)
    timeout_s = max(2.0, target_frames / max(1, s.framerate) * 4.0 + 5.0)

    save_dir: Path | None = Path(args.save_dir) if args.save_dir else None
    saved: list[Path] = []

    def on_frame(cf: CameraFrame) -> None:
        if save_dir is None:
            return
        if cf.sequence in {0, target_frames // 2, target_frames - 1}:
            out = save_dir / f"frame_{cf.sequence:06d}.png"
            try:
                _save_png(cf, out)
                saved.append(out)
            except Exception:  # noqa: BLE001
                logger.exception("failed to save %s", out)

    started = time.monotonic()
    try:
        captured = await _capture_n(cam, target_frames, timeout_s=timeout_s, on_frame=on_frame)
    finally:
        await cam.aclose()
    elapsed = time.monotonic() - started

    _print_stats(s, captured, started=started, elapsed=elapsed)
    if saved:
        print("saved       :")
        for p in saved:
            print(f"  - {p}")
    if not captured:
        return 1
    return 0


async def _cmd_capture(args: argparse.Namespace) -> int:
    s = _build_settings(args)
    cam = _build_camera(s)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = max(1, args.frames)
    timeout_s = max(2.0, target / max(1, s.framerate) * 4.0 + 5.0)

    written = 0

    def on_frame(cf: CameraFrame) -> None:
        nonlocal written
        path = out_dir / f"frame_{cf.sequence:06d}.png"
        try:
            _save_png(cf, path)
            written += 1
        except Exception:  # noqa: BLE001
            logger.exception("failed to save %s", path)

    started = time.monotonic()
    try:
        captured = await _capture_n(cam, target, timeout_s=timeout_s, on_frame=on_frame)
    finally:
        await cam.aclose()
    elapsed = time.monotonic() - started

    _print_stats(s, captured, started=started, elapsed=elapsed)
    print(f"saved {written} png(s) to {out_dir}")
    return 0 if written else 1


def _add_camera_overrides(p: argparse.ArgumentParser) -> None:
    p.add_argument("--kind", choices=("synthetic", "v4l2"))
    p.add_argument("--device")
    p.add_argument("--width", type=int)
    p.add_argument("--height", type=int)
    p.add_argument("--framerate", type=int)
    p.add_argument("--pixel-format", dest="pixel_format")
    p.add_argument("--synthetic-glob", dest="synthetic_glob")
    p.add_argument("--synthetic-dwell-s", dest="synthetic_dwell_s", type=float)
    p.add_argument("--vlm-fps", dest="vlm_fps", type=float)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m perception")
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    probe = sub.add_parser("probe", help="open the configured camera and print stats")
    probe.add_argument(
        "--frames",
        type=int,
        default=30,
        help="how many frames to capture (default 30)",
    )
    probe.add_argument(
        "--save-dir",
        help="if set, save first/middle/last frame as PNG into this dir",
    )
    _add_camera_overrides(probe)
    probe.set_defaults(func=_cmd_probe)

    capture = sub.add_parser("capture", help="dump every captured frame as PNG into a directory")
    capture.add_argument("out_dir", help="target directory")
    capture.add_argument("--frames", type=int, default=30)
    _add_camera_overrides(capture)
    capture.set_defaults(func=_cmd_capture)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    logging.basicConfig(
        level=args.log_level,
        format="%(asctime)s %(levelname)s %(name)s | %(message)s",
    )
    return asyncio.run(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
