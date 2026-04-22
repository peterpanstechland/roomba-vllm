# P2.1 Real-Camera Validation — Logitech HD Pro Webcam C920 on Jetson Orin NX

End-to-end smoke test of the perception → WebRTC → vision-worker → agent pipeline
with a live USB camera, 2026-04-23. Gateway is the same code path that runs
in production; only `.env` switched from `synthetic` to `v4l2`.

## Hardware / driver

```
$ lsusb
Bus 001 Device 004: ID 046d:082d Logitech, Inc. HD Pro Webcam C920
$ ls /dev/video*
/dev/video0  /dev/video1
```

`/dev/video0` is the capture device (video1 is metadata).

## V4L2 capability sweep (PyAV `av.open(format='v4l2', options=...)`)

| `pixel_format`   | `video_size` | requested fps | observed fps | notes |
|------------------|--------------|---------------|--------------|-------|
| **`yuyv422`**    | **640x480**  | **15**        | **15.04**    | **operating point** |
| yuyv422          | 640x480      | 30            | 21.5         | bandwidth-throttled |
| yuyv422          | 1280x720     | 15            | 8.8          | bandwidth wall |
| yuyv422          | 1280x720     | 30            | 8.5          | bandwidth wall |
| yuyv422          | 800x448      | 30            | 12.7         | bandwidth wall |
| yuyv422          | 960x540      | 30            | 12.5         | bandwidth wall |
| `mjpeg` (any)    | any          | any           | hangs        | FFmpeg/v4l2 negotiation deadlock on aarch64 |
| `h264`  (any)    | any          | any           | hangs        | same root cause |

Conclusion: **640×480 @ 15fps yuyv422** is the only operating point that:

- meets the requested framerate (camera + USB bus delivers it)
- doesn't hit FFmpeg's mjpeg/h264 negotiation hang on this kernel/PyAV combo
- leaves headroom for the encoder + browser

`PerceptionSettings` defaults already match this (`PERCEPTION_WIDTH=640
PERCEPTION_HEIGHT=480 PERCEPTION_FRAMERATE=15 PERCEPTION_PIXEL_FORMAT=yuyv422`),
so production deployment only flips `PERCEPTION_KIND=v4l2`.

## CLI probe (`python -m perception probe`)

A new dedicated CLI replaces ad-hoc smoke scripts; same `PerceptionSettings`
the gateway uses.

```
$ uv run python -m perception probe \
    --kind v4l2 --device /dev/video0 \
    --width 640 --height 480 --framerate 15 --pixel-format yuyv422 \
    --frames 60 --save-dir reports/perception/c920_640
backend     : kind=v4l2 device=/dev/video0
requested   : 640x480@15fps pix=yuyv422
frames      : 60
elapsed     : 4.60s
first frame : 417.5 ms after open
actual fps  : 15.04
interval ms : min=0.2 med=68.0 max=265.2 p95=68.3
resolution  : 640x480
pix_fmt     : yuyv422
```

Saved frames at `reports/perception/c920_640/frame_{000000,000030,000059}.png`
— frame 0 still in AE warmup (banding), frame 59 fully exposed (real
living-room scene matched against agent output below).

## Gateway end-to-end

`.env` changes from the synthetic baseline:

```
PERCEPTION_KIND=v4l2
PERCEPTION_DEVICE=/dev/video0
VISION_SOURCE_KIND=camera
VISION_MODEL=gemma4:e2b
VISION_FPS=1.0
AGENT_MAX_TOKENS=1024   # see "model notes" below
```

Launch:

```
uv run uvicorn gateway.main:app \
    --host 127.0.0.1 --port 8000 \
    --timeout-graceful-shutdown 5
```

(The `--timeout-graceful-shutdown 5` matters: browser HTTP polling keeps
keep-alive connections busy and uvicorn waits forever otherwise; see
"shutdown" below.)

Steady-state status:

