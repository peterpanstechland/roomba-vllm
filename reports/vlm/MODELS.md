# VLM 模型选型 — Jetson Orin NX 16GB

最后更新：2026-04-23 / Ollama 0.21.1 (jetpack6) / `packages/vlm_client/` + `packages/vision/` + `packages/agent/` + `packages/perception/` + `packages/gateway/{vision,agent,webrtc}.py`

## 最终决策

| 角色 | 模型 | 调用方式 | 何时用 |
| --- | --- | --- | --- |
| **巡视主力 / agent tool calling** | `gemma4:e4b` (8B 总参 / 4.5B effective, ~9 GB) | `VLMService.analyze_image_with_tools` | 需要结构化决策、function calling、详细报告 |
| **快速观察 / 高频探测** | `gemma4:e2b` (5.1B 总参 / 2.3B effective, ~7 GB) | `VLMService.analyze_image`（**不挂 tool**） | 只要"看一眼"的 best-effort 描述，避开 tool 因 e2b 触发不稳 |
| baseline 留档 | `gemma3:12b` (~8 GB) | — | 历史对照，不上生产 |

切换：改 `.env` 的 `VLM_MODEL=` 一行，或 CLI 传 `--model`。

## 决策依据

### 1. 描述能力横评（`reports/vlm/bench_g4_*.md`）

⚠️ **看 tok/s，不看 wall-clock**：Gemma 4 默认输出更详细（吃满 `max_tokens=512`），Gemma 3 习惯短答（~80 tokens），总耗时不可直接比。

| 模型 | 延迟 | **tok/s** | 输出 tokens | 注 |
| --- | ---: | ---: | ---: | --- |
| `gemma4:e2b` | 20 s | **25.0** | ~500 | per-token 最快 |
| `gemma4:e4b` | 30 s | **15.4** | ~490 | 比 g3-12b 快 2× per-token |
| `gemma3:12b` | 13 s | 7.1 | ~80 | 短答省时间，但同 token 数会更慢 |
| ~~`qwen2.5vl:7b`~~ | 30-95 s | 3-5 | — | 首帧 167 s 极抖 — 淘汰 |
| ~~`qwen2.5vl:3b`~~ | 7-10 s | 18-20 | — | 中英混杂、OCR 幻觉 — 淘汰 |

### 2. Tool calling 通路验证（`reports/vlm/tools_probe_*.md`）

工具集 = `ReportObservation / ReportHazard / RequestHelp`（pydantic 定义见 `packages/vlm_client/tools.py`）。每个模型 × 3 fixture：

| 模型 | 触发率 | 参数 schema 通过 | 行为亮点 / 已知坑 |
| --- | :---: | :---: | --- |
| `gemma4:e4b` | 3/3 | 2/3 | 主动多调 `ReportHazard(trip_hazard)` 识别玩具危险；偶尔漏 `severity` 必填字段 |
| `gemma4:e2b` | 2/3 | 1/3 | OCR 场景 `finish_reason=length` 卡 thinking；hazard 场景多调但漏 severity |

**结论**：`e4b` tool calling 可上 agent，`e2b` 只走 free-text 路径。

### 3. 输出风格

`gemma4:e4b` 自带 `Untidy Items / Hazards / Missing Things` 三段标题，**直接对位巡视报告 schema**，省后处理。`gemma3:12b` 是散文风，`qwen2.5vl:*` 中英混杂。

### 4. Streaming / Live 推理（`reports/vlm/bench_stream_*.md`, `demo_live_*.log`）

"Live" 不等于 30 fps；"Live" = **首字节延迟（FTL）够低 + 连续帧不堵塞**。两个层面都验证过。

#### 4a. 首字节延迟（FTL）

| 模型 | FTL 平均 | FTL min/max | tok/s |
| --- | ---: | ---: | ---: |
| `gemma4:e2b` | **0.7 - 1.0 s** | 0.69 / 1.36 | **21 - 23** |
| `gemma4:e4b` | **0.8 - 1.2 s** | 0.80 / 1.66 | **14** |

3 fixture × 2 runs，warmup 后；`max_tokens=96`。**1 秒内能看到 token 流出**——Web UI 上呈现"机器人正在说话"。

#### 4b. 跳帧锁（drop-frame）实战

`demo-live` 模拟 5 fps × 25 s（124 帧）：

