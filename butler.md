# Frostoria — Butler Integration (Roomba + Jetson + 本地 VLM)

> 把家庭具身管家（Roomba 底盘 + Jetson Orin NX + Ollama/vLLM 视觉模型）作为 Frostoria 的"边缘智能体"接入。本文档对齐云端（FastAPI + Next.js）与边缘端（Jetson 上的 `roomba-edge`）两边的契约：数据模型、协议分工、API、MQTT topic、配置项、部署拓扑。
>
> 配套阅读（已 locked，请勿在此文档里重复定义）：
> - 决策基础：[`DECISIONS.md`](./DECISIONS.md)
> - 信息架构：[`IA.md`](./IA.md)（决定 butler 子页挂在 Sanctuary 段）
> - 家庭等级：[`FAMILY-LEVELING.md`](./FAMILY-LEVELING.md)（决定 butler 是 Lv N 解锁的内容）
> - 双语策略：[`I18N.md`](./I18N.md)
> - 后端模型：[`BACKEND-MODEL.md`](./BACKEND-MODEL.md)（butler 表照其规范扩展）
> - API 契约：[`API-CONTRACTS.md`](./API-CONTRACTS.md)（butler 路由作为新增章节挂上）
> - 前端架构：[`FRONTEND-ARCHITECTURE.md`](./FRONTEND-ARCHITECTURE.md)
>
> 反向参考（边缘端代码灵感）：
> - [`NVIDIA-AI-IOT/live-vlm-webui`](https://github.com/NVIDIA-AI-IOT/live-vlm-webui) — Jetson 上验证过的 aiortc + OpenAI-compat VLM 客户端骨架
> - [`wesbos/roomba`](https://github.com/wesbos/roomba) — OI 字节协议解析参考、UI 灵感

---

## 1. Status & scope

| 字段 | 取值 |
|---|---|
| 版本 | v1（此文档随 v1 实装）|
| 阶段 | E1 设计冻结（本文档） → E2-E4 实装（详见 §20）|
| 目标家庭硬件 | Jetson Orin NX 16GB + Roomba 6/7 系（OI 协议）+ UVC 摄像头 |
| 目标家庭网络 | 普通家用宽带，**不要求公网 IP**，**不要求开入站端口** |
| Frostoria 已有依赖 | FastAPI 后端、Postgres、Redis、Aris/Lumina/Chronos、LLM provider 抽象、quest_logs 完成闭环 |
| 新增云组件 | 1 个新 Provider（`local-vllm`）、1 套 butler 路由、4 张表、1 套 MQTT topic 命名空间、1 个 EMQX broker、3 个前端页面 |
| 不在本期范围 | SLAM 自主建图（v1 用预录路径）、双向音频、家庭外可达控制（v1 仅同 LAN/VPN 内浏览器可控） |

`isProject: false`：此功能算 Frostoria 的子模块，不是独立产品。

---

## 2. Architectural decisions（本期 locked）

> 顺承 [`DECISIONS.md`](./DECISIONS.md) 已有的 5 条，下面 6 条只在 butler 范围内生效。

### B1 — 复用 Quest，不再造 task_service

> 边缘端原计划里的 `task_service`（SQLite + Task CRUD + PatrolReport）整个删除。

家庭"任务"的真身就是 Frostoria 的 `quests` + `quest_logs`。Butler 的"巡视检查"只是在现有 Quest 模型上扩两个枚举值：

- `quests.category` 加 `'patrol'`
- `quests.verification_kind` 加 `'butler_patrol'`

这样 Mana / XP / 解锁 / 双语 / 家庭隔离 / 审计 一整套机制零代码复用。**在 Jetson 上不持有任何任务定义副本。**

### B2 — Aris 视觉验证统一入口

视觉判定永远走 `app.services.verification.aris.verify_quest_evidence(...)`。本地 Ollama / vLLM 通过新增 LLM provider `local-vllm` 接入 Frostoria 的 `LLM_VISION_PROVIDER` 路由。`verify_quest_evidence` 的实现一行不改。

### B3 — 三协议各司其职（EMQX 上云后版本）

| 信道 | 协议 | 拓扑 |
|---|---|---|
| 实时视频 | **WebRTC** | Jetson ↔ Browser 端到端 P2P；Frostoria 仅做 SDP 信令 |
| 同步控制（摇杆/急停）+ 当前会话遥测 | **WebSocket**（Browser ↔ Backend ↔ MQTT） | 浏览器到后端 WSS，后端把命令翻译成 MQTT publish，遥测从 MQTT 订阅再前推到 WSS |
| 异步事件总线（设备生命周期、巡视报告、解锁广播、跨进程跨端） | **MQTT 5.0**（EMQX 阿里云托管/自建） | 多订阅者：backend、browser、HA、手机 app、第三方都可挂 |
| Backend → 设备的 VLM 推理调用 | **MQTT 5.0 Request/Response** 或 **VPN 直连 OpenAI 兼容 HTTP** | 见 §10，两条路都支持 |
| 配对/路线 CRUD/管理性 REST | **HTTPS REST** | 浏览器与 Jetson 双方都用，幂等 |

> 比起边缘端原文里的 "MQTT 跨机器" 朴素描述，这里把 **同步通道（控制/遥测）** 和 **异步通道（事件总线）** 切开：joystick 走 WSS 是因为延迟敏感且只在用户在场时发生，事件总线走 MQTT 是因为多订阅者 + 持久化 + LWT 死活检测都是 MQTT 原生强项。

### B4 — Jetson 仅出站连接

Jetson 不开任何入站端口（除非家庭 LAN 内浏览器要直连 WebRTC，那走 STUN）。所有云↔边都是 Jetson 主动出站：

- MQTT over TLS（8883）到 EMQX
- HTTPS 到 Frostoria backend（拉路线、上传 OSS 等）
- WebRTC 信令也走 HTTPS

云端访问 Jetson 内 vLLM/Ollama 的两条路：
- **方案 A（推荐 v1）**：MQTT request/response，无需打洞
- **方案 B**：Jetson 拉一条 frp / cloudflared 反向隧道，backend 直接 HTTP 调本地 OpenAI-compat 端点

### B5 — Butler 不是 Familiar，是设备

Roomba 在数据建模上是一台 `butler_devices` 行，不是 `familiars` 行。原因：
- Familiar 是抽象游戏概念（多个、可孵化、有 mood/resonance）
- Butler 是物理硬件（一台、绑定到一台 Jetson、有固件版本/序列号/电量）

但在 UI 文案上可以保留奇幻包装：界面叫 "**Hearth Butler · 炉边管家**"，内部表叫 `butler_devices`。

### B6 — 配置外部化原则（贴你 user rule）

任何在两侧出现的 host/port/path/model/cron/threshold 都走 `pydantic-settings` 或 Frostoria 的 `system_settings` 表（已支持运行时热更）。**Jetson 上唯一硬编码的是物理路径**（`/dev/ttyUSB0`、`/dev/video0`），其它一律从 Frostoria 拉。

---

## 3. Topology

```mermaid
flowchart LR
    subgraph Cloud["阿里云 ECS — frostoria.cn"]
        FB["Frostoria Backend<br/>FastAPI + Postgres + Redis"]
        FF["Frostoria Frontend<br/>Next.js 15"]
        NG["Nginx (TLS)"]
        EMQX["EMQX 5.x<br/>MQTT 5.0 over TLS :8883<br/>+ MQTT-over-WSS :8084"]
        FB -.-> EMQX
    end

    subgraph Home["家：Jetson Orin NX 16GB"]
        DR["roomba_driver<br/>(OI 串口)"]
        PER["perception<br/>P2.1 PyAV V4L2 → aiortc<br/>P2.2 GStreamer + nvenc (option)"]
        VLM["VLM 后端<br/>P3 Ollama (llama3.2-vision/qwen2.5vl)<br/>P3.5 vLLM Qwen2.5-VL-7B-AWQ (option)"]
        AGT["butler_agent<br/>(LangGraph 巡视编排)"]
        RT["device_runtime<br/>统一 MQTT 客户端 + WSS 客户端 + 健康监控"]
        DR <--> AGT
        PER --> AGT
        AGT -. "本地 OpenAI<br/>HTTP 127.0.0.1" .-> VLM
        AGT <--> RT
    end

    subgraph User["用户终端"]
        BR["浏览器<br/>Sanctuary > Butler"]
        HA["Home Assistant /<br/>手机 App（可选订阅方）"]
    end

    Roomba["Roomba"] <--> DR
    Cam["UVC 相机"] --> PER

    RT <==>|"MQTT 5.0 / TLS<br/>事件总线 + VLM 反向 RPC"| EMQX
    BR <==>|"HTTPS / WSS<br/>页面 + 同步控制"| NG
    NG --> FB
    NG --> FF
    BR <==>|"MQTT-over-WSS（订阅事件）"| EMQX
    BR -. "WebRTC SRTP P2P" .- PER
    HA <==>|"MQTT 5.0 / TLS"| EMQX
```

---

## 4. Protocol matrix

> 三大协议 + 一条 REST，每条信道明确一个用途。如果一个新需求要在两条信道上都跑，**先确认它是不是真的需要双工**——99% 的情况下挑一条就够。

| # | 信道 | 谁发 → 谁收 | 用途 | 延迟预算 | QoS / 可靠性 | 可见性 |
|---|---|---|---|---|---|---|
| 1 | **WebRTC** | Jetson `perception` → Browser | H.264 视频流（P2.1 软编 / P2.2 nvenc） | 端到端 < 300ms | UDP，丢包重传 | 仅当 Guardian 打开 Live View 时建立 |
| 2 | **WSS（同步）** | Browser ↔ Frostoria Backend | 摇杆命令、急停、当前会话遥测显示 | < 100ms | TCP，会话粘 backend 实例 | 单 Tab 单连接 |
| 3 | **MQTT cmd** | Backend → Device | 把摇杆命令翻译成 `cmd/drive`、调度命令 `cmd/patrol/start` | < 200ms | QoS 0（drive 短暂） / QoS 1（patrol/config）| 总线可见，便于 HA 联动 |
| 4 | **MQTT events** | Device → Backend / Browser / HA | 设备上线、电量、巡视进度、observation 上报、错误 | 异步 | QoS 1，events 持久化 | 总线可见 |
| 5 | **MQTT VLM RPC** | Backend → Device → Backend | Aris 跨家调用 Jetson VLM（仅 §10 方案 A）| < 5s 单次 | QoS 1 + Response Topic + Correlation Data | 总线可见 |
| 6 | **HTTPS REST** | Browser ↔ Backend ↔ Device | 配对、路线 CRUD、巡视历史读取、文件上传到 OSS | < 500ms | TCP，幂等 | API doc |

> "总线可见" = 任意有 ACL 的订阅者（HA、手机 App、IT 调试工具）都能挂上去看。这是 MQTT 相比 WSS 的核心价值。

---

## 5. Tenancy & device identity

### 5.1 标识

| 实体 | 主键格式 | 例子 | 备注 |
|---|---|---|---|
| `butler_devices.id` | ULID（沿用 Frostoria 全局规范） | `01HF7K3M2N4PQR9STUVWXYZA0B` | 公开 ID |
| MQTT clientId | `dev-{family_id}-{device_id}` | `dev-01HFAM-01HDEV` | EMQX ACL 通配主体 |
| 浏览器 MQTT clientId | `web-{user_id}-{rand6}` | `web-01HUSR-aB3kQ7` | 多 Tab 不同 rand |
| 服务端 MQTT clientId | `frostoria-backend-{pod_id}` | `frostoria-backend-pod-1` | 共享订阅用 |

### 5.2 Device pairing 流程

```mermaid
sequenceDiagram
    participant G as Guardian Browser
    participant FB as Frostoria Backend
    participant J as Jetson<br/>device_runtime

    G->>FB: POST /api/v1/butler/devices/pair<br/>{nickname: "客厅管家"}
    FB-->>G: { code: "BTLR-7Q2X-9KLM",<br/>  expiresAt, brokerUrl, brokerCa }
    G->>J: 操作员手动输入 code（CLI / 二维码）
    J->>FB: POST /api/v1/butler/devices/enroll<br/>{ code, fingerprint, hwInfo }
    FB-->>J: { deviceId,<br/>  apiToken (长寿命 JWT),<br/>  mqttUsername, mqttPasswordJwt,<br/>  mqttClientId, ... }
    J->>EMQX: CONNECT clientId=dev-FID-DID<br/>username=device:DID password=<JWT>
    EMQX-->>J: CONNACK
    J->>EMQX: SUB frostoria/families/FID/butler/devices/DID/cmd/+
    J->>EMQX: PUB .../events/online (retain, LWT->offline)
    FB->>G: SSE/MQTT push: device.online
```

- **Pair code**：6 字符 base32（去歧义字母）+ 8 位组校验，5 分钟一次性 TTL
- **API token / MQTT password**：同一份 JWT，subject = `device:{did}`，claims 含 `fam`, `did`, `cap`（capabilities），无失效（撤销靠 deny-list redis 表）
- **指纹绑定**：`fingerprint = sha256(sn || mac || tpm_eks_pubkey)`，第一次 enroll 后必须一致；换主板要走 unpair → pair 流程

### 5.3 三类主体的最小权限

| 主体 | API token | MQTT 可发布 | MQTT 可订阅 | DB 可写 |
|---|---|---|---|---|
| Device | 长寿命 JWT，scope=`butler:device` | 仅 `frostoria/families/{fam}/butler/devices/{did}/events/+` | 仅 `frostoria/families/{fam}/butler/devices/{did}/cmd/+` | 仅 `patrol_runs` / `patrol_observations` 自家行 |
| Guardian Browser | 现有 Cookie JWT | `frostoria/families/{fam}/butler/web/{uid}/cmd/+`（少量场景） | `frostoria/families/{fam}/butler/+/events/+` | 现有权限不变 |
| Seeker Browser | 同上，role=seeker | 无 | 同上（只读） | 现有 |
| Backend | 服务凭据 | 任意 `frostoria/...` | 任意 `frostoria/...` | 全 |
| HA / 手机 App | 家庭专用 JWT（在 settings 里申请） | 受限 | 受限 | 无 |

EMQX 5 的 ACL 用 `${clientid}` 占位符即可一条规则覆盖全设备：

```
allow publish   ${clientid}      frostoria/families/${client_attrs.fam}/butler/devices/${client_attrs.did}/events/#
allow subscribe ${clientid}      frostoria/families/${client_attrs.fam}/butler/devices/${client_attrs.did}/cmd/#
```

`client_attrs.fam` / `client_attrs.did` 由 EMQX 的 JWT auth plugin 从 token claims 自动注入，**不需要每台设备配置一条 ACL**。

---

## 6. 数据模型 — 新增 4 张表 + 2 个枚举值

> 一律按 [`BACKEND-MODEL.md`](./BACKEND-MODEL.md) §2 规范：ULID 主键、`family_id` 强租户、双语 JSONB、enum 用 VARCHAR + CHECK、审计列三件套。

### 6.1 `butler_devices`

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | `VARCHAR(26)` PK | ULID |
| `family_id` | FK→families | 租户 |
| `kind` | `VARCHAR(32)` CHECK | `'roomba_jetson_orin'` 起步，未来可扩 |
| `nickname` | `VARCHAR(64)` | 用户起的名字（"客厅炉边"） |
| `display_name` | `JSONB` Bilingual | UI 默认展示名（hatch 时灌种子，可改） |
| `fw_version` | `VARCHAR(32)` | device_runtime 上报 |
| `fingerprint` | `VARCHAR(64)` | 防换硬件 |
| `capabilities` | `JSONB` | `{video: true, audio: false, drive: true, vlm_local: true, vlm_models: ["qwen2.5vl:7b"]}` |
| `paired_at` | `TIMESTAMP` | |
| `last_seen_at` | `TIMESTAMP` | online 推断窗口 |
| `online` | `BOOLEAN` | 由 LWT 翻 |
| `auth_token_hash` | `VARCHAR(64)` | sha256 of device JWT，撤销用 |
| `revoked_at` | `TIMESTAMP?` | 软撤 |
| 审计列 | | |

约束：`uq_butler_devices_family_id_nickname`（同家不重名）。

### 6.2 `patrol_routes`

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | ULID PK | |
| `family_id` | FK | |
| `name` | `JSONB` Bilingual | |
| `description` | `JSONB` Bilingual | |
| `waypoints` | `JSONB` | 数组，元素 `{order, room_slug, dwell_s, look_directions[], pre_action?}` |
| `quest_filter` | `JSONB?` | `{categories: ["patrol", "living-room"], tags: ["evening_check"]}` 用于自动匹配本路线能验证哪些 quest |
| `default_cron` | `VARCHAR(64)?` | 定时表达式（TZ=family.timezone）； null = 仅手动 |
| `enabled` | `BOOLEAN` DEFAULT true | |
| `min_family_level` | `INT` DEFAULT 1 | 解锁门槛 |
| 审计列 | | |

> `room_slug` 来自 `map_nodes` 的 slug（如果该家庭已建立映射），否则是自由文本。这给后期"地图节点 ↔ 真实房间"的映射留扩展位。

### 6.3 `patrol_runs`

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | ULID PK | |
| `family_id` | FK | |
| `device_id` | FK→butler_devices | |
| `route_id` | FK→patrol_routes | |
| `status` | `VARCHAR(16)` CHECK | `'pending'\|'running'\|'succeeded'\|'partial'\|'failed'\|'aborted'` |
| `triggered_by` | `VARCHAR(16)` CHECK | `'schedule'\|'manual'\|'quest'\|'agent'` |
| `triggered_by_user_id` | FK→users? | |
| `source_quest_log_id` | FK→quest_logs? | 当 `triggered_by='quest'` |
| `started_at` | `TIMESTAMP?` | |
| `finished_at` | `TIMESTAMP?` | |
| `summary` | `JSONB?` | `{rooms_visited, observations_made, quests_satisfied, mana_awarded}` |
| `error` | `JSONB?` | `{code, message_bilingual, stack?}` |
| 审计列 | | |

索引：`ix_patrol_runs_family_id_started_at desc`。

### 6.4 `patrol_observations`

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | `BIGSERIAL` PK | 高频写，沿用 ledger 风格的数字主键 |
| `patrol_run_id` | FK→patrol_runs | |
| `family_id` | FK→families | 反范式，方便分区/审计 |
| `waypoint_index` | `INT` | |
| `room_slug` | `VARCHAR(64)` | |
| `captured_at` | `TIMESTAMP` | |
| `frame_url` | `VARCHAR(512)?` | OSS URL；可按 `VERIFICATION_FRAME_RETAIN_DAYS` 自动清 |
| `frame_byte_size` | `INT` | |
| `aris_verdict` | `VARCHAR(16)?` | `'approved'\|'insufficient'\|'contradicted'\|'error'` |
| `aris_confidence` | `FLOAT?` | |
| `aris_rationale` | `JSONB?` Bilingual | |
| `aris_provider` | `VARCHAR(32)?` | 实际跑判定的 provider slug，便于审计是否走了本地 |
| `satisfied_quest_log_ids` | `JSONB` | 数组，记录本次帧让哪些 quest_log 完成了 |
| `meta` | `JSONB?` | `{lighting, motion_blur, agent_note, ...}` |

索引：`ix_patrol_observations_patrol_run_id_waypoint_index`，`ix_patrol_observations_family_id_captured_at desc`。

### 6.5 Quest 表枚举增量

```python
# app/models/quest.py
QUEST_CATEGORIES = (..., "patrol")  # +1
VERIFICATION_KINDS = (..., "butler_patrol")  # +1
```

并给 `quests` 表加一列：

```python
butler_meta: Mapped[dict | None] = mapped_column(JSON, nullable=True)
# {room_slug: "living-room", min_resolution: "720p",
#  required_tags: ["plant_alive", "table_clear"],
#  prefer_route_id?: "01HBR..." }
```

这是唯一一处 Quest 表的扩展。

### 6.6 Alembic 迁移

新增一个 `0011_butler.py`（如果中间还有别的 phase 加表，则顺延）。**不要改老迁移**。脚本顺序：
1. `quests` 加 `butler_meta` 列、扩 `category` / `verification_kind` 的 CHECK
2. 创建 `butler_devices`
3. 创建 `patrol_routes`
4. 创建 `patrol_runs`
5. 创建 `patrol_observations`
6. seed `unlock_catalog` 新增 4 行（butler_pairing、route_slot_2/3、voice_dialogue）

测试：
- 在 SQLite + Postgres 双引擎跑 forward + backward 一遍（沿用 `tests/migration` 风格）
- 加一个 `tests/integration/test_butler_routers.py`

---

## 7. REST API contract additions

> 顺承 [`API-CONTRACTS.md`](./API-CONTRACTS.md) §0 的所有约定（ULID、Cookie 鉴权、`X-Frostoria-Locale-Resolved`、Problem+JSON 错误、双语字段 Bilingual）。

完整 OpenAPI 由 backend 自动产出，前端用 `openapi-typescript` 生成 `frontend/src/lib/api/types.gen.ts`。**不要在两边手写一遍 schema**。

### 7.1 端点清单

```
# --- 设备配对（Guardian only）---
POST   /api/v1/butler/devices/pair                  生成一次性 pair code
POST   /api/v1/butler/devices/enroll                设备用 code 换长寿命 JWT（无需登录）
GET    /api/v1/butler/devices                       本家庭设备列表
GET    /api/v1/butler/devices/{id}                  单台详情（capabilities / online / fw）
PATCH  /api/v1/butler/devices/{id}                  改 nickname / display_name
DELETE /api/v1/butler/devices/{id}                  撤 token + 解除配对

# --- 巡视路线 CRUD（Guardian only）---
GET    /api/v1/butler/patrols/routes
POST   /api/v1/butler/patrols/routes
GET    /api/v1/butler/patrols/routes/{id}
PATCH  /api/v1/butler/patrols/routes/{id}
DELETE /api/v1/butler/patrols/routes/{id}

# --- 巡视触发与查询（both roles）---
POST   /api/v1/butler/patrols/runs                  手动触发 { routeId, deviceId }
GET    /api/v1/butler/patrols/runs                  历史，?status=&deviceId=&from=&to=
GET    /api/v1/butler/patrols/runs/{id}             详情，含 observations 数组
POST   /api/v1/butler/patrols/runs/{id}/abort       Guardian only

# --- WebRTC 信令（同步，Guardian only，需在线设备）---
POST   /api/v1/butler/devices/{id}/webrtc/offer     浏览器 SDP offer，返回 server answer 或异步触发
POST   /api/v1/butler/devices/{id}/webrtc/ice       浏览器 ICE candidate 转发
GET    /api/v1/butler/devices/{id}/webrtc/turn      返回 TURN/STUN 凭据（短期 HMAC）

# --- VLM 设置（Guardian only，写入 system_settings）---
GET    /api/v1/butler/vlm/settings
PATCH  /api/v1/butler/vlm/settings                  { provider, baseUrl, model, ... }
POST   /api/v1/butler/vlm/test                      跑一个 1×1 像素的 ping，返回延迟 + 模型版本
```

### 7.2 关键 schema（节选，TS 版自动生成）

```python
# backend/app/schemas/butler.py（节选）
class WaypointIn(CamelModel):
    order: int
    room_slug: str
    dwell_s: int = Field(ge=1, le=60)
    look_directions: list[Literal["forward", "left", "right", "up"]] = ["forward"]
    pre_action: Literal["none", "rotate_360"] = "none"

class CreatePatrolRouteRequest(CamelModel):
    name: Bilingual
    description: Bilingual
    waypoints: list[WaypointIn] = Field(min_length=1, max_length=20)
    quest_filter: dict | None = None
    default_cron: str | None = None
    min_family_level: int = 1

class TriggerPatrolRequest(CamelModel):
    route_id: str
    device_id: str | None = None  # null = pick first online device
    note: str | None = None

class PatrolObservationOut(CamelModel):
    id: int
    waypoint_index: int
    room_slug: str
    captured_at: datetime
    frame_url: str | None
    aris_verdict: Literal["approved", "insufficient", "contradicted", "error"] | None
    aris_confidence: float | None
    aris_rationale: Bilingual | None
    aris_provider: str | None
    satisfied_quest_log_ids: list[str]

class PatrolRunOut(CamelModel):
    id: str
    family_id: str
    device_id: str
    route: PatrolRouteSummaryOut  # nested
    status: Literal["pending", "running", "succeeded", "partial", "failed", "aborted"]
    triggered_by: Literal["schedule", "manual", "quest", "agent"]
    triggered_by_user_id: str | None
    source_quest_log_id: str | None
    started_at: datetime | None
    finished_at: datetime | None
    summary: PatrolSummaryOut | None
    observations: list[PatrolObservationOut]
```

错误 code 加到现有 `errors.json` 双语包：

| code | 含义 |
|---|---|
| `BUTLER_DEVICE_OFFLINE` | 设备当前不在线（last_seen_at 超阈） |
| `BUTLER_DEVICE_BUSY` | 已有 patrol_run 在跑 |
| `BUTLER_NO_DEVICE` | 家庭未配对任何设备 |
| `BUTLER_PAIR_CODE_INVALID` | 配对码失效或不匹配 |
| `BUTLER_ROUTE_LOCKED` | 家庭等级未到 |
| `BUTLER_VLM_UNREACHABLE` | 后端调本地 VLM 超时/失败 |

---

## 8. WebSocket channels

WSS 仅承担**同步、浏览器在场**的两件事：实时控制 + 当前会话遥测显示。两条线复用一个 endpoint，按子协议分流：

```
WSS /ws/v1/butler/{device_id}/control          子协议: butler.control.v1
WSS /ws/v1/butler/{device_id}/telemetry        子协议: butler.telemetry.v1
```

> **跨家庭隔离**：连接时校验 cookie JWT 的 family_id 必须匹配 `device_id` 所属家庭，否则 4403 关闭。

### 8.1 控制信道帧（浏览器 → backend）

```ts
type ControlFrame =
  | { type: "drive_direct"; left: number; right: number; ts: number }   // wesbos 协议
  | { type: "drive_arc"; velocity: number; radius: number; ts: number }
  | { type: "stop"; ts: number }
  | { type: "estop"; ts: number }                                       // 优先级最高
  | { type: "led"; color: "red"|"green"|"blue"|"off"; intensity?: number }
  | { type: "song"; song_id: number };
```

backend 收到后立即转换成 MQTT publish：

```
PUB frostoria/families/{fam}/butler/devices/{did}/cmd/drive
{ "type": "drive_direct", "left": 200, "right": -200, "issued_at": "...", "issued_by_user_id": "01HUSR..." }
```

### 8.2 遥测信道帧（backend → 浏览器）

backend 维护一个共享订阅 `$share/web/frostoria/families/+/butler/devices/+/events/telemetry`，收到 device 上报的遥测就 fan-out 到当前持有 WS 的浏览器（按 family_id + device_id 路由）。

```ts
type TelemetryFrame = {
  ts: number;
  battery_pct: number;
  charging: boolean;
  pose: { x: number; y: number; theta_deg: number };
  velocity: { left_mm_s: number; right_mm_s: number };
  bumps: { left: boolean; right: boolean };
  cliff: { fl: boolean; fr: boolean; bl: boolean; br: boolean };
  wheeldrop: boolean;
  agent_state: "idle"|"patrolling"|"observing"|"reporting"|"docking";
  vlm: { is_processing: boolean; last_latency_ms?: number; avg_latency_ms?: number };
  cpu_pct?: number;
  vram_used_mb?: number;
};
```

频率：手动控制时 10 Hz，agent 自主巡视时 1 Hz（device 端自己降频，省带宽）。

### 8.3 backoff & 重连

浏览器侧用 `react-use-websocket`，重连指数退避（500ms × 2^n，cap 30s）。后端心跳 ping 间隔 25s（< Nginx 默认 60s 超时）。

---

## 9. MQTT (EMQX) topic catalog

### 9.1 命名规则

```
frostoria / families / {family_id} / butler / {scope} / {entity_id} / {direction} / {topic_name}

scope     ∈ devices | web | server
direction ∈ events  | cmd
```

例：

- `frostoria/families/01HFAM/butler/devices/01HDEV/events/telemetry`
- `frostoria/families/01HFAM/butler/devices/01HDEV/cmd/patrol/start`
- `frostoria/families/01HFAM/butler/web/01HUSR_aB3kQ7/cmd/test_emit`（罕见，调试）

### 9.2 完整主题表

| Topic | 方向 | QoS | Retain | 发送方 | 订阅方 |
|---|---|---|---|---|---|
| `.../devices/{did}/events/online` | up | 1 | **yes**, **LWT→offline** | device | backend, web |
| `.../devices/{did}/events/heartbeat` | up | 0 | no | device | backend |
| `.../devices/{did}/events/telemetry` | up | 0 | no | device | `$share/web/...` |
| `.../devices/{did}/events/observation` | up | 1 | no | device | backend, web |
| `.../devices/{did}/events/patrol_run` | up | 1 | no | device | backend, web |
| `.../devices/{did}/events/error` | up | 1 | yes (until ack) | device | backend, web |
| `.../devices/{did}/cmd/drive` | down | 0 | no | backend | device |
| `.../devices/{did}/cmd/estop` | down | 1 | no | backend | device |
| `.../devices/{did}/cmd/patrol/start` | down | 1 | no | backend (scheduler / API) | device |
| `.../devices/{did}/cmd/patrol/abort` | down | 1 | no | backend | device |
| `.../devices/{did}/cmd/quests_synced` | down | 1 | **yes** | backend | device |
| `.../devices/{did}/cmd/config` | down | 1 | **yes** | backend | device |
| `.../devices/{did}/cmd/vlm_infer` | down | 1 | no, w/ Response Topic | backend | device |
| `.../devices/{did}/cmd/vlm_infer/{req_id}/reply` | up | 1 | no | device | backend (single subscriber) |
| `frostoria/families/{fam}/butler/server/events/unlock_announce` | down | 1 | yes | backend | web (UI 庆祝动画) |

### 9.3 Payload 编码

- 全部 **JSON UTF-8**（图像帧 base64 太重，走 OSS URL 引用）
- payload Schema 与 Pydantic / OpenAPI 同源：把 `app/schemas/butler_mqtt.py` 里的 dataclass 塞进 backend，**不要**在 Jetson 重写一份；通过 `openapi-typescript` 也生成给前端

```python
# backend/app/schemas/butler_mqtt.py（节选）
class DeviceOnlineEvent(BaseModel):
    type: Literal["online"] = "online"
    fw_version: str
    capabilities: dict
    started_at: datetime
    ip: str | None = None  # 仅 LAN，不外泄

class TelemetryEvent(BaseModel):
    type: Literal["telemetry"] = "telemetry"
    ts: datetime
    battery_pct: float
    charging: bool
    pose: PoseData
    velocity: VelocityData
    bumps: BumpsData
    cliff: CliffData
    wheeldrop: bool
    agent_state: AgentState
    vlm: VlmStatus
    cpu_pct: float | None = None
    vram_used_mb: float | None = None
```

Jetson 用 `paho-mqtt`（同步） 或 `aiomqtt`（asyncio 友好），**反序列化用同一个 `BaseModel.model_validate(json_str)`**。

### 9.4 EMQX 部署模式

| 选项 | 适用 | 备注 |
|---|---|---|
| **EMQX Serverless（阿里云市场）** | MVP 推荐 | 按连接数计费，免运维 TLS |
| **EMQX 企业版自建在 ECS** | 设备数 > 200 | docker compose 加一个 service，挂同一个 Nginx 做 TLS termination |
| **VerneMQ / Mosquitto** | 不推荐 | 缺 ACL 模板 + JWT plugin，写死人 |

EMQX 配置文件由 ansible 模板渲染，敏感部分（JWT 公钥、内置用户）从 ENV 注入，模板路径建议：

```
playbooks/frostoria/templates/emqx/
├── auth_jwt.conf.j2          # 共用 JWT_SECRET
├── acl_butler.conf.j2        # ${client_attrs.fam} 等占位
└── listeners.conf.j2         # 8883 (mqtts)、8084 (mqtt-over-wss)、本地 1883 关闭
```

如果选 Serverless，则只需要把 EMQX dashboard 里的 JWT key 设为 Frostoria `JWT_SECRET`，ACL 通过 dashboard 手动贴 4 行模板即可。

---

## 10. VLM routing（Aris ↔ 本地 Ollama / vLLM）

### 10.1 Provider 注册

新增 `app/llm/providers/local_vllm.py`：

```python
# backend/app/llm/providers/local_vllm.py
from openai import AsyncOpenAI
from app.config import settings
from app.llm.base import LLMProvider, ChatRequest, ChatResponse

class LocalVllmProvider(LLMProvider):
    slug = "local-vllm"
    supports_vision = True
    supports_streaming = True

    def __init__(self) -> None:
        self.default_model = settings.LOCAL_VLLM_MODEL
        self._client = AsyncOpenAI(
            base_url=str(settings.LOCAL_VLLM_BASE_URL),
            api_key=(settings.LOCAL_VLLM_API_KEY.get_secret_value()
                     if settings.LOCAL_VLLM_API_KEY else "EMPTY"),
            timeout=settings.LOCAL_VLLM_TIMEOUT_S,
        )

    async def chat(self, request: ChatRequest) -> ChatResponse:
        # 用与 OpenAIProvider 一样的转换逻辑（也覆盖 vision parts）
        ...

    async def aclose(self) -> None:
        await self._client.close()
```

注册：

```python
# backend/app/llm/registry.py
_PROVIDER_PATHS["local-vllm"] = "app.llm.providers.local_vllm:LocalVllmProvider"
```

`Settings` 增量：

```python
LOCAL_VLLM_BASE_URL: AnyHttpUrl | None = None      # http://wg-jetson:11434/v1（直连）
                                                    # 或 mqtt://device:DID/v1（走 MQTT 桥）
LOCAL_VLLM_MODEL: str = "qwen2.5vl:7b"
LOCAL_VLLM_API_KEY: SecretStr | None = None        # vLLM --api-key
LOCAL_VLLM_TIMEOUT_S: float = 30
```

> 由于已经接入 `system_settings` 的 `evict_provider_cache`（见 `backend/app/main.py`），改 `LLM_VISION_PROVIDER` / `LOCAL_VLLM_*` 任意一个，下次 Aris 调用就会用新连接，**不需要重启**。

### 10.2 两种到达 Jetson VLM 的路径

#### 方案 A — MQTT Request/Response（推荐 v1，无需打洞）

`LOCAL_VLLM_BASE_URL=mqtt://emqx/families/{fam}/butler/devices/{did}/v1`，新写一个 `MqttOpenAITransport`，把 OpenAI HTTP 请求翻译成一条 MQTT publish + 一条 reply 订阅：

```mermaid
sequenceDiagram
    participant Aris as Backend Aris
    participant T as MqttOpenAITransport
    participant E as EMQX
    participant J as Jetson runtime
    participant V as Local Ollama

    Aris->>T: chat(ChatRequest with image)
    T->>E: PUB cmd/vlm_infer<br/>props: response_topic, correlation_data
    E->>J: deliver
    J->>V: HTTP /v1/chat/completions
    V-->>J: response JSON
    J->>E: PUB cmd/vlm_infer/{req}/reply
    E->>T: deliver
    T-->>Aris: ChatResponse
```

后端侧用 `asyncio.Future` 表挂起 await，超时（默认 30s）抛 `LLMTimeoutError`，已有错误转 Problem+JSON 流程。Jetson 侧 `device_runtime.handle_vlm_infer(payload)` 转发给本地 Ollama 即可。

**优点**：Jetson 完全不开端口；EMQX 已经在线；天然带 ACL 隔离不同家庭。
**缺点**：每次 Aris 推理多 1 跳（< 30ms），多模态大 payload 走 MQTT 也 OK，但建议 > 1 MB 的图片走 OSS 引用。

#### 方案 B — VPN / 反向隧道直连 HTTP

WireGuard / Tailscale / cloudflared / frpc。`LOCAL_VLLM_BASE_URL=http://10.0.0.5:11434/v1`。最简单的代码路径（OpenAI SDK 原生工作），但需要运维一套隧道。

**两条路 backend 配一边即可**——`MqttOpenAITransport` 与 `httpx.AsyncClient` 在 `LocalVllmProvider` 里通过 base_url scheme 自动二选一。

### 10.3 Aris 调用结构不变

```python
# backend/app/services/verification/aris.py（已有，无需修改）
result = await verify_quest_evidence(
    quest_title=...,
    verification_prompt=...,
    user_narrative=...,
    images=[ImagePart(url=oss_url)],   # 帧上传到 OSS 后传 URL
    locale=ctx.locale,
)
```

只要 `LLM_VISION_PROVIDER=local-vllm`，整个 council → provider → 本地 VLM 的链路自动连起来。

### 10.4 模型选择策略（运行时可改）

| 场景 | 默认 | 备注 |
|---|---|---|
| Aris 巡视照判定 | `local-vllm` slug, model = `qwen2.5vl:7b` | 中文场景首选；`llama3.2-vision:11b` 备选 |
| Lumina 文本对话 | 全局 `LLM_PROVIDER`（可云可本地） | 文字模型走云通常更便宜 |
| Chronos 总结 | 同上 | |
| 验证用照片不在巡视产线（用户手机上传） | 仍走 `LLM_VISION_PROVIDER` | 这里 v1 也可以走云模型，避免家里没设备时无 Aris 可用 |

> 边缘端原计划里的 NVIDIA API Catalog 兜底（`https://integrate.api.nvidia.com/v1`）在 Frostoria 这边相当于"再注册一个 provider slug `nvidia-nim`"，与 `local-vllm` 平行。如果家里的 Jetson 离线，可以在 `system_settings` 里临时切到 `nvidia-nim`。

---

## 11. Patrol → Quest 自动闭环

### 11.1 Sequence

```mermaid
sequenceDiagram
    autonumber
    participant Sched as Backend Scheduler<br/>(arq job)
    participant E as EMQX
    participant Dev as Jetson<br/>device_runtime
    participant AGT as butler_agent
    participant CAM as perception
    participant VLM as Local Ollama
    participant API as Frostoria REST
    participant Aris as Aris service
    participant QC as quest.completion

    Sched->>API: 找到所有 default_cron 命中此分钟的 routes
    Sched->>API: 创建 patrol_run(status=pending,<br/>triggered_by=schedule)
    Sched->>E: PUB cmd/patrol/start { run_id, route, quest_filter }
    E->>Dev: deliver
    Dev->>AGT: dispatch start_patrol(run_id, route)
    AGT->>API: POST patrol_runs/{run_id}/start (status->running)

    loop 每个 waypoint
        AGT->>Dev: drive_to(room_slug)
        AGT->>CAM: dwell(dwell_s)
        CAM-->>AGT: best_frame.jpg
        AGT->>API: PUT 直传 OSS（预签名 URL）<br/>得 frame_url
        AGT->>API: POST patrol_runs/{rid}/observations<br/>{ waypoint_index, room_slug, frame_url }
        API->>API: 找出 in_progress &<br/>verification_kind='butler_patrol' &<br/>butler_meta.room == room_slug 的 quest_logs
        loop 每个候选 quest_log
            API->>Aris: verify_quest_evidence(prompt, [ImagePart(url)])
            Aris->>VLM: chat (走 LocalVllmProvider, MQTT 或 HTTP)
            VLM-->>Aris: { verdict, confidence, rationale }
            opt is_approved
                API->>QC: complete_quest_log(qlog_id)
                QC-->>API: CompletionResult (mana/xp/unlocks)
                API->>E: PUB server/events/unlock_announce ...
            end
        end
        API-->>AGT: { satisfied_quest_log_ids: [...] }
        AGT->>E: PUB events/observation { obs_id, satisfied: [...] }
    end

    AGT->>API: POST patrol_runs/{rid}/finish (status=succeeded/partial)
    AGT->>E: PUB events/patrol_run { rid, summary }
    Dev->>API: 自动按 IDLE 巡航到 dock
```

要点：

- **真正的 quest 完成走 `complete_quest_log`**，跟人手动完成走同一条路径，所以 mana/xp/解锁/通知/audit 全免改
- **`verify_quest_evidence` 一行不改**，就因为 LocalVllmProvider 在 LLM 抽象底下
- **Jetson 上不持有 quest 表副本**：每次 patrol 启动，backend 在 `cmd/patrol/start` payload 里把当前应满足的 `quest_log_ids` + `prompt` 灌进去；Jetson 跑完上报，backend 再二次校对（防止设备过期数据偷跑）

### 11.2 调度

后端用 `arq`（已在 `pyproject.toml` 里）。新增一个定时 job：

```python
# backend/app/workers/jobs.py
async def trigger_due_patrols(ctx):
    now = utc_now()
    for route in await list_enabled_cron_routes():
        if cron_matches(route.default_cron, now, tz=route.family.timezone):
            device = await pick_online_device(route.family_id)
            if not device:
                await notify_guardians(route.family_id, "BUTLER_DEVICE_OFFLINE")
                continue
            run = await create_patrol_run(...)
            await mqtt_publish(f".../devices/{device.id}/cmd/patrol/start", {...})
```

`arq_settings.cron_jobs` 注册每分钟 tick。**不要**在 Jetson 上跑 cron——单点真相在云。

### 11.3 错误降级

| 场景 | 行为 |
|---|---|
| Aris 调用超时 / 5xx | 该 observation `verdict='error'`，本次 quest 不完成，下一次巡视再试 |
| Aris 连续 3 次 error | 该 device 上的下一次 patrol 先做 `vlm/test` ping，仍失败则推送通知给 Guardian |
| Jetson 中途掉线（LWT 触发） | `patrol_run.status='failed'`，`error.code='DEVICE_DISCONNECTED'`；observations 已上报的保留 |
| 抢占式手动控制 | 浏览器发 `cmd/estop`，agent 收到立即取消当前 patrol，`status='aborted'` |

---

## 12. Frontend IA additions

> 严格遵守 [`IA.md`](./IA.md) Decision 2：不新增第四段顶层 nav。Butler 归 **Sanctuary**。

### 12.1 路由

| 路径 | 页面 | 角色 |
|---|---|---|
| `/[locale]/sanctuary/butler` | Live View（WebRTC + 摇杆 + 系统状态卡）| both（仅 Guardian 可控制）|
| `/[locale]/sanctuary/butler/devices` | 设备列表 + 配对入口 | guardian |
| `/[locale]/sanctuary/butler/routes` | 巡视路线 CRUD | guardian |
| `/[locale]/archives/patrols` | 巡视历史，单次详情 | both |
| `/[locale]/archives/patrols/{runId}` | 单次巡视的所有 observation + 关联 quest 完成 | both |

### 12.2 Sidebar 增量

按 `IA.md` §"Sanctuary sidebar"，给两种角色都加一项：

```
🤖 Butler   /sanctuary/butler
```

Guardian 角色额外露出 `/sanctuary/butler/devices` 和 `/sanctuary/butler/routes`（折叠在 Butler 二级里，或单独列出，看现有 sidebar 组件能力）。

Archives 段加：

```
🚶 Patrol Log   /archives/patrols
```

### 12.3 复用组件

- 摇杆：从 wesbos 的 (left, right) 算法 fork 一个 `<Joystick>`（`frontend/src/components/butler/joystick.tsx`），onMove 发结构化 `ControlFrame`
- WebRTC 视频：`<LiveView deviceId>`，内部用 `RTCPeerConnection` + `useEffect`，挂 `track` 到 `<video autoPlay playsInline muted />`
- 系统状态卡：照搬 `live-vlm-webui` 的 `gpu_monitor.py` 数据结构，但前端只画图，**真值由 device 通过 telemetry 上报**，不要在浏览器里轮询 Jetson
- WSS 连接：用现有 `useWebSocket` hook（如果还没有就抽一个出来），自动挂 family/device 维度

### 12.4 i18n

新增两个文件，按 [`I18N.md`](./I18N.md) 规范：

```
frontend/messages/en/butler.json
frontend/messages/zh/butler.json
```

key namespace 顶级 `butler.*`：`butler.live.title`、`butler.devices.pair.cta`、`butler.routes.empty`、`butler.errors.*` 等。后端 Bilingual 字段（如 `display_name`、`route.name`）由后端给两段，前端按当前 locale 选。

---

## 13. Family Level unlocks

> 顺承 [`FAMILY-LEVELING.md`](./FAMILY-LEVELING.md) 的 max-utilization 原则。Butler 是**后期内容**，作为 Era 2 → Era 3 的过渡奖励：

| Level | unlock_id | 类型 | 效果 |
|---|---|---|---|
| 8 | `butler_pairing` | `device_kind` | 解锁 "Pair a Hearth Butler" 入口；Sanctuary > Butler 显示 |
| 12 | `patrol_route_slot_2` | `cosmetic` | 第二条巡视路线槽 |
| 16 | `patrol_quest_category` | `quest_category` | Guardian 创建 Quest 时多一个 "Patrol Verification" 选项 |
| 18 | `patrol_route_slot_3` | `cosmetic` | 第三条巡视路线槽 |
| 22 | `butler_voice_dialogue` | `cosmetic` | 启用双向音频（v2 才实装） |
| 28 | `multi_butler` | `device_kind` | 解锁第二台 device 配对（v2） |

新建 `backend/seeds/butler_unlocks.yaml`（或追加到现有 `unlock_catalog.yaml`），按双语 + payload 规范。

> 这给商品化预埋好了梯度：Lv 8 之前家庭体验纯软件，到了 Lv 8 才有"硬件入场"的仪式感。

---

## 14. 边缘端运行时（Jetson 侧 monorepo）

### 14.1 项目位置

新建一个 ansible playbook + 子项目：

```
ansible-infra/
├── playbooks/
│   ├── frostoria/                 # 现有
│   └── roomba_edge/               # 新增
│       ├── deploy.yml             # 推到 home_devices inventory
│       ├── docker-compose.yml     # Jetson 上 4 个本地容器
│       ├── templates/
│       │   ├── device.toml.j2     # 物理路径 + Frostoria URL + EMQX URL
│       │   ├── pairing-bootstrap.sh.j2
│       │   └── systemd/
│       │       └── roomba-edge.service.j2
│       ├── vars/main.yml
│       └── README.md
└── inventory/
    └── home/
        └── hosts.yml              # 新增 home_devices 组
```

**注意**：roomba-edge 的 Python 源码放哪是另一个问题（独立 git repo 还是 monorepo 的 subtree）。我建议独立 repo `roomba-edge`，ansible 用 `git` module 拉到 Jetson 上。

### 14.2 边缘端组件

```
roomba-edge/
├── pyproject.toml                  # uv 管理
├── docker-compose.yml              # 4 个容器，仅 listen 127.0.0.1
│   ├── ollama / vllm
│   ├── perception                  # GStreamer + aiortc
│   ├── device_runtime              # MQTT + WSS-rev + driver host
│   └── (mosquitto 不需要——MQTT 已在云上)
├── packages/
│   ├── roomba_driver/              # P0 ✅
│   ├── perception/                 # P2.1 + P2.2
│   ├── vlm_client/                 # 仅本地用，调本地 Ollama
│   ├── butler_agent/               # 巡视编排
│   └── device_runtime/             # ★ 把 driver+perception+agent 的所有对外通信收敛到这里
│       ├── mqtt.py                 # aiomqtt 客户端，topic 全表订阅
│       ├── api_client.py           # frostoria REST 封装
│       ├── pairing.py              # 配对码兑换
│       ├── webrtc_signaling.py     # 接 backend POST 转发到 perception
│       ├── vlm_bridge.py           # 接 cmd/vlm_infer → 本地 OpenAI client
│       └── settings.py             # pydantic-settings
├── config/
│   └── device.toml                 # 一份，由 ansible 渲染
└── tests/
```

### 14.3 边缘端 Settings（**这是 Jetson 上唯一的 .env**）

```toml
# /etc/roomba-edge/device.toml（由 ansible 模板生成）
[hardware]
roomba_serial_path = "/dev/ttyUSB0"   # 物理硬件
roomba_baudrate = 115200
camera_path = "/dev/video0"
camera_resolution = "1280x720"
camera_framerate = 30

[platform]
# 配对完成后存在这里，pairing.py 把 device_id + jwt 写进来
device_id = ""
api_token = ""

[platform.frostoria]
base_url = "https://frostoria.example.com"

[platform.mqtt]
host = "mqtt.frostoria.example.com"
port = 8883
tls = true
ca_cert_path = "/etc/roomba-edge/ca.pem"

[vlm]
backend = "ollama"                    # ollama | vllm | nim
base_url = "http://127.0.0.1:11434/v1"
model = "qwen2.5vl:7b"
api_key = "EMPTY"
timeout_s = 30

[runtime]
log_level = "INFO"
mqtt_keepalive_s = 30
heartbeat_interval_s = 15
```

> **巡视路线、cron、阈值、quest 列表全部不在这里**——它们是 Frostoria 拉下来的、随时可被云端 retain 消息覆盖的内容。device.toml 只放"换硬件就要改"的东西。

### 14.4 systemd / Docker

两条路。生产推荐 systemd（`/dev/ttyUSB0` 权限单纯）：

```ini
# /etc/systemd/system/roomba-edge.service
[Unit]
After=network-online.target docker.service ollama.service
Requires=docker.service

[Service]
Type=simple
User=roomba
ExecStart=/usr/bin/uv run --directory /opt/roomba-edge python -m device_runtime
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Ollama / vLLM / perception 仍可在 Docker 里跑（GPU passthrough）。`device_runtime` 跑在主机上更轻。

---

## 15. Configuration matrix（双方各自 .env 列表）

### 15.1 Frostoria backend 增量

加进 `backend/.env.example` + `playbooks/frostoria/.env.example` + `vars/main.yml` + `templates/.env.j2` + `docker-compose.yml`：

| 变量 | 默认值 | 用途 |
|---|---|---|
| `LOCAL_VLLM_BASE_URL` | `(空)` | `http://wg-jetson:11434/v1` 或 `mqtt://emqx/families/{fam}/butler/devices/{did}/v1` |
| `LOCAL_VLLM_MODEL` | `qwen2.5vl:7b` | 调试切 `llama3.2-vision:11b` |
| `LOCAL_VLLM_API_KEY` | `EMPTY` | vLLM `--api-key` 用 |
| `LOCAL_VLLM_TIMEOUT_S` | `30` | |
| `MQTT_BROKER_URL` | `mqtts://localhost:8883` | EMQX 入口；prod 走 `mqtts://emqx.frostoria.example.com:8883` |
| `MQTT_BACKEND_USERNAME` | `frostoria-backend` | |
| `MQTT_BACKEND_PASSWORD` | `(SecretStr)` | |
| `MQTT_TOPIC_PREFIX` | `frostoria` | 隔离测试环境时改 `frostoria-staging` |
| `BUTLER_PAIR_CODE_TTL_S` | `300` | 5 分钟 |
| `BUTLER_DEVICE_HEARTBEAT_TIMEOUT_S` | `60` | 超此值标记 offline |
| `BUTLER_PATROL_RUN_MAX_DURATION_S` | `1800` | 30 分钟，超时强制 abort |

### 15.2 Jetson `device.toml`

见 §14.3 一份。**无重复字段**。

### 15.3 EMQX 配置（cloud-side）

按 §9.4，把 `playbooks/frostoria/templates/emqx/` 三个模板渲染上去；`docker-compose.yml` 加一个 `emqx` service（如不用 Serverless）。

### 15.4 用户 rule 落地：**没有任何配置在源码里硬编码**

| 类别 | 来源 | 反例（**禁止**） |
|---|---|---|
| 硬件路径 | Jetson `device.toml` | `serial.Serial("/dev/ttyUSB0", 115200)` |
| Broker 地址 | Backend env / Jetson toml | `client.connect("mqtt.example.com")` |
| 模型名 | Backend `system_settings` | `model="qwen2.5vl:7b"` |
| 巡视路线 | Backend `patrol_routes` 表 | `WAYPOINTS = [...]` 在 .py 里 |
| 阈值 | Backend `Settings` | `if confidence > 0.75:` |
| Topic 前缀 | Backend env | `topic = f"frostoria/..."` |

---

## 16. Bilingual content

> 复用 [`I18N.md`](./I18N.md) 的 catalog vs user content 规则。

| 字段 | 类型 | 规则 |
|---|---|---|
| `butler_devices.display_name` | catalog-ish | 装上时种 `{en, zh}`，用户改名只改一种语言时另一种保留旧值 |
| `patrol_routes.name` / `description` | user content | 单语，按家庭 default_locale；前端不翻 |
| `patrol_observations.aris_rationale` | LLM 输出 | Aris persona prompt 已经要求 "use locale of prompt"；当前家庭 locale 决定，存单语 |
| 错误码 i18n key | i18n | `errors.butler.*` |
| 巡视报告标题 | catalog seed | "Evening Living Room Patrol" / "傍晚客厅巡视" 都种到 `butler_unlocks.yaml` 的示例 patrol_route 行 |

---

## 17. Security & secrets

### 17.1 凭据生命周期

| 凭据 | 哪里生成 | 哪里存 | 轮换 |
|---|---|---|---|
| 设备 pair code | backend，UUID4 → base32 | redis（5 分钟 TTL）+ device 屏幕展示 | 一次性 |
| 设备 JWT (API + MQTT) | backend，HS256 用 `JWT_SECRET` | Jetson `device.toml`（0600） | unpair → repair |
| MQTT JWT 秘钥 | backend `JWT_SECRET`（共享） | EMQX dashboard 中加载 | 跟 JWT_SECRET 同步轮 |
| OSS 上传预签名 URL | backend，每帧一个 | 临时 URL，5 分钟过期 | 每帧重签 |
| WebRTC TURN 凭据 | backend HMAC 短期 | 浏览器内存 | 每 TURN 会话 |

### 17.2 防御

- **设备 token 撤销**：`butler_devices.revoked_at` 一旦写值，backend 把 token JTI 写入 redis deny-list；EMQX 用 webhook ACL 在 CONNECT 时 check。**不能等 JWT 过期**因为我们用长寿命 token。
- **跨家攻击**：device JWT 的 `fam` claim 必须等于路径里的 `family_id`，三道校验：
  1. EMQX ACL（topic 匹配）
  2. backend WS handler（family_id 二次校验）
  3. backend service 层（`require_family_context`）
- **MITM**：MQTT 必须 TLS（8883），EMQX 用 Let's Encrypt 同域 cert
- **重放**：MQTT command payload 带 `issued_at` + `nonce`，device 拒绝 60s 之外或重复 nonce
- **Jetson 本地 VLM 隔离**：Ollama / vLLM 端口 listen 127.0.0.1，**不**挂到 docker host network 的公开 IP，只 device_runtime 能调
- **图像隐私**：默认 `VERIFICATION_FRAME_RETAIN_DAYS=0`（沿用现有 `Settings`），即 OSS 上传后 24h 内由 background job 清理，DB 里 `frame_url=NULL`。家庭在 settings 里可改成 7 天为争议留底

### 17.3 设备物理安全提示（写进 RUNBOOK.md 的 butler 章节）

- TPM/EKS 公钥指纹绑定，换主板需要重新配对
- Jetson 自身 SSH 不开公网（只 LAN）
- Roomba 主电池断电 → device_runtime 把 LWT 翻 offline，前端显示离线 → 推通知

---

## 18. Observability

新增：

- 结构化日志增量字段（`structlog` 已在用）：`device_id`、`patrol_run_id`、`waypoint_index`
- Prometheus 指标新增：
  - `frostoria_butler_devices_online{family_id}` gauge
  - `frostoria_butler_patrol_runs_total{family_id, status}` counter
  - `frostoria_butler_patrol_run_duration_seconds` histogram
  - `frostoria_butler_observation_inference_seconds{provider}` histogram
  - `frostoria_butler_mqtt_publish_total{topic, qos}` counter
- 链路追踪：`X-Request-ID` 已经传，把它注入 MQTT payload 的 `trace_id` 字段（device 上报时带回）
- Sentry breadcrumb：`patrol_started`、`vlm_called`、`quest_satisfied`

边缘端：
- `device_runtime` 用同一套 `structlog` JSON 输出（journald 收）
- 给 Jetson 装 `node_exporter` + `nvidia_dcgm_exporter`，scrape 由家里 Prometheus 或 Grafana Cloud 拉

---

## 19. Deployment topology

### 19.1 云端

- 已有 `docker-compose.yml` 加一项 `emqx`（如自建）
- 现有 backend 镜像加 `aiomqtt` 依赖
- nginx vhost 加一段：

```nginx
# 反代 EMQX dashboard（仅内网或 BasicAuth）
location /admin/emqx/ { ... }
# 反代 EMQX MQTT-over-WSS 给浏览器（如启用）
location /mqtt-ws { proxy_pass http://emqx:8083; ... }
```

ansible 增量：
- `playbooks/frostoria/deploy.yml` 加 EMQX 子任务（如自建）
- `vars/main.yml` 加上述 §15.3 变量
- `templates/.env.j2` 增 LOCAL_VLLM_* + MQTT_*

部署还是一条 `ansible-playbook ... --tags code,build,up`，**整体兼容现有命令**。

### 19.2 家边

新 playbook：

```bash
# 一次性配对完成后
ansible-playbook -i inventory/home playbooks/roomba_edge/deploy.yml \
  -e "frostoria_base_url=https://frostoria.example.com" \
  -e "device_pair_code=BTLR-7Q2X-9KLM"
```

playbook 干的事：
1. apt 装 v4l-utils / libsrtp2 / libopus / libvpx
2. 拉 roomba-edge 源码
3. uv venv 装依赖
4. 拉 ollama models（`ollama pull qwen2.5vl:7b`）
5. 跑 pairing-bootstrap.sh：用 pair_code 兑换 token，写 device.toml
6. 起 systemd unit

### 19.3 只用一台 Jetson 测试（无 MQTT 也能跑）

E2 阶段（仅控制 + 遥测，无 patrol）允许走 backend 直 WSS，不依赖 EMQX。在 backend `Settings` 里加 `BUTLER_TRANSPORT=wss|mqtt`，`wss` 模式下 device_runtime 直接跟 backend 维持长连。E4 切 mqtt 模式才需要 EMQX。这是为了让前两阶段不被运维节奏卡住。

---

## 20. Phased delivery

> 8 项 todo 重新映射到 4 个 epic。每个 epic 都是端到端可演示，且不破坏 Frostoria 现有 130 个测试。

| Epic | 状态 | 边缘端范围 | 云端范围 | 演示标准 |
|---|---|---|---|---|
| **E1 — 设计冻结** | **本文档完成时 ✅** | — | — | 本 BUTLER.md 提交 |
| **E2 — 控制 + 遥测可视化** | P1 in progress | `roomba_driver` ✅、`device_runtime`（仅 WSS 模式）、Sanctuary > Butler 摇杆页骨架 | `butler_devices` 表 + pair/enroll API + WSS endpoints + 摇杆页 UI | Guardian 浏览器配对一台 Jetson，摇杆开走 Roomba，实时看电量/碰撞 |
| **E3 — 视频推流** | P2.1 | `perception` PyAV + aiortc，WebRTC publisher | `/api/v1/butler/devices/{id}/webrtc/{offer,ice,turn}` 信令 + `<LiveView>` 组件 + TURN 凭据签发 | 浏览器端拿到 < 300ms 延迟的客厅画面；Live View 旁边可做摇杆 |
| **E4a — 单步视觉验证（手动）** | P3 | `vlm_client` + Ollama + `vlm_bridge`（接 MQTT vlm_infer 或本地 HTTP） | `LocalVllmProvider` + EMQX 接入 + `system_settings` 切 `LLM_VISION_PROVIDER=local-vllm` | Aris 用本地 Qwen2.5-VL 判完一张照片，结果落 `verification_result` |
| **E4b — 巡视闭环** | P4 | `butler_agent` 编排 + `cmd/patrol/start` 处理 | `patrol_routes` / `patrol_runs` / `patrol_observations` 表 + arq scheduler + UI 路线编辑 + Archives > Patrols | "晚 9 点自动巡视客厅 → Aris 打分 → quest_log 自动 complete → mana 入账"，全程零人手介入 |
| **E5 — 性能优化（可选）** | P2.2 / P3.5 | nvenc 走 GStreamer / vLLM AWQ | （无） | CPU < 60% & 视觉判定 < 2s |
| **E6 — 任务面板 + 对话（可选）** | P5 | （无新增） | Sanctuary > Butler 改进 + Oracle Council 接入 patrol 报告 | Lumina 在巡视完成后说一段庆祝词 |

> 边缘端原计划里 P5 的 "与外部家庭任务系统对接" 已经在 E2 之后自动成立（Frostoria 就是该系统），不再是单独 phase。

### 20.1 当前迭代焦点

按你 todo 状态，**当前重点是 E2**：
- 边缘：把 `device_runtime` 的 WSS-only 客户端骨架做出来（先不上 EMQX）
- 云端：起 `routers/butler.py`、做 device pair + enroll、起 `/ws/v1/butler/{id}/control` + `/telemetry`
- 前端：先做 `/sanctuary/butler/devices` 配对页和 `/sanctuary/butler` 摇杆页

E3 / E4 走完 E2 再展开。E5、E6 永远是后置可选。

---

## 21. Test strategy

> 沿用 [`BACKEND-MODEL.md`](./BACKEND-MODEL.md) §15 三层测试金字塔。

| Level | 内容 | 关键 fixture / mock |
|---|---|---|
| 单元 | `LocalVllmProvider` 的请求/响应转换；MQTT topic 渲染；pair code 校验 | `httpx.MockTransport`；`aiomqtt` fake broker |
| 集成 | `/api/v1/butler/devices/pair` → `/enroll` 全流程；patrol_runs CRUD；observation 触发 quest 完成 | EMQX 用 `pytest-mqtt` 起一个内嵌 broker |
| 迁移 | `0011_butler.py` forward/backward 在 SQLite + Postgres | 现有 `tests/migration` 框架 |
| 边缘端 | `roomba_driver` packet 解码（已有）；`vlm_bridge` MQTT request/response 路径 | mock OpenAI client |
| 端到端（人工）| Section 20 每个 Epic 完成时跑一次 RUNBOOK §2 风格 smoke test | — |

`tests/integration/test_butler_routers.py` 至少要覆盖：
- 配对码过期 → 422
- 配对码族外滥用 → 403
- 离线设备触发 patrol → `BUTLER_DEVICE_OFFLINE`
- patrol_run abort 中途 → status 转 `aborted`，已上报 observations 保留
- Aris 路由到 `local-vllm` 然后 stub provider 返回 approved → quest_log 自动 completed → mana_ledger 有正向条目

**禁止反模式**（呼应 user rule）：
- 不要在多个测试里复制粘贴假的 patrol_route fixture，挪到 `tests/fixtures/butler.py` 由 factory 生成
- 不要起两份内嵌 broker（一份 module-scope fixture 复用）
- 不要在测试里写死 `family_id="01HFAM"` 之类，从 `make_family()` 拿

---

## 22. Open questions（v1 之后再决定）

| # | 问题 | 当前 v1 临时答 |
|---|------|----------------|
| 1 | 多 device 同时巡视如何调度？ | v1 单 device 单 family；多 device 留 §13 解锁里的 `multi_butler` |
| 2 | TURN 自建还是用 Twilio? | v1 浏览器与 Jetson 同 LAN 时不需要 TURN；公网访问 v1.5 再上 |
| 3 | 巡视过程中有人入镜，要不要打码？ | v1 用 Aris 的判定提示 "scene contains person"；隐私 mask 留 v1.5 |
| 4 | Roomba 之外要不要支持其它底盘（Create 3、SLAMTec）？ | v1 只 OI；driver 抽象已 ready，`butler_devices.kind` 留扩展 |
| 5 | 离线模式（家庭网断）能跑多远？ | v1 Jetson 本地 cron 备份 1 条最近 retain 路线，断网时自动跑，恢复后回放 events（v2 实装） |
| 6 | LangGraph 还是自研编排？ | v1 自研（一条 state machine 200 行搞定），待 agent 行为复杂再评估 LangGraph |

---

## Appendix A — 完整 MQTT topic 表

> 复制即用。`{fam}` = family ULID，`{did}` = device ULID。

```
# === DEVICE → CLOUD（events，up）===
frostoria/families/{fam}/butler/devices/{did}/events/online              QoS 1, retain, LWT→offline
frostoria/families/{fam}/butler/devices/{did}/events/heartbeat           QoS 0
frostoria/families/{fam}/butler/devices/{did}/events/telemetry           QoS 0
frostoria/families/{fam}/butler/devices/{did}/events/observation         QoS 1
frostoria/families/{fam}/butler/devices/{did}/events/patrol_run          QoS 1
frostoria/families/{fam}/butler/devices/{did}/events/error               QoS 1, retain until acked
frostoria/families/{fam}/butler/devices/{did}/events/webrtc_state        QoS 0   (新建/挂断状态)

# === CLOUD → DEVICE（cmd，down）===
frostoria/families/{fam}/butler/devices/{did}/cmd/drive                  QoS 0
frostoria/families/{fam}/butler/devices/{did}/cmd/estop                  QoS 1
frostoria/families/{fam}/butler/devices/{did}/cmd/dock                   QoS 1
frostoria/families/{fam}/butler/devices/{did}/cmd/patrol/start           QoS 1
frostoria/families/{fam}/butler/devices/{did}/cmd/patrol/abort           QoS 1
frostoria/families/{fam}/butler/devices/{did}/cmd/quests_synced          QoS 1, retain
frostoria/families/{fam}/butler/devices/{did}/cmd/config                 QoS 1, retain
frostoria/families/{fam}/butler/devices/{did}/cmd/vlm_infer              QoS 1, w/ Response Topic
frostoria/families/{fam}/butler/devices/{did}/cmd/webrtc/offer           QoS 1
frostoria/families/{fam}/butler/devices/{did}/cmd/webrtc/ice             QoS 1

# === DEVICE → CLOUD 单回复（vlm rpc）===
frostoria/families/{fam}/butler/devices/{did}/cmd/vlm_infer/{req_id}/reply   QoS 1

# === CLOUD → 全订阅者（server-broadcast）===
frostoria/families/{fam}/butler/server/events/unlock_announce            QoS 1, retain（一段时间后清）
frostoria/families/{fam}/butler/server/events/announcement               QoS 1   (运维/版本通知)

# === Web（仅在浏览器侧少量调试场景）===
frostoria/families/{fam}/butler/web/{uid}-{rand}/events/test_emit        QoS 0   (用于排查权限)
```

订阅模式（典型）：

| 主体 | 订阅 |
|---|---|
| Device | `frostoria/families/{fam}/butler/devices/{did}/cmd/+`、`.../cmd/patrol/+`、`.../cmd/webrtc/+`、`.../cmd/vlm_infer` |
| Backend | `$share/backend/frostoria/+/+/+/butler/devices/+/events/+`（共享订阅，水平扩） |
| Web (Guardian) | `frostoria/families/{fam}/butler/+/events/+`、`.../server/events/+` |
| Web (Seeker) | 同上但 ACL 拒掉 cmd 通道 |
| HA | `frostoria/families/{fam}/butler/+/events/+` (仅 events 只读) |

---

## Appendix B — 典型 payload 示例

### B.1 `events/observation`

```json
{
  "type": "observation",
  "schema_version": 1,
  "trace_id": "01HQ7N3M2N4PQR9STUVWXYZA0B",
  "patrol_run_id": "01HQ7N3M2N4PQR9STUVWXYZA0C",
  "obs_id": 5821,
  "waypoint_index": 2,
  "room_slug": "living-room",
  "captured_at": "2026-04-23T13:01:14Z",
  "frame_url": "https://oss.frostoria.cn/butler/01HFAM/2026/04/23/01HQ...jpg",
  "frame_byte_size": 184320,
  "agent_note": "灯光偏暗,轻微运动模糊"
}
```

### B.2 `cmd/patrol/start`

```json
{
  "type": "patrol_start",
  "schema_version": 1,
  "trace_id": "01HQ7N3M2N4PQR9STUVWXYZA0D",
  "issued_at": "2026-04-23T13:00:00Z",
  "issued_by_user_id": "system",
  "nonce": "8a3f...e2",
  "patrol_run_id": "01HQ7N3M2N4PQR9STUVWXYZA0C",
  "route": {
    "id": "01HBR...",
    "waypoints": [
      {"order": 0, "room_slug": "living-room", "dwell_s": 6, "look_directions": ["forward","left"]},
      {"order": 1, "room_slug": "kitchen", "dwell_s": 5, "look_directions": ["forward"]}
    ]
  },
  "active_quests": [
    {
      "quest_log_id": "01HQL...",
      "room_slug": "living-room",
      "verification_prompt": {
        "en": "Living room is tidy: no clothes on floor, table cleared.",
        "zh": "客厅整洁:地面无衣物,茶几已清。"
      },
      "min_confidence": 0.75
    }
  ]
}
```

### B.3 `cmd/vlm_infer`（MQTT request/response）

```json
{
  "type": "vlm_infer",
  "schema_version": 1,
  "trace_id": "...",
  "request_id": "vlm-01HQ...",
  "issued_at": "2026-04-23T13:01:15Z",
  "model": "qwen2.5vl:7b",
  "messages": [
    {"role": "system", "content": "You are Aris, ..."},
    {"role": "user", "content": [
      {"type": "text", "text": "Quest: 客厅整洁..."},
      {"type": "image_url", "image_url": {"url": "https://oss.../obs.jpg"}}
    ]}
  ],
  "temperature": 0.2,
  "response_format": "json_object",
  "timeout_s": 30
}
```

MQTT properties: `Response Topic = .../cmd/vlm_infer/vlm-01HQ.../reply`，`Correlation Data = vlm-01HQ...`。

### B.4 `events/patrol_run`（结束）

```json
{
  "type": "patrol_run_finished",
  "schema_version": 1,
  "patrol_run_id": "01HQ7N3M2N4PQR9STUVWXYZA0C",
  "status": "succeeded",
  "started_at": "2026-04-23T13:00:00Z",
  "finished_at": "2026-04-23T13:08:42Z",
  "summary": {
    "rooms_visited": 4,
    "observations_made": 4,
    "quests_satisfied": 2,
    "mana_awarded": 60
  }
}
```

---

## Appendix C — 术语对照（en + zh）

| en | 中文 | 说明 |
|---|---|---|
| Hearth Butler | 炉边管家 | UI 显示名（Frostoria 风格）|
| Patrol | 巡视 | 一次完整路线执行 |
| Patrol Route | 巡视路线 | 预定义的航点序列 |
| Waypoint | 航点 | 路线中一个位置/房间 |
| Observation | 观察 | 一次拍照 + Aris 判定结果 |
| Witness Frame | 见证之帧 | observation 关联的图片 |
| Pairing | 缔结契约 | device pair 流程 |
| Unpair | 解契 | 撤销设备 |
| Drive Direct | 直驱 | 复用 wesbos OI 协议指令名 |
| Estop | 停灵 | 紧急停止 |

---

## 文档状态

✅ E1 设计冻结 —— 后续实装阶段如发现需要调整，请在本文档底部追加 `## Revision history` 段并简述原因，再改正文。

按 [`README.md`](../README.md) 的"docs 顺序"惯例，本文档作为第 11 篇 locked spec 读，建议在 README 的 docs 列表里追加：

```
11. [`docs/BUTLER.md`](./docs/BUTLER.md) — 具身管家（Roomba + Jetson + 本地 VLM）对接契约
```
