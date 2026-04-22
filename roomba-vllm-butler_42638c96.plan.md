---
name: roomba-vllm-butler
overview: 在 Jetson Orin NX 上以 Roomba 为底盘构建家庭具身管家：本地 Ollama / vLLM 跑视觉模型（Qwen2.5-VL / Llama-3.2-Vision）做视觉理解，通过 WebRTC（视频）+ WebSocket（控制/遥测）+ MQTT（事件总线/任务）三协议分工，由调度器驱动定时巡视并与家庭任务管理服务双向同步。
todos:
  - id: p0_driver
    content: "P0: roomba_driver 包（OI 协议封装、Pydantic 模型、CLI 试跑方块）"
    status: completed
  - id: p1_gateway_ui
    content: "P1: gateway FastAPI WS + React 前端摇杆与遥测面板（复用 wesbos UI）"
    status: completed
  - id: p2_1_webrtc_pyav
    content: "P2.1: perception CameraSource (Synthetic/V4L2) + CameraVideoTrack(aiortc) + CameraFrameSource(vision adapter) + gateway /api/webrtc/offer + 前端 VideoPanel；single-viewer policy 防 aiortc 并发 segfault；C920 真机端到端验证（reports/perception/c920_real_world.md）"
    status: completed
  - id: p2_2_nvenc_optional
    content: "P2.2 (optional): GStreamer appsink → 自定义 MediaStreamTrack 喂 nvenc，仅在 CPU>60% 或延迟>300ms 时启动"
    status: pending
  - id: p3_vlm_ollama
    content: "P3: vlm_client + Ollama (gemma4:e2b/e4b) + VLMSession 跳帧 + gateway /ws/vision/stream + 前端 VisionPanel + agent 单步闭环（FrameBus + AgentService + /ws/agent/events + AgentPanel "Step now"）"
    status: completed
  - id: p3_5_vllm_optional
    content: "P3.5 (optional): 切 vLLM + Qwen2.5-VL-7B-AWQ 做性能优化"
    status: pending
  - id: p4_tasks_mqtt
    content: "P4: task_service + APScheduler + MQTT 总线，定时巡视闭环"
    status: pending
  - id: p5_full_ui
    content: "P5: 前端任务面板 + agent 对话 UI，与外部家庭任务系统对接"
    status: pending
isProject: false
---


# Roomba + Jetson + vLLM 家庭管家

## 1. 系统架构

```mermaid
flowchart LR
    subgraph Roomba["Roomba (6/7 系或 Create 2)"]
        OI["OI mini-DIN 7-pin<br/>TTL 5V 115200"]
    end
    subgraph Jetson["Jetson Orin NX 16GB"]
        Serial["USB-TTL<br/>(FTDI/CP2102)"]
        Cam["USB Camera<br/>(/dev/video0)"]
        Driver["roomba_driver<br/>asyncio + pyserial"]
        Perception["perception<br/>PyAV V4L2 (P2.1) → nvenc (P2.2)"]
        WebRTC["webrtc_publisher<br/>aiortc"]
        VLM["VLM 后端<br/>Ollama (P3) / vLLM (P3.5)"]
        Agent["agent_orchestrator<br/>LangGraph / 自研"]
        Gateway["gateway<br/>FastAPI + WS"]
        MQTTBridge["mqtt_bridge"]
    end
    Broker["MQTT Broker<br/>(Mosquitto)"]
    TaskMgmt["家庭任务管理服务<br/>(本仓库新增)"]
    UI["Web UI<br/>React + TS"]
    HA["Home Assistant /<br/>手机 App"]

    OI <--> Serial <--> Driver
    Cam --> Perception --> WebRTC
    Perception -- 关键帧 --> Agent
    Driver <--> Gateway
    Agent <--> VLM
    Agent <--> Driver
    Agent <--> MQTTBridge
    Gateway <--> UI
    WebRTC <--> UI
    MQTTBridge <--> Broker
    Broker <--> TaskMgmt
    Broker <--> HA
    TaskMgmt <--> Gateway
```