| 指标 | 值 |
| --- | --- |
| Submitted | 124 |
| Processed | 6 |
| Dropped | 118 (95.2%) |
| Failed | 0 |
| Last warm FTL | 1.35 s |
| Last warm total | 4.24 s |

意义：视频生产侧（5fps）跑得比 VLM 消费侧（~0.25 fps）快 20 倍，**`VLMSession` 自动只挑得动的处理，绝不堆积**——这是 `live-vlm-webui` 同款模式。

> ⚠️ Gemma 4 默认 thinking 模式：token 流先在 `delta.reasoning`（不在 `delta.content`）。`stream_tokens` / `analyze_image_streaming` 默认 `include_reasoning=True`，前端可决定是否折叠 thinking trace。

#### 4c. P3.6 端到端：gateway WS + 前端 VisionPanel

把 `VLMSession` 包到 `VisionWorker`（`packages/vision/`），在 gateway 启 lifespan singleton + `WS /ws/vision/stream` fan-out，前端 `<VisionPanel>` 实时显示。**全程不需要摄像头**——`FixtureFrameSource` 循环 `tests/fixtures/vlm/_generated/*.png`，等 P2.1 落地一行换 `VISION_SOURCE_KIND=v4l2` 即可。

| 验证维度 | 结果 |
| --- | --- |
| 35 s WS 抓取（gemma4:e2b @ fps=1.5） | token×507 / observation×9 / started×9 / stats×35 |
| `is_reasoning` 字段正确 | ✅ Gemma 4 thinking 全部走 `delta.reasoning` 路径，UI 可独立折叠 |
| 跳帧 | submitted 39 → processed 3 → dropped 35（drop_rate 89.7%）— 与 CLI demo 同语义 |
| Vite proxy → backend WS | ✅（`ws://127.0.0.1:5173/ws/vision/stream` 透传） |
| demo-live CLI 重构 | ✅ 移除手写 frame loop，改为复用 `VisionWorker` + `FixtureFrameSource`，0 重复代码 |

消息 schema 见 `packages/shared/schemas/vision.py`：

| `type` | 触发时机 | 可丢策略 |
| --- | --- | --- |
| `started` | 一次新 inference 启动 | 不丢 — 标识 buffer 边界 |
| `token` | 每个 streaming delta | **可丢** — 慢客户端只损失 token 抖动 |
| `observation` | 一次 inference 完成 | 不丢 — 终态 |
| `stats` | 每 `VISION_STATS_HZ` 一次 | 不丢 |

#### 4d. P3.7 端到端：agent 单步闭环 + AgentPanel

`VisionWorker` 把每帧 publish 到一个 `FrameBus`（latest-only pub/sub），`AgentService` 拿 `bus.snapshot()` 跑一次 `analyze_image_with_tools(PATROL_TOOL_MODELS)`，对每个 tool_call 走 pydantic `model_validate` —— 失败就 retry 一次（更强 prompt），全程通过 `EventSink` 发 `AgentEvent` 给 ring buffer + WS 广播。

| 验证维度 | 结果 |
| --- | --- |
| `python -m agent step --image=hazard_scene.png` | 1 步 → 2 个 valid `ReportHazard`（spill + sharp_object） |
| `python -m agent step --image=living_room.png` | 第 1 attempt validation fail → retry → valid `ReportHazard(trip_hazard)`（**retry 救活**） |
| `POST /api/agent/step` + `WS /ws/agent/events` | step_started → tool_call(valid=true) → step_done(ok=true) 完整 3 事件流 |
| Vite proxy → backend WS+REST | ✅ 浏览器点 "step now" → 22-46s 出 `ReportObservation/Hazard` 卡片 |
| `GET /api/agent/recent` ring buffer | 持久化最近 N 个 `AgentEvent`，刷新页面回放历史 |
| 校验失败可视化 | tool_call 红卡 + `validation_error` 文本（`location.severity: field required`） |

消息 schema 见 `packages/shared/schemas/agent.py`：

| `type` | 触发时机 | 关键字段 |
| --- | --- | --- |
| `step_started` | 每次 attempt（含 retry） | `step_id, attempt, frame_label, trigger=manual\|periodic` |
| `tool_call` | 每个 tool_call 解析后 | `name, arguments, valid, validation_error, parse_error` |
| `step_done` | step 收尾 | `ok, duration_s, attempts, valid_tool_call_count, finish_reason` |
| `step_failed` | VLM 网络/超时错误 | `error` |