```
$ curl /api/webrtc/status
{ kind=v4l2, 640x480@15, vlm_fps=1.5,
  peers=1, delivered=4094, dropped=275 }

$ curl /api/vision/status
{ source_kind=v4l2, fps_target=1.5, subscribers=1,
  stats: { submitted=434, processed=22, dropped=411,
           drop_rate=0.947,
           last_first_token_latency_s=1.355,
           last_total_latency_s=6.124 } }
```

Vision drops 95% of frames at the VLM stage by design — the camera produces
1.5fps for the VLM pipeline, the session lock keeps only one inference in
flight, dropped frames never enqueue (the WebRTC track sees the full 15fps).

## Vision (e2b streaming) on real frames

WebSocket `/ws/vision/stream` capture, single observation:

> "*Foreground:* A large, dark leather sofa, a large dark rug/carpet,
>  various scattered items (pillows, bags, toys, books). …"

Matches `frame_000059.png` qualitatively (dark leather sofa + scattered
plushies). Confirms the live frame is reaching the e2b model unaltered.

## Agent (e4b tool calling) on real frames

`POST /api/agent/step` with `trigger=manual` against the same scene
(`AGENT_MAX_TOKENS=1024`, `AGENT_MODEL` defaults to `VLM_MODEL=gemma4:e4b`):

```json
{
  "step_id": 3,
  "ok": true,
  "duration_s": 68.99,
  "attempts": 1,
  "model": "gemma4:e4b",
  "finish_reason": "tool_calls",
  "tool_calls": [
    {
      "name": "ReportHazard", "ok": true,
      "arguments": {
        "kind": "trip_hazard",
        "location": "floor near sofa and coffee table",
        "recommendation": "Please clear scattered toys and items from the floor to prevent tripping.",
        "severity": "medium"
      }
    },
    {
      "name": "ReportObservation", "ok": true,
      "arguments": {
        "items": ["sofa", "entertainment center", "scattered toys", "backpack"],
        "room": "living_room",
        "summary": "The living room is furnished with a sofa and entertainment center, but the floor is cluttered with various items."
      }
    }
  ]
}
```

Both tool calls passed pydantic validation; identifications match the saved
frame (sofa, plushies categorised as "scattered toys", trip hazard).

The 69s wall-clock includes the Ollama swap from `gemma4:e2b` (vision worker
host model) to `gemma4:e4b` (agent model). Subsequent steps with both
already loaded run faster, but they will compete for the GPU; for production
patrol cadence, pinning vision and agent to the same model is recommended
(set `VISION_MODEL=gemma4:e4b` to avoid swaps).

#### Second scene (camera moved to laundry area)

Same gateway, same `.env`; camera physically aimed at the laundry room and
`POST /api/agent/step` re-issued:

```json
{
  "step_id": 1, "ok": true, "duration_s": 49.54, "attempts": 1,
  "model": "gemma4:e4b", "finish_reason": "tool_calls",
  "tool_calls": [{
    "name": "ReportObservation", "ok": true,
    "arguments": {
      "items": ["washing machine", "hanging clothes", "stool"],
      "room": "laundry_room",
      "summary": "The room is set up for laundry, with clothes hanging and a washing machine visible."
    }
  }]
}
```

Confirms the v4l2 path is content-agnostic — single-attempt valid tool call,
correct room classification, correct item list. WebRTC kept streaming
through the entire step (`delivered` advanced 2,859 → 4,088, `peers=1`
throughout, browser playing without stutter). Vision FTL spiked to 58.6s
during the e2b→e4b swap, then recovered on the next inference once `e4b`
was already resident — same swap behaviour as the first scene.

### Token-budget note

A first run with `AGENT_MAX_TOKENS=512` (the default that worked on the
quieter fixture frames in earlier benchmarks) gave `finish_reason=length`
on both attempts: e4b's `<think>...</think>` trace burns ~600-800 tokens
on a visually busy real-world frame before it gets to emit the tool call.
`1024` leaves enough headroom for both reasoning and the call payload; the
new value is committed to `.env` for this host.

## Multi-consumer behaviour

While the agent step runs, WebRTC delivery to the browser does **not**
stutter (counter `webrtc.delivered` keeps climbing at 15fps). Vision keeps
inferencing on the frame bus in parallel. The single `MediaRelay` +
single-slot `CameraVideoTrack` queue means encoder / VLM / Agent each pull
the latest frame at their own cadence with no shared backlog.