**协议分工**（按你确认的 split_clear 方案）：
- **WebRTC**：摄像头视频低延迟图传（P2.1 PyAV 软编 H.264 起步，P2.2 视性能再切 Jetson nvenc），未来可扩双向音频
- **WebSocket**：控制命令 + 实时遥测（沿用 wesbos 的 OI 字节协议风格，但升级为结构化 JSON）
- **MQTT**：事件/任务/状态总线，跨进程跨机器，与任务管理服务、HA、手机 app 互通

## 2. 硬件 BOM
- Jetson Orin NX 16GB + 载板（Seeed reComputer J401 / Yahboom 等）
- USB-TTL 模块：**FTDI FT232RL（务必跳线到 5V TTL）** 或 CP2102，**不要用 3.3V 版本**
- Roomba mini-DIN 7-pin 转杜邦线（TX→Jetson RX、RX→Jetson TX、GND 共地，VPWR 不接 Jetson）
- USB UVC 摄像头（推荐 1080p MJPG，如罗技 C920，或带 H.264 硬编码的型号）
- 可选：USB 麦克风/喇叭（为 WebRTC 双向音频预留）

## 3. 仓库布局（Monorepo）

```
roomba-vllm/
├── docker-compose.yml          # Jetson 上一键启动
├── .env.example                # 所有配置项集中（禁止硬编码）
├── pyproject.toml              # uv / poetry 管理 Python
├── packages/
│   ├── shared/                 # 共享 schema（Pydantic + 自动生成 TS）
│   │   └── schemas/{telemetry,command,task,patrol_report}.py
│   ├── roomba_driver/          # OI 协议封装
│   ├── perception/             # 摄像头 + WebRTC（参考 live-vlm-webui 的 PyAV→aiortc 模式）
│   │   ├── v4l2_track.py       #   V4L2VideoTrack(VideoStreamTrack)：av.open(/dev/video0, format='v4l2')
│   │   ├── webrtc_publisher.py #   FastAPI /webrtc/offer 端点 + RTCPeerConnection（server-as-publisher）
│   │   └── frame_fanout.py     #   同源 fan-out：WebRTC track + agent inbox queue（MediaRelay.subscribe）
│   ├── vlm_client/             # OpenAI 兼容客户端（vLLM/Ollama/NIM/云一份代码）
│   │   ├── service.py          #   骨架参考 NVIDIA-AI-IOT/live-vlm-webui vlm_service.py
│   │   ├── settings.py         #   api_base/model/prompt/max_tokens 走 .env
│   │   └── tools.py            #   function calling 工具：capture_frame / ask_vlm / report
│   ├── agent/                  # 巡视 / 任务执行编排
│   ├── gateway/                # FastAPI: WS + REST
│   ├── mqtt_bridge/            # paho-mqtt asyncio
│   └── task_service/           # 家庭任务管理（新设计）
└── web/                        # React + Vite + TS（保留 wesbos UI 灵感）
    └── src/{components,hooks,stores,api}
```

## 4. 关键模块设计