agent 触发模式：
- **手动**：`POST /api/agent/step` 或 AgentPanel 的 "step now" 按钮
- **周期**：`AGENT_INTERVAL_S>0` 时 lifespan 启 periodic loop（与手动共享 step lock，互斥不并发）

GPU 调度：vision worker 与 agent 跑同一个 ollama 进程，**生产建议两边用同模型**（避免 e2b↔e4b swap 重新加载 weight，单次 swap ~30-60s）。如必须差异化模型，要接受单次 step 重新加载 model 的 latency 损耗。

#### 4e. P2.1 端到端：摄像头 single-source-of-truth + WebRTC

不再依赖 fixture：写了 `packages/perception/` 把"摄像头解码 / WebRTC 推流 / VLM 抽帧"三件事合并成 single source。`PerceptionHost` 一份 decode → 同时 push 给 `CameraVideoTrack`（30 fps WebRTC，浏览器实时画面）+ `CameraFrameSource`（1.5 fps VLM 适配，喂 `VisionWorker`）。两端各自 latest-wins 不堆积。

| 验证维度 | 结果 |
| --- | --- |
| `SyntheticCameraSource` 循环 fixture + HUD 水印 | ✅ — 无摄像头机器/CI 也能跑全栈 |
| `CameraFrameSource` 严格按 `vlm_fps=1.5` pacing | ✅ — 修过一个早期 bug（`asyncio.wait_for` 早醒），现在永远拿最新一帧 |
| WebRTC 单 peer × 3 次串行 | ✅ — 每次 39-41 frames（10 fps × 4s），peers=1 无泄漏 |
| WebRTC 并发 2 peer | ✅ — 第二个 offer 进入时第一个被 evict（client0=2 / client1=40 frames），无 segfault |
| Vite proxy 三路并发 | ✅ — WebRTC（40 frames 8s）+ `/ws/vision/stream`（102 token / 2 observation / 9 stats）+ `POST /api/agent/step` 同时跑 8-40s，gateway 无崩 |
| 浏览器 `<VideoPanel>` SDP 协商 + 实时画面 | ✅ — `addTransceiver(video, recvonly)` → POST offer → setRemoteDescription，挂 `<video autoPlay playsInline muted>` |

**Single-viewer policy 已知工程坑**：

aiortc 1.14 + PyAV 16 + pylibsrtp 1.0 在 Python 3.14 / aarch64 上**两个并发 H.264/SRTP encoder 必 segfault**（隔离测试 reproducible，单 peer 串行 N 次完全 OK）。`webrtc.py` 因此在每个新 offer 进来时 `await host.evict_all_peers()` 先清空旧 peer 再 negotiate；语义自然——多开浏览器 = 后开者顶替前开者。等上游修复或切回 Python 3.12 再放开。

**Long-session 也会 segfault（real-world 验证后新增观察）**：

C920 实测里，**单 peer** 跑 ~5min 40s 仍出 `SIGSEGV exit 139`（最后一行 Python 日志是普通 200 OK，崩在 native）。Single-viewer policy 降低概率不消除根因，生产建议：
- gateway 走 systemd `Restart=on-failure` / docker `restart: unless-stopped`（kernel 自动收 `/dev/video0` FD，重启后 V4L2 第一次 open 即成功，已实测）
- 前端 `RTCPeerConnection` 加 N min 重建心跳
- 长期解：aiortc/pylibsrtp 升级、Python 3.12 venv 或 P2.2 切 GStreamer + nvv4l2h264enc

**真摄像头硬件验证（Logitech C920，详见 `reports/perception/c920_real_world.md`）**：

```bash
PERCEPTION_KIND=v4l2 PERCEPTION_DEVICE=/dev/video0 \
PERCEPTION_WIDTH=640 PERCEPTION_HEIGHT=480 PERCEPTION_FRAMERATE=15 \
PERCEPTION_PIXEL_FORMAT=yuyv422
```

零代码改动，VisionWorker / AgentService 自动接上真摄像头。验证结果：

