---
name: roomba-vllm-butler
overview: 在 Jetson Orin NX 上以 Roomba 为底盘构建家庭具身管家：本地 vLLM 跑 Qwen2.5-VL-7B 做视觉理解，通过 WebRTC（视频）+ WebSocket（控制/遥测）+ MQTT（事件总线/任务）三协议分工，由调度器驱动定时巡视并与家庭任务管理服务双向同步。
todos:
  - id: p0_driver
    content: "P0: roomba_driver 包（OI 协议封装、Pydantic 模型、CLI 试跑方块）"
    status: pending
  - id: p1_gateway_ui
    content: "P1: gateway FastAPI WS + React 前端摇杆与遥测面板（复用 wesbos UI）"
    status: pending
  - id: p2_webrtc
    content: "P2: perception + aiortc WebRTC 推流，前端 <video> 接入"
    status: pending
  - id: p3_vllm
    content: "P3: vLLM 服务化 Qwen2.5-VL-7B-AWQ，agent 调通 capture_frame→ask_vlm 单步闭环"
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
        Perception["perception<br/>GStreamer + nvenc"]
        WebRTC["webrtc_publisher<br/>aiortc"]
        VLM["vllm_server<br/>Qwen2.5-VL-7B-AWQ"]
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
- **WebRTC**：摄像头视频低延迟图传（H.264 via Jetson nvenc），未来可扩双向音频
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
│   ├── perception/             # 摄像头 + WebRTC
│   ├── vlm_client/             # vLLM OpenAI 兼容客户端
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
- GStreamer pipeline：`v4l2src ! nvvidconv ! nvv4l2h264enc ! rtph264pay`
- `aiortc` 做信令（WebSocket），SDP 走 gateway 的 `/webrtc/offer` 端点
- 同步从同一帧抽取 JPEG 关键帧推到 `agent`（`asyncio.Queue`），避免重复解码

### 4.3 `vlm_server`（vLLM）
- vLLM 在 Jetson aarch64 需自己编译；推荐 Qwen2.5-VL-7B-Instruct-AWQ 4bit 起步（约 6GB 显存），日常稳定
- 暴露 OpenAI 兼容 `/v1/chat/completions`，端口 / 模型名走 `.env`
- 若 vLLM 编译困难，方案 B 用 **MLC-LLM** 或 **llama.cpp** 跑 Qwen2.5-VL，在 `vlm_client` 抽象层无感切换

### 4.4 `agent`（巡视编排）
- 状态机 / LangGraph 编排：`idle → planning → patrolling → observing → reporting → docking`
- 工具集（function calling）：
  - `drive_forward(distance_mm)` / `rotate(deg)` / `stop()`
  - `capture_frame()` → JPEG bytes
  - `ask_vlm(image, question)` → 结构化 JSON（房间名、整洁度评分、检测到的违规项）
  - `query_tasks(room?)` → 当前应完成任务列表
  - `report(patrol_report)` → 通过 MQTT `home/butler/patrol/report` 发布
- 调度：APScheduler（cron 表达式存任务管理 DB），触发 `patrol_routes` 中定义的巡视点序列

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
- `docker-compose.yml` 在 Jetson 上跑 5 个服务：`mosquitto`、`vllm`、`gateway`、`agent`、`task_service`；`roomba_driver` 与 `perception` 因要访问 `/dev/ttyUSB0` 和 `/dev/video0`，跑成 host network 的容器或 systemd 服务
- 镜像 base：`nvcr.io/nvidia/l4t-jetpack:r36.x`（vLLM/CUDA 用），Python 服务用 `l4t-base` 派生
- 一条 `make up` 起全栈

## 8. 分阶段交付
- **P0**：USB-TTL 接线 + `roomba_driver` 跑通 drive/sensors，CLI 能让 Roomba 走方块
- **P1**：gateway WS + 前端摇杆/遥测面板（最小 MVP，等价于 wesbos 原版功能）
- **P2**：摄像头 + WebRTC 推流，前端能看到画面
- **P3**：vLLM 起服务，agent 能 `capture_frame → ask_vlm → 文字描述` 单步打通
- **P4**：task_service + 调度器 + MQTT 总线，跑通"晚上 9 点自动巡视客厅 → 检查任务 → 上报"完整闭环
- **P5**：前端任务面板 + agent 对话 UI，与你的家庭任务管理项目对接