### 4.1 `roomba_driver`
- 复用 wesbos 在 [`controller/toESP32/index.html`](https://github.com/wesbos/roomba/blob/main/controller/toESP32/index.html) 里 `parseSensorPacket` 的 25 字节 packet 0 布局（Bumps、Wheeldrop、Cliff、Battery 等），但用 Python 的 `struct` 重写并用 Pydantic 模型导出
- OI 命令枚举：`START=128, SAFE=131, FULL=132, DRIVE=137, DRIVE_DIRECT=145, MOTORS=138, LEDS=139, SONG=140, PLAY=141, SENSORS=142, STOP=173`
- 高层 API：`drive(left_mm_s, right_mm_s)`、`stop()`、`request_sensors()`、`stream_sensors(rate_hz)`（异步生成器）
- 串口路径、波特率全部走 `pydantic-settings` 的 `RoombaSettings`，**严禁** `/dev/ttyUSB0` 写死

### 4.2 `perception` + WebRTC

经 NVIDIA-AI-IOT/live-vlm-webui 在 Jetson Orin r36.2.0 验证：1 路 720p 视频纯 PyAV 软编 + aiortc 默认 H.264 已可用，**P2 先软编起步，硬编留给 P2.2**。

**P2.1 已交付**（`packages/perception/`）：摄像头 single-source-of-truth + WebRTC 推流，CI/无摄像头机器与生产共享同一份代码。

- `camera.py` `CameraSource` ABC（kind/width/height/framerate + `frames()` async generator + `aclose()`），子类只关心解码
- `synthetic_camera.py` `SyntheticCameraSource` — fixture PNG 循环 + HUD 水印（帧号/挂表/标签），无摄像头时一切如常
- `v4l2_camera.py` `V4L2CameraSource` — `av.open("/dev/videoN", format="v4l2", options={...})`，blocking demux/decode 走 `loop.run_in_executor`，断流指数退避重连（1→2→4→8s）
- `track.py` `CameraVideoTrack(VideoStreamTrack)` — 单槽 latest-wins 队列（旧帧丢弃），`recv()` 用父类 `next_timestamp` 注入 90kHz PTS
- `frame_source_adapter.py` `CameraFrameSource(vision.FrameSource)` — VLM 适配器，按 `vlm_fps` pacing（默认 1.5fps），永远拿最新一帧；摄像头侧依然全 fps
- `host.py` `PerceptionHost` — 单例 owner：camera + 单 pump task + `aiortc.MediaRelay`（多浏览器 subscribe 用同一上游 track）+ VLM adapter；`evict_all_peers()` 实现 single-viewer policy
- `settings.py` `PerceptionSettings` — kind / device / width / height / framerate / pixel_format / synthetic_glob / synthetic_dwell_s / vlm_fps / reconnect_backoff_s 全 env

**Gateway 集成**（`packages/gateway/`）：

- `perception_host.py` — singleton accessor，与 `vision`/`agent` 同模式
- `webrtc.py` — `POST /api/webrtc/offer`（无 trickle ICE，server 端聚齐候选再 answer）+ `GET /api/webrtc/status`
- `vision.py` `_build_source()` — `VISION_SOURCE_KIND=camera`/`v4l2`/`synthetic_camera` 走 perception adapter，`fixture` 维持原行为
- `main.py` lifespan — `PerceptionHost.start()` 在 `VisionWorker.start()` 之前（vision 依赖 adapter）

**前端**（`web/src/components/VideoPanel.tsx`）：

- `RTCPeerConnection` `addTransceiver(video, recvonly)` → POST offer → setRemoteDescription
- `<video autoPlay playsInline muted>` srcObject 直接挂 `evt.streams[0]`
- 状态栏：peer 状态色码 / 源 kind / 分辨率 / 摄像头 fps / vlm fps / peers / delivered / dropped；reconnect 按钮
- 占据 App.tsx 顶部独立 panel，VISION/AGENT 网格在下

**Single-viewer policy**（重要）：

aiortc 1.14 + PyAV 16 + pylibsrtp 1.0 在 Python 3.14 / aarch64 上**两个并发 H.264/SRTP encoder 必 segfault**（reproducible，已隔离测试，单 peer 串行 N 次完全 OK）。`webrtc.py` 因此在每个 offer 进来时 `await host.evict_all_peers()` 先清空旧 peer 再 negotiate；语义自然——多开浏览器 = 后开者顶替前开者。等上游修复或切回 Python 3.12 再放开。

**同源 fan-out 现状**：

- `pump_loop` 一次 decode → 同时 push 给 `CameraVideoTrack`（WebRTC 用，30fps）+ `CameraFrameSource.publish()`（VLM 用，1.5fps）；两端各自 latest-wins，不堆积、不互相阻塞
- `MediaRelay` 只用来给多 PC subscribe 同一 video track（虽然现在 single-viewer 也只挂一份，但保留架构），不参与 VLM 流

**端到端验证**（synthetic 模式，无摄像头）：

- aiortc python client：单 peer × 3 次串行 = 41/40/39 frames（10 fps × 4s 每次），peers=1 无泄漏
- 并发 2 peer：第二个 offer 进入时第一个被 evict（client0=2 frames / client1=40 frames），无 segfault
- vite proxy E2E：WebRTC（40 frames 8s）+ `/ws/vision/stream`（102 token / 2 observation / 9 stats）+ `POST /api/agent/step` 三方并发跑 8-40s，gateway 无崩

**P2.2（optional）**：实测 CPU > 60% 或端到端延迟 > 300ms 再切 GStreamer appsink → 自定义 MediaStreamTrack 喂 nvenc H.264 NAL 单元

**真摄像头实测（Logitech C920 / Jetson UVC，详见 `reports/perception/c920_real_world.md`）**：

- 操作点：`PERCEPTION_KIND=v4l2 PERCEPTION_DEVICE=/dev/video0 PERCEPTION_WIDTH=640 PERCEPTION_HEIGHT=480 PERCEPTION_FRAMERATE=15 PERCEPTION_PIXEL_FORMAT=yuyv422`
- 走通：probe CLI 15.04fps、vision e2b 流式正确识别客厅场景、agent e4b 1 attempt 出 2 个 valid tool call（`ReportHazard(trip_hazard) + ReportObservation(living_room)`），换到洗衣区也是 1 attempt valid `ReportObservation(laundry_room)`
- 三大坑被 P2.1 实测踩出来并就地修了：
  - mjpeg / h264 input format 在 Jetson + PyAV 16.1 上 `av.open` 永远 hang —— 切回 `pixel_format=yuyv422` (`packages/perception/v4l2_camera.py`)
  - `V4L2CameraSource` 的 executor 里 `demux()` 不可中断，shutdown 时把 `/dev/video0` 锁死 —— `av.open(timeout=(4s, 2s))` + `av.error.TimeoutError` 当 soft slice 处理
  - uvicorn 默认 `--timeout-graceful-shutdown=None` 永等浏览器 keep-alive，lifespan teardown 不跑 —— launcher 默认带 `--timeout-graceful-shutdown 5`，README 已记
- e4b real-world `AGENT_MAX_TOKENS` 从 512 提到 **1024**：真实场景视觉信息更多，e4b thinking 烧完 512 还没出 tool call (`finish_reason=length`)
- 已知 native segfault：单 peer 跑 ~5min 仍有概率 SIGSEGV（aiortc 1.14 + PyAV 16 + pylibsrtp 1.0 在 Python 3.14 aarch64），生产建议走 systemd `Restart=on-failure`，camera FD kernel 自动收，重启后第一次 open 即成功（已实测）；长期解 P2.2 切 GStreamer + nvenc 或 venv 退到 Python 3.12
- 新增 `python -m perception {probe,capture}` CLI，与 `vlm_client` / `agent` 同款，未来 camera 调试有正经入口（替代散乱 smoke 脚本）

### 4.3 `vlm_client` + VLM 后端

**P3 默认 Ollama**——NVIDIA 在 Jetson 验证的稳态路径，避开 vLLM aarch64 自编译坑；P3.5 切 vLLM + NVIDIA 预编容器 `ghcr.io/nvidia-ai-iot/vllm:gemma4-jetson-orin`（自带 `--reasoning-parser gemma4 --tool-call-parser gemma4`）做 throughput 优化。

**模型选型决策**（横评 + tool-calling 双 spike 已验证，详见 `reports/vlm/MODELS.md`）：

| 角色 | 模型 | 占用 | 入口 |
| --- | --- | --- | --- |
| 巡视主力 + agent tool calling | `gemma4:e4b` | ~9 GB | `analyze_image_with_tools` |
| 快速观察 / 高频探测 | `gemma4:e2b` | ~7 GB | `analyze_image`（不挂 tool） |

`qwen2.5vl:*` 已淘汰（中英混杂 / 首帧 167s 抖动），`gemma3:12b` 退作 baseline。

**`vlm_client` 抽象**：`AsyncOpenAI(base_url=..., api_key="EMPTY")` 一份代码同时支持 Ollama / vLLM / NIM / 云 API，运行时切换只改 `.env`。

**已交付** `packages/vlm_client/`：

- `settings.py` — `VLMSettings(BaseSettings)`，全 env 化无硬编码
- `service.py` — `VLMService.analyze_image / analyze_image_with_tools / list_models / health`，返回 `VLMResult` 或 `VLMToolResult`（含解析过的 `tool_calls` + `parse_error`）
- `service.py` — **streaming**：`stream_tokens` (低层 `AsyncIterator[str]`) + `analyze_image_streaming` (带 `on_token` 回调 / FTL 指标 / `VLMStreamResult`)，自动桥接 ollama Gemma 4 的 `delta.reasoning` thinking 流
- `session.py` — **`VLMSession` 跳帧锁**：`submit_frame()` 非阻塞，VLM 忙就直接 drop（不排队），`SessionStats(submitted/processed/dropped/last_ftl)` 可观测，pattern 同 `live-vlm-webui`
- `tools.py` — pydantic `ReportObservation / ReportHazard / RequestHelp` 单一 source of truth，自动转 OpenAI tool schema；`PATROL_SYSTEM_PROMPT` 同处
- `bench.py` — 横评（同步 + streaming 两套），输出 markdown
- `__main__.py` — CLI `probe / list / describe / bench / tools-probe / bench-streaming / demo-live`

**Live 推理实测**（`reports/vlm/bench_stream_*.md`、`demo_live_*.log`）：

- gemma4:e2b warm FTL **0.7-1.0s** / tok/s **21-23**；e4b warm FTL **0.8-1.2s** / tok/s **14**
- `demo-live` 5fps × 25s = 124 frame submitted → 6 processed / 118 dropped (95.2%)，0 失败 — 视频侧不堵塞
- 结论：单 VLM 实例上 **"live" = 1s 内吐第一个 token + 跳帧不堆积**，不是 30 fps 同步推理

**P3.6 已交付**：gateway 端到端推 `WS /ws/vision/stream` + 前端 `<VisionPanel>` 实时显示
- 新增 `packages/vision/`：`FrameSource` ABC + `FixtureFrameSource` + `VisionWorker`（粘 source × VLMSession × callbacks）+ `VisionSettings`
- `shared/schemas/vision.py`：`VisionMessage = token | started | observation | stats` 单一 source of truth
- `gateway/vision.py`：`VisionHost` 单例 worker + `VisionBroadcaster`（per-client bounded queue，token 可丢、observation/stats 不可丢）
- `web/src/components/VisionPanel.tsx`：实时 token 流 + 上一条 observation（含 reasoning 折叠面板）+ stats strip（FTL/total/drop%）
- demo-live CLI 已重构复用 `VisionWorker`，frame loop / drop logic 全包内单点维护，无重复代码
- 端到端验证：`uvicorn gateway.main:app` + vite dev → 浏览器立刻看到 token 流出，无需摄像头

**P3.7 已交付**：agent 单步闭环 `frame → ask_vlm_with_tools → ValidatedReport → WS event`，零硬件依赖
- `vision/frame_bus.py`：`FrameBus` latest-only pub/sub；`VisionWorker` 把每帧发布给 bus，agent 拿最新帧不会拿到陈旧的（相机死了能 reject）
- `shared/schemas/agent.py`：`AgentEvent = step_started | tool_call | step_done | step_failed` union；`tool_call` 自带 `valid` + `validation_error`，前端能直接渲染失败原因
- `packages/agent/`：`AgentService.step_once()`（带 retry：第一次 attempt 没拿到 valid tool call 就用 stronger prompt 再问一次，e4b 偶尔漏 `severity` 的兜底）+ `FrameProvider`/`StaticFrameProvider`/`FrameBusProvider` ABC + `EventSink`/`RingBufferEventSink`/`FanoutEventSink` ABC（MQTT 后续 drop-in）+ `AgentSettings`（interval/model/prompt 全 env）+ CLI `python -m agent step --image=...`
- `gateway/agent.py`：`AgentHost` 单例 + `AgentBroadcaster`（per-client bounded queue，agent 事件低频不丢）+ `WS /ws/agent/events`（带 ring buffer 回放）+ `POST /api/agent/step`（手动触发）+ `GET /api/agent/recent`/`status`
- `web/src/components/AgentPanel.tsx`：每 step 一张卡，"step now" 按钮、attempt/duration/model 元数据、tool_call 高亮（valid 绿 / invalid 红 + validation_error 提示）、JSON 参数 pretty print
- 端到端验证：浏览器 → vite proxy → gateway POST → agent.step_once → ollama → tool_call → WS fan-out → AgentPanel 卡片实时刷新，retry 也能在前端看到 `attempt 2`

**triple-spike 暴露的设计兜底**（已落实进 agent 层）：

- e4b 漏字段 → `AgentSettings.max_retries=1` + 第二次 attempt 注入 "fill EVERY required field" 提示，验证有效（spike 实测 ocr_card.png 第一次失败，第二次 valid）
- e2b 复杂 prompt 卡 length → `AgentSettings.max_tokens=512` 默认，且 vision worker 用更短的 prompt 走 free text 不挂 tool
- 模型 swap 抢 GPU → 生产期建议 `VISION_MODEL=AGENT_MODEL`（同模型走 ollama 内部 queue，无 swap）；架构允许差异化但要付出 swap 代价

### 4.4 `agent`（巡视编排）

**P3.7 已交付 single-step 骨架**（详见上面 P3.7 段）；P4 在此基础上挂调度 + MQTT。

- 当前能力：`AgentService.step_once(trigger)`：从 `FrameBus.snapshot()` 拿最新帧 → `VLMService.analyze_image_with_tools(PATROL_TOOL_MODELS)` → 每个 tool_call 走 pydantic 校验 → 失败重试一次（更强 prompt）→ 通过 `FanoutEventSink([RingBuffer, WSBroadcaster])` 发 `AgentEvent`
- 触发：`POST /api/agent/step`（手动）、`AGENT_INTERVAL_S>0` 时后台 periodic loop（与手动共享一把 step lock，互斥不会并发）
- 工具集（pydantic models in `vlm_client/tools.py`）：`ReportObservation` / `ReportHazard` / `RequestHelp`（function calling JSON schema 自动生成）；下阶段加 `drive_forward(distance_mm)` / `rotate(deg)` / `stop()` / `query_tasks(room?)`
- 待 P4 接入：APScheduler（cron 触发 patrol_routes）+ MQTT `home/butler/patrol/report`（新增 `MqttEventSink(EventSink)` drop-in 即可，无需改 service）+ LangGraph 多步状态机（plan → drive → observe → loop）

### 4.5 `gateway`
- FastAPI，三类路由：
  - `WS /ws/control`：上行命令（结构化 JSON，不再裸字节，但保留 `raw_oi: [int]` 兼容原 wesbos 协议）
  - `WS /ws/telemetry`：下行高频遥测（10Hz 传感器、电池、agent 状态）
  - `REST /api/tasks`、`/api/patrols`、`/api/agent/chat`
- 前端凭据走 JWT，配置项走 `GatewaySettings`

### 4.6 `task_service`（一起设计的家庭任务管理）
- 数据模型：`Task(id, title, room, schedule_cron, success_criteria, assignee)`、`PatrolReport(id, started_at, observations[], task_results[])`
- 存储：SQLite + SQLAlchemy（家庭场景足够，后续可换 Postgres）
- **既是 MQTT 客户端**（订阅 `home/butler/patrol/report`、发布 `home/tasks/updated`），**也提供 REST**给 web UI 和 agent
- 与 agent 解耦：agent 启动时 `query_tasks()` 拉取，巡视完通过 MQTT 回填

## 5. 前端（保留并升级 wesbos 设计）

参考 wesbos 的赛博朋克风 UI（摇杆、传感器面板、命令控制台），改造点：
- 顶部加 **WebRTC `<video>`** 实时画面（替代原本无视频的版面）
- 摇杆 `Joystick` 组件直接复用 wesbos 那个 (left, right) 算法，但 onMove 改为发结构化 JSON：`{ type: "drive_direct", left, right }`
- 新增三个 Tab：`手动控制`（保留原 UI）/ `任务面板`（CRUD + 巡视计划）/ `Agent 对话`（聊天框 + 巡视报告流）
- 状态用 Zustand，WebSocket 用 `react-use-websocket`
- API 类型：`openapi-typescript` 从 FastAPI schema 自动生成，**杜绝前后端类型漂移**

## 6. 配置与"反屎山"原则（贴合你的 user rule）

- 全部 host/port/path/model_name/baudrate/cron 走 `.env` + `pydantic-settings`，每个包一个 `Settings` 子类
- 巡视点、房间地图、任务模板放 `config/patrol_routes.yaml`，**不嵌进代码**
- 假数据只在 `tests/fixtures/` 出现一次，由 fixture 工厂复用，**禁止在多处复制粘贴 mock**
- 提供 `seed_demo.py` 一次性灌示例数据，跑测试不依赖

## 7. 部署
- `docker-compose.yml` 在 Jetson 上跑 5 个服务：`mosquitto`、`ollama`（或 P3.5 切 `vllm`）、`gateway`、`agent`、`task_service`；`roomba_driver` 与 `perception` 因要访问 `/dev/ttyUSB0` 和 `/dev/video0`，跑成 `network_mode: host` + `privileged: true` 的容器或 systemd 服务（compose 模式参考 NVIDIA-AI-IOT/live-vlm-webui `docker/docker-compose.yml` 的 `ollama-jetson-orin` profile）
- **镜像 base**（参考 live-vlm-webui `Dockerfile.jetson-orin` 的 apt 清单）：
  - `gateway` / `perception` / `agent` 用 `nvcr.io/nvidia/l4t-base:r36.2.0` + Python 3.10 + libav* / libsrtp2 / libopus / libvpx 头文件（约 1GB）
  - 仅 `vllm`（如走 P3.5）用更重的 `nvcr.io/nvidia/l4t-jetpack:r36.x`（约 10GB）
  - `ollama` 直接拉官方镜像 `ollama/ollama:latest`
- 一条 `make up` 起全栈

## 8. 分阶段交付
- **P0** ✅ 完成：USB-TTL 接线 + `roomba_driver` 跑通 drive/sensors，CLI `beep/drive/stream` 可用
- **P1** ✅ 完成：gateway `WS /ws/control` + `WS /ws/telemetry` + serial REST + 前端 Joystick / Mode / Motors / Sensor / Console / SerialPicker（等价 wesbos 原版功能 + 结构化协议）
- **P2.1** ✅ 完成（synthetic + Logitech C920 真机均跑通）：`packages/perception/` 双 source + `CameraVideoTrack` + `CameraFrameSource` + gateway `/api/webrtc/offer` + 前端 `VideoPanel` + `python -m perception` CLI；C920 端到端 vision + agent + WebRTC 三路并发，agent 单次出多个 valid tool call；single-viewer policy + V4L2 timeout/cancel + uvicorn graceful shutdown 三大 fix；known native segfault 写进 `reports/perception/c920_real_world.md`，生产用 systemd auto-restart 兜
- **P2.2** (optional)：实测 CPU/延迟超阈值时切 GStreamer + nvenc
- **P3** ✅ 完成：Ollama + `gemma4:e4b/e2b` 选型 + `vlm_client` 完整骨架 + `vision_worker` + `agent` 单步闭环（FrameBus + AgentService + retry + WS/REST + AgentPanel）；六 spike（横评 / tool-probe / streaming / live-demo / vision-e2e / agent-e2e）全通过
- **P3.5** (optional)：切 vLLM + Qwen2.5-VL-7B-AWQ 性能优化
- **P4**：task_service + 调度器 + MQTT 总线，跑通"晚上 9 点自动巡视客厅 → 检查任务 → 上报"完整闭环
- **P5**：前端任务面板 + agent 对话 UI，与你的家庭任务管理项目对接

## 9. 参考项目

- **NVIDIA-AI-IOT/live-vlm-webui**（Apache-2.0）— Jetson 上验证过的 aiortc + OpenAI-compat VLM 客户端参考实现：
  - `src/live_vlm_webui/vlm_service.py` → 我们 `packages/vlm_client/service.py` 骨架
  - `src/live_vlm_webui/video_processor.py` → 抽帧调度 + PTS 延迟监控 + zero-copy 透传
  - `src/live_vlm_webui/rtsp_track.py` → `V4L2VideoTrack` 模式参考（把 RTSP 源换成 v4l2）
  - `src/live_vlm_webui/gpu_monitor.py` → 跨平台 GPU/VRAM/CPU 监控（NVML + jetson-stats），可移植到我们前端"系统状态卡"
  - `docker/Dockerfile.jetson-orin` → Jetson 镜像 apt 清单（libav* / libsrtp2 / libopus / libvpx）
  - `docker/docker-compose.yml` → `ollama-jetson-orin` profile compose 模板
  - **关键差异**：它是浏览器 webcam 上行（`pc.on("track")`），我们是 Jetson 主动 publish（`pc.addTrack(V4L2VideoTrack(...))`）
- **wesbos/roomba** — 原 OI 协议字节布局参考（已迁移到 `roomba_driver/parser.py`），UI 赛博朋克风格延续到 `web/src/components/`