- **640×480@15 yuyv422 = 唯一稳定操作点**：C920 在 Jetson UVC 上 ≥800×448 yuyv 被驱动/USB 限到 12fps；mjpeg / h264 在 PyAV 16 + Jetson FFmpeg 下 negotiation 死锁（多次复现），yuyv422 是唯一无坑路径。
- **Vision (e2b 流式)** 实时观察客厅画面：识别 sofa / leather rug / scattered toys & books（与抓存的 `frame_000059.png` 一致）。
- **Agent (e4b tool calling)** 对真实场景 1 attempt 出 2 valid tool calls：`ReportHazard(trip_hazard, location="floor near sofa and coffee table", severity=medium)` + `ReportObservation(items=[sofa, entertainment center, scattered toys, backpack], room=living_room)`。
- **AGENT_MAX_TOKENS** 从 fixture-test 的 512 提到 **1024**：真实场景视觉信息更多，e4b thinking 烧完 512 还没出 tool call（`finish_reason=length`），1024 一次过。
- **WebRTC + Vision + Agent 三路并行**：浏览器 4094 帧无停顿，vision 22 inferences（FTL 1.36s），agent 单步 69s（含 e2b↔e4b 模型 swap）。生产建议两边用同 model 避免 swap。

**P2.1 期间发现并修复**（已 commit）：

1. **`V4L2CameraSource` 不可中断 cancellation**：`loop.run_in_executor` 里的 PyAV `demux()` 是 blocking，asyncio cancel 杀不掉底层 thread → SIGTERM 后 gateway 留尸体抓着 `/dev/video0`。Fix：`av.open(timeout=(open=4s, read=2s))` + 把 `av.error.TimeoutError` 当 soft slice（loop 回头看 `_closed`），shutdown ≤2s 释放设备。
2. **uvicorn graceful shutdown 卡住**：浏览器 keep-alive 上的 `/api/webrtc/status` 轮询让 uvicorn 永远等 connection drain，lifespan teardown 永远不跑。Fix：launcher 默认带 `--timeout-graceful-shutdown 5`（README + `reports/perception/c920_real_world.md` 都记了）。
3. **`input_format` → `pixel_format`**：FFmpeg v4l2 demuxer 在 Jetson + PyAV 16 上认 `pixel_format` 不认 `input_format`（后者直接 hang）。`packages/perception/v4l2_camera.py` 已切 alias。

新增 CLI 入口 `python -m perception probe --kind v4l2 --device /dev/video0 ...`，跟 `vlm_client` / `agent` 同风格，未来调试摄像头有正经入口（替代散乱 smoke 脚本）。

### 5. 一等公民能力（Ollama 标签）

| 模型 | tags |
| --- | --- |
| `gemma4:e4b` / `e2b` | `vision tools thinking audio` |
| `gemma3:12b` | `vision` |
| `qwen2.5vl:*` | `vision` |

只有 Gemma 4 的 `tools` / `thinking` / `audio` 是一等公民——agent 后续要加语音、function calling、可控 reasoning，全部不用绕路。

## 复现

```bash
ollama pull gemma4:e4b gemma4:e2b
uv run python -m tests.fixtures.vlm.synthetic   # 生成 fixture

# 描述能力横评
uv run python -m vlm_client bench \
  --models gemma4:e2b gemma4:e4b gemma3:12b \
  --images tests/fixtures/vlm/_generated/*.png \
  --runs 2 --output reports/vlm/bench_g4.md

# tool calling 端到端
uv run python -m vlm_client tools-probe \
  --models gemma4:e4b gemma4:e2b \
  --images tests/fixtures/vlm/_generated/*.png \
  --output reports/vlm/tools_probe.md

# Streaming 横评（FTL / tok/s）
uv run python -m vlm_client bench-streaming \
  --models gemma4:e2b gemma4:e4b \
  --images tests/fixtures/vlm/_generated/*.png \
  --runs 2 --max-tokens 96 --output reports/vlm/bench_stream.md

# Drop-frame live demo（看 token 实时流 + dropped 比例 / CLI 复用 VisionWorker）
uv run python -m vlm_client --model gemma4:e2b demo-live \
  --images tests/fixtures/vlm/_generated/*.png \
  --fps 5 --duration-s 25 --max-tokens 80

# P3.6 端到端：gateway + 前端 + WS fan-out
VISION_FPS=1.5 VISION_MODEL=gemma4:e2b VISION_MAX_TOKENS=64 \
  uv run uvicorn gateway.main:app --host 127.0.0.1 --port 8000
( cd web && npm run dev )                            # http://127.0.0.1:5173
# 浏览器开 http://127.0.0.1:5173 → VISION 面板立刻有 token 实时流

# P3.7 agent 单步 CLI（不需 gateway）
uv run python -m agent step \
  --image=tests/fixtures/vlm/_generated/hazard_scene.png \
  --model=gemma4:e4b --runs=1

# P3.7 端到端：gateway + 前端 + agent WS + AgentPanel "step now"
VISION_FPS=1.0 VISION_MODEL=gemma4:e2b VISION_MAX_TOKENS=64 \
AGENT_ENABLED=true AGENT_INTERVAL_S=0 AGENT_MODEL=gemma4:e2b AGENT_MAX_TOKENS=384 \
  uv run uvicorn gateway.main:app --host 127.0.0.1 --port 8000
( cd web && npm run dev )                            # http://127.0.0.1:5173
# 浏览器开 → VISION 面板有 token 流；点 AGENT 面板 "step now" → 出 valid tool_call 卡片
```