## Clean shutdown — fixes landed

Two issues exposed during real-camera testing, both fixed:

### 1. `V4L2CameraSource` couldn't be cancelled

`loop.run_in_executor(None, container.demux().__next__)` is uninterruptible
from asyncio; if the camera ever stopped delivering, the gateway would
never release `/dev/video0` and a SIGTERM-killed gateway left a zombie
holding the device until SIGKILL.

Fix in `packages/perception/v4l2_camera.py`:

- pass `timeout=(open_timeout=4s, read_timeout=2s)` to `av.open`
- treat `av.error.TimeoutError` from `demux()` as a soft slice (loop and
  recheck `_closed`) rather than a fatal reopen
- only reopen on real EOF / OSError

Effect: shutdown unblocks within ≤2s of the cancel, regardless of camera
state.

### 2. uvicorn waited forever for keep-alive HTTP connections

Browser polling (`/api/webrtc/status` every ~150ms) kept HTTP/1.1
keep-alive connections "active" indefinitely, so uvicorn's default
`--timeout-graceful-shutdown=None` blocked lifespan teardown from running.

Workaround / standard launch flag: `--timeout-graceful-shutdown 5`
(documented in the README and used by every recipe in this report).

After both fixes, `pkill -TERM -f "uvicorn gateway"` releases the camera in
≤5s and the lifespan logs cleanly print `perception stopped` →
`Application shutdown complete`.

### 3. `pixel_format` over `input_format`

`av.open(options={'input_format': 'yuyv422'})` worked on x86 but locks up
PyAV 16.1 on Jetson with this UVC driver. Switched to the alias
`pixel_format=...` everywhere (`packages/perception/v4l2_camera.py`); same
semantics for FFmpeg's v4l2 demuxer, no hang.

## Known instability — long-running single-peer WebRTC segfault

After both shutdown fixes landed and the v4l2 path was validated above, a
follow-up run held a **single** WebRTC viewer open for ~5min 40s while
issuing a second `POST /api/agent/step`. The gateway exited with
`exit_code=139` (`SIGSEGV`) right after the agent step completed. Last
Python-side log line was a routine `GET /api/webrtc/status 200 OK`, no
traceback — confirming the crash is in native code (aiortc / PyAV /
pylibsrtp), not the Python layer.

This is the same family of issue as the documented multi-peer
`H.264 / SRTP` segfault on aarch64 + Python 3.14 (aiortc 1.14, PyAV 16.1,
pylibsrtp 1.0): the single-viewer policy makes it *less likely*, not
impossible. Triggers we've observed:

- > ~5 min of continuous single-peer streaming, *or*
- a second (replacement) peer offer landing while the first is mid-stream.

Mitigations available without rewriting the stack:

1. Cap the WebRTC session — restart the peer (browser refresh) every few
   minutes, or have the frontend tear down + rebuild the `RTCPeerConnection`
   on a timer.
2. Plan for `auto-restart` on the gateway (`systemd Restart=on-failure` /
   docker `restart: unless-stopped`); camera releases cleanly because the
   kernel reaps the FD on segfault (verified: `/dev/video0` was free
   immediately after the crash, gateway re-opened it on first attempt).
3. The proper fix is one of: drop to Python 3.12 for the gateway venv,
   wait for an aiortc/pylibsrtp upstream patch, or replace the encoder path
   with GStreamer + `nvv4l2h264enc` (P2.2 work item).

Tracking: this lifts WebRTC stability from "tested, works once" to "tested,
works in bursts; needs auto-restart for production". Documented here so the
next person isn't surprised.

## Pending / next-up

- WebRTC long-session segfault (single + multi peer) — see "Known
  instability" above; P2.2 candidate.
- GStreamer + nvenc capture path to bypass the FFmpeg yuyv-only / no-mjpeg
  ceiling and unlock 1080p (also P2.2).
- Vision↔Agent model unification once we lock the production model
  (currently `e2b` for vision streaming + `e4b` for agent decisions).
