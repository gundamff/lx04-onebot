# 总体架构设计（老爱桌面 / `lx04-onebot`）

## 1. 三仓拆分与职责边界

产品名 **「老爱桌面」**。为避免把刷机流程、第三方伴随屏源码和平台伴随插件揉进音箱主体应用里，整体方案拆分为 **三个职责独立的仓库**：

1. **音箱主体应用（本仓库 [`lx04-onebot`](https://github.com/gundamff/lx04-onebot)）**：
   - [`device/`](../device/README.md)（含 **老爱桌面** Android 后台服务 + 过渡/降级 WebView 壳 + `:8876` 主动播报 HTTP API）+ [`src/lx04_onebot/`](../src/lx04_onebot/) + [`config/`](../config/)：承载表情球（Powered by [Aora Bot](https://github.com/sam70361/aora-bot) / 自定义 HTML 表情球）、宿主机配置与预览服务（`:8875`）、Path B 唤醒/听写旁路、OneBot v11 通道、真实 TTS 播报，以及通过官方 PhoneBox 公开 HTTP API 实现的待机/唤醒页面切换；
   - `src/lx04_onebot/plugins/` 仅作为插件加载注册器与抽象接口（支持按路径加载独立外部插件仓库），不含平台插件本体，**也不反编译、不 fork、不 vendor PhoneBox APK 或源码**；
   - [`plugins/`](../plugins/README.md) 下暂存 `dsh-tavern-companion`、`hermes-companion` 原型，以及历史遗留原型 `quota-status-board`（**最终日常桌面与额度卡统一走官方 PhoneBox**，`quota-status-board` 不作为本仓库对外主推能力）。
2. **刷机、备份与设备准备（独立仓库 [`lx04-flash`](https://github.com/gundamff/lx04-flash)）**：
   - 承载 `-DryRun` 演练、LX04 底标与型号红线校验（拒绝 `X08E`）、刷前备份、社区官改 **SP5.5** 刷机指南、可选 WebView 升级准备、PhoneBox 配对指引、米家用户态停用、APK 安装授权与 SP5.5 `logcat` 采样脚本。
3. **AstrBot 伴随插件（独立仓库 [`lx04-astrbot-plugin`](https://github.com/gundamff/lx04-astrbot-plugin)）**：
   - 承载 4 寸音箱专用系统提示词/技能、直连音箱 APK `:8876` 的 `SpeakerApkClient` 与 AstrBot 指令入口，本仓库不保留第二份副本。

### 核心设计原则

1. **以最佳体验为目标，社区官改 SP5.5 为推荐底座，守住系统安全红线**：
   - LX04 推荐刷入 **社区官改 SP5.5**（通过 `lx04-flash` 核对并刷入）；
   - **不设默认 HOME**（保留原厂 `MicoLauncher` 作为系统 HOME 与底层多设备就近唤醒仲裁；`.HomeLauncherAlias` 默认禁用）；
   - **不装 Nabu**（刷 SP5.5 不等于安装闭源 Nabu，绝不反编译也不复用闭源 Nabu 签名 APK）。
2. **官方 PhoneBox 待机 + 自定义 HTML 表情球页**：
   - **当前待机桌面 = 官方 PhoneBox**（默认实机包名 `net.oxog.phonebox.deskpanel`，部分构建可能为 `com.ersinkoc.phonebox`，均可在配置中调整）；最终日常卡片与额度展示交由官方 PhoneBox；
   - **语音唤醒 = 切入 PhoneBox `custom-html-only` 表情球页（`laoai-orb`）**：宿主机通过 PhoneBox 公开 HTTP API（`POST /api/goto/laoai-orb?countdown=0`）切页，后台 `KioskKeepAliveService` 播报 TTS，播完回到 PhoneBox 待机主页；
   - **Kiosk 壳降级兜底**：WebView 未升级至 Chromium 83+ 或未装官方 PhoneBox 时，由老爱桌面薄 WebView 壳提供过渡/降级承载。
3. **分层解耦，不以「三种产品模式」包装**：
   - 按**设备层 / 管道层 / 后端层**三层组织；**当前唯一交付组合为「原生唤醒 + 轮次对话」**，自定义 KWS 与全双工实时后端留作后续演进。
4. **复用开源，尊重许可与商标**：
   - 详见 [`references.md`](references.md)。

---

## 2. 三层架构与能力组合

```text
┌─ 设备层 ─────────────────────────────┐
│ 唤醒 / 环形缓冲录音 / 静音门控 / 播放 │  ← 公共硬件能力层
├─ 管道层 ─────────────────────────────┤
│ 对话状态机（轮次 turn or 实时 realtime）│  ← 会话流转层
├─ 后端层 ─────────────────────────────┤
│ stock / onebot / realtime-adapter    │  ← 外部能力适配层
└─────────────────────────────────────┘
```

### 路由总览（当前交付 = 原生唤醒 + 轮次对话）

```mermaid
flowchart TD
    Wake["设备层 · 原生唤醒（小爱同学）与就近仲裁"] -->|"未获选"| Ignore["忽略 / 保持 PhoneBox 待机"]
    Wake -->|"本机获选"| Pipeline{"管道层 × 后端层配置"}

    Pipeline -->|"stock（原版透传）"| StockQA["原厂小爱问答与播报（绝不停用米家）"]

    Pipeline -->|"turn + onebot（当前已交付主路径 · Path B）"| AsrBypass["宿主机 Path B 截获 MICO.cap / MICO.speech 终稿"]
    AsrBypass --> TurnSM["TurnBasedPipeline 轮次状态机 + 静音门控"]
    TurnSM <-->|"标准 OneBot v11（正向/反向 WS 或本地回声）"| OneBotHost["宿主机机器人（AstrBot 等）"]
    TurnSM -.->|"预留（未打通）"| Bridge["OneBot -> 日常管理转发桥 (Stub)"]
    TurnSM --> TTS["TTS 合成 + 音箱 STREAM_ALARM 播报 + PhoneBox 表情球页"]

    Pipeline -.->|"realtime + realtime-adapter（未来规划）"| RealtimeHandoff["全双工实时音频会话（不走 OneBot；当前仅 PC local_loopback 桩）"]
```

---

## 3. 轮次对话状态机（`TurnBasedPipeline`）与表情球联动

核心编排器 [`src/lx04_onebot/pipeline.py`](../src/lx04_onebot/pipeline.py) 管理轮次对话（`turn` + `onebot`），并通过回调实时驱动表情球状态（`idle` / `listening` / `thinking` / `speaking`）：

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> WAKE_HEARD: 收到 WAKE_HEARD（仅听到唤醒）
    WAKE_HEARD --> IDLE: 超时未获选 / ARBITRATION_LOST
    WAKE_HEARD --> ARBITRATION_WON: 收到 ARBITRATION_WON（本机获选，表情 -> listening）
    IDLE --> ARBITRATION_WON: 直接收到 ARBITRATION_WON
    ARBITRATION_WON --> WAITING_AGENT: 收到有效 ASR 最终文本（表情 -> thinking）
    ARBITRATION_WON --> IDLE: 聆听超时 / 空文本 / 去重命中
    WAITING_AGENT --> SPEAKING: 收到 OneBot 回复文本（表情 -> speaking）
    WAITING_AGENT --> IDLE: 等待回复超时 / 出错
    SPEAKING --> IDLE: TTS 播报完成（表情 -> idle，回 PhoneBox 待机）
    SPEAKING --> ARBITRATION_WON: 允许打断时收到新获选（中止当前 TTS）
```

### 轮次管道 vs 未来实时管道的边界

- **轮次对话（当前交付 · `turn` + `onebot`）**：一问一答，依赖再次唤醒或中止当前播报实现打断；优势是完全开放的 OneBot v11 生态（AstrBot 或任意 OneBot Agent）与自由可选的 TTS，且已在 LX04 + SP5.5 上实机跑通。
- **实时对话（未来规划 · `realtime` + `realtime-adapter`）**：唤醒后由实时语音后端直接接管全双工音频流，对话本身**不走 OneBot**（工具执行由实时模型通过 tool calling 触发）。当前仅在 [`src/lx04_onebot/realtime/`](../src/lx04_onebot/realtime/base.py) 保留中立接口与 PC `local_loopback` 调试桩，云厂商实流与音箱麦/喇叭交接尚未实现。

---

## 4. OneBot v11 连接方式（正向 / 反向 WebSocket 与本地回声）

| 模式 | 配置值 | 方向与用途 |
| :--- | :--- | :--- |
| **反向 WebSocket** | `reverse_ws` | `lx04-onebot` 作为客户端主动连接宿主机上运行的 AstrBot（WebUI 常见 `http://127.0.0.1:6185`，`aiocqhttp` 反向 WS 常见 `ws://<HOST>:6199/ws`），携带 `X-Self-ID`、`X-Client-Role: Universal` 及可选 `Authorization: Bearer <token>`。 |
| **正向 WebSocket** | `forward_ws` | `lx04-onebot` 启动标准 OneBot v11 WebSocket 服务端（默认 `ws://127.0.0.1:8080/`），等待外部机器人框架主动连入。 |
| **本机标准 WS 回声** | `local_echo_ws` | 电脑端免 AstrBot 联调模式：自动拉起本机纯标准库 RFC 6455 OneBot 回声服务端并用反向 WS 客户端连接，跑通真实 JSON 协议帧、API Action 与 ACK。 |
| **进程内离线 Mock** | `mock` | 零 socket 离线联调与自动化单元测试模式。 |

---

## 5. 音箱端、宿主机与 PhoneBox 协同形态

1. **音箱本机（LX04 + 社区官改 SP5.5 + WebView 83+/138.x）**：
   - 通过 [`lx04-flash`](https://github.com/gundamff/lx04-flash) 完成底标核对、备份、SP5.5 刷机、可选 WebView 升级、官方 PhoneBox 安装配对与 **老爱桌面** APK 安装；
   - 官方 **PhoneBox** 承担默认待机桌面；**老爱桌面** APK（`io.github.gundamff.lx04onebot`）在后台运行 `KioskKeepAliveService`，提供 `STREAM_ALARM` TTS 播报、`LocalAudioGate` 静音门控与对外 `:8876` 主动播报 HTTP API；旧 WebView 覆盖层界面仅作未装 PhoneBox 时的过渡/降级兜底。
2. **宿主机（与音箱处于同一局域网）**：
   - 运行 `lx04-onebot` Web/OneBot/TTS 服务（默认端口 `:8875`）、Path B 唤醒桥接（`scripts/device_wake_bridge.py`）、AstrBot 等 OneBot 机器人平台，以及官方 PhoneBox Agent（默认端口 `:8765`）；
   - 通过浏览器访问 `http://127.0.0.1:8875/phonebox/settings` 完成全部配置与页面同步。
3. **官方 PhoneBox 集成三阶段（阶段 A → B → C）**：

| 阶段 | 目标与操作边界 | 责任归属 | 降级与安全红线 |
| :--- | :--- | :--- | :--- |
| **阶段 A · WebView 升级** | 在 LX04 + SP5.5 上探测并备份原厂 System WebView（常见 61.x），升级至 PhoneBox 可用的 Chromium 83+（实测可达 138.x）。 | [`lx04-flash`](https://github.com/gundamff/lx04-flash)（`06-webview-upgrade-prep`） | 升级前可走 [`webview-compat.md`](webview-compat.md) CSS 降级 + Kiosk 过渡壳；严格校验底标 `LX04`，拒绝 `X08E`。 |
| **阶段 B · 安装并配对官方 PhoneBox** | 用户态安装官方 PhoneBox APK（常见包名 `net.oxog.phonebox.deskpanel`）并与电脑侧 PhoneBox Agent 配对；日常待机与最终额度卡交由 PhoneBox。 | 官方 PhoneBox 发行版 + `lx04-flash`（`07-phonebox-pair-hint`） | **不反编译、不 fork、不 vendor PhoneBox 源码/APK**；不装 Nabu；不设默认 HOME。 |
| **阶段 C · 表情球页面化与唤醒切换** | 通过公开 HTTP API（`PUT /api/settings`、`POST /api/goto/laoai-orb?countdown=0`）把 `laoai-orb`（`custom-html-only`）注册为 PhoneBox 页面；唤醒切页、后台服务播报、播完自动回 PhoneBox 主页。 | 本仓库 `src/lx04_onebot/phonebox/` + `scripts/phonebox_sync.py` + `KioskKeepAliveService` | 若 PhoneBox Agent 不可达或未安装，自动降级为 Kiosk 壳过渡路径；不抢占 `:8765`。 |