## 待办（P2.1 / P3 已完成；下面是 P2.2 / P4+ 候选）

- **WebRTC 多 viewer 修复**（P2.2 候选）：跟 aiortc upstream 看 1.14 / PyAV 16 / pylibsrtp 1.0 在 Python 3.14 aarch64 的 segfault；要么等 fix，要么把 gateway 切回 Python 3.12，要么 P2.2 切 nvenc 时一并解
- **MJPEG / H.264 hardware path**（P2.2 候选）：当前 yuyv422 = ~9 MB/s USB 带宽，1080p 直接占满；要走高分辨率得 nvv4l2decoder（GStreamer）从摄像头 mjpeg/h264 路径出，绕过 FFmpeg-on-Jetson 的 pixfmt deadlock
- **GStreamer + nvenc**（P2.2 optional）：实测 CPU > 60% 或端到端延迟 > 300ms 再上
- **MQTT EventSink**（P4）：drop-in 一个 `MqttEventSink(EventSink)` 进 `gateway.agent.AgentHost.start()` 的 `FanoutEventSink`，`home/butler/patrol/*` topic 直接通
- **APScheduler 调度**（P4）：定时触发 `service.step_once(trigger="periodic")`，patrol_routes.yaml 决定房间序列
- **vLLM + 同款 Gemma4-E4B**（P3.5 优化）：用 NVIDIA 预编容器 `ghcr.io/nvidia-ai-iot/vllm:gemma4-jetson-orin`，自带 `--reasoning-parser gemma4 --tool-call-parser gemma4`，预期 throughput 显著高于 Ollama，且能让 vision worker / agent 真正并行（解 swap 问题）
- **多帧 / 视频片段** 输入（Gemma 4 支持 image+audio，video 走多帧拼接）—— 巡视场景如果按"一段路过 5-10 帧"分析，决策质量可能更高

## 文件索引

- bench raw 报告：`reports/vlm/bench_*.md`
- streaming bench 报告：`reports/vlm/bench_stream_*.md`
- tool-probe raw 报告：`reports/vlm/tools_probe_*.md`
- live demo 日志：`reports/vlm/demo_live_*.log`
- C920 真实环境验证：`reports/perception/c920_real_world.md`
- 客户端代码：`packages/vlm_client/`（`settings / service / session / tools / bench / __main__`）
- vision worker：`packages/vision/`（`settings / frame_source / frame_bus / worker`）
- agent：`packages/agent/`（`settings / providers / events / sinks / service / __main__`）
- perception：`packages/perception/`（`settings / camera / synthetic_camera / v4l2_camera / track / frame_source_adapter / host / __main__`）
- gateway 集成：`packages/gateway/vision.py` (`VisionHost` + `VisionBroadcaster`)、`packages/gateway/agent.py` (`AgentHost` + `AgentBroadcaster`)、`packages/gateway/webrtc.py`（`/api/webrtc/offer` + single-viewer policy）、`packages/gateway/perception_host.py`
- 共享 schema：`packages/shared/schemas/vision.py`、`packages/shared/schemas/agent.py`、`web/src/types.ts`（VisionMsg + AgentEvent union）
- 前端组件：`web/src/components/VisionPanel.tsx`、`AgentPanel.tsx`、`VideoPanel.tsx`、`web/src/stores/{vision,agent}.ts`
- fixture 工厂：`tests/fixtures/vlm/synthetic.py`
