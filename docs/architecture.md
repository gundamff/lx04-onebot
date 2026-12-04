# 总体架构设计

## 1. 三仓拆分架构与核心原则

为避免把刷机流程和平台伴随插件揉进音箱主体应用里，整体方案拆分为 **三个职责独立的仓库**：

1. **音箱主体应用（本仓库 [`lx04-onebot`](https://github.com/gundamff/lx04-onebot)）**：
   - [`device/`](../device/README.md)（含薄 Android WebView/Kiosk 壳）+ [`src/lx04_onebot/`](../src/lx04_onebot/) + [`config/`](../config/)：承载表情角色（Powered by [Aora Bot](https://github.com/sam70361/aora-bot)）、基础配置、三种对话模式、唤醒/听写旁路契约、真实 TTS 播报、Mode 3 `local_loopback` 与统一 Web UI；
   - [`plugins/quota-status-board/`](../plugins/quota-status-board/README.md) 承载本地额度采集器；[`plugins/dsh-tavern-companion/`](../plugins/dsh-tavern-companion/) 与 [`plugins/hermes-companion/`](../plugins/hermes-companion/) 暂留为仓内原型，未来可各自独立成仓；
   - `src/lx04_onebot/plugins/` 仅作为插件加载注册器与抽象接口（支持按路径加载独立外部插件仓库），不含平台插件本体。
2. **刷机、备份与安装脚本（独立仓库 [`lx04-flash`](https://github.com/gundamff/lx04-flash)）**：
   - 承载 `-DryRun` 演练、LX04 底标与型号红线校验（拒绝 `X08E`）、刷前备份、社区官改 **SP5.5** 刷机指南、Kiosk APK 安装授权与 SP5.5 `logcat` 采样脚本（不内置镜像，尚未实机验证）。
3. **AstrBot 伴随插件（独立仓库 [`lx04-astrbot-plugin`](https://github.com/gundamff/lx04-astrbot-plugin)）**：
   - 承载标准 AstrBot 插件元数据（`metadata.yaml`、`_conf_schema.json`、`main.py`）与 `lx04-onebot` 兼容适配器（`plugin.json`、`adapter.py`），本仓库不保留第二份副本。

### 核心设计原则

1. **以最佳体验为目标，社区官改 SP5.5 为推荐底座**：LX04 推荐刷入 **社区官改 SP5.5**（刷完多为「2.99.99 开发版」，从「英语绘本」进安卓桌面），以获得完整的音箱端界面、WebView、自定义表情角色、本地服务保活与扩展能力。刷 SP5.5 **不等于**安装闭源 Nabu。
2. **基本功能落在音箱主体应用上，电脑浏览器共用同套设置与预览**：
   - 自定义表情角色、基础配置、三种对话模式、唤醒/听写旁路和播报均为**音箱主体应用**的基本功能；
   - 电脑浏览器打开同一套设置页和预览，是为了方便在 4 寸屏之外编辑长令牌以及实机联调，不是把功能从音箱上拿掉。
3. **三种对话模式并列可选**：用户可在基础配置里自由选择「官方原版小爱 / OneBot 协议后端 / 双向实时语音后端」。
4. **复用开源，不从零造轮子，不反编译闭源 APK**：
   - 设备侧唤醒与识别旁路主路径复用并适配 [`Goldloli/xiaoai-deepseek-lx04`](https://github.com/Goldloli/xiaoai-deepseek-lx04)（Apache 2.0），沿用「小爱同学」唤醒与原厂 ASR/TTS（或可配置 TTS 引擎）；
   - **绝不**反编译或复用闭源 Nabu 官方签名 APK，也**绝不**编造未经实机验证的 Goldloli / SP5.5 正则。
5. **额外能力插件化、看板独立化**：
   - AstrBot 伴随插件独立于 [`lx04-astrbot-plugin`](https://github.com/gundamff/lx04-astrbot-plugin)；DSH 酒馆 / Hermes 暂留原型，未来可各自独立拆仓；
   - 额度看板（OpenCode Go、Cursor、Gemini/反重力）属于额外能力，不放进基础配置。

---

## 2. 三种对话模式路由图

```mermaid
flowchart TD
    Wake["用户说出：小爱同学"] --> StockArb["原厂远场唤醒与多设备就近仲裁"]
    StockArb -->|"未获选"| Ignore["忽略 / 保持空闲显示"]
    StockArb -->|"本机获选（SP5.5 实机必须核对 logcat 路径）"| ModeSwitch{"基础配置：对话模式"}

    ModeSwitch -->|"模式 1：官方原版小爱"| StockQA["原厂小爱问答与播报（绝不停用米家）"]

    ModeSwitch -->|"模式 2：OneBot 协议后端"| AsrBypass["Goldloli 思路 logcat 旁路提取原厂 ASR 文本"]
    AsrBypass --> Pipeline["TurnBasedPipeline 状态机（联动表情球）"]
    Pipeline <-->|"标准 OneBot v11（正向/反向 WS 或本地回声）"| OneBotHost["电脑端机器人（AstrBot 等）"]
    Pipeline -.->|"未来可选（未打通）"| Bridge["OneBot -> 日常管理转发桥 (Stub)"]
    Pipeline --> TTS["本机 TTS 或电脑下发音频播报"]

    ModeSwitch -->|"模式 3：双向实时语音 / 双向 TTS 后端"| RealtimeHandoff["将麦克风与扬声器移交实时会话（不走 OneBot）"]
    RealtimeHandoff <-->|"中立抽象接口 + PC local_loopback"| RealtimeProviders["OpenAI Realtime / Gemini Live / 豆包 Seeduplex / Hermes"]
```

---

## 3. 模式 2（OneBot）一问一答状态机与表情角色联动

核心编排器 [`src/lx04_onebot/pipeline.py`](../src/lx04_onebot/pipeline.py) 管理模式 2 的单轮对话，并通过回调实时驱动表情角色状态（`idle` / `listening` / `thinking` / `speaking`）：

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
    SPEAKING --> IDLE: TTS 播报完成（表情 -> idle）
    SPEAKING --> ARBITRATION_WON: 允许插话时收到新获选（尽力中止当前 TTS）
```

### 插话能力对比（模式 2 vs 模式 3）

- **模式 2（OneBot 一问一答）**：依赖再次唤醒或基础 `TTSProvider.stop()` 中断，**插话体验天然弱于实时全双工**；优势是完全开放的 OneBot 生态（AstrBot / DSH 酒馆 / 任意 OneBot Agent）与自由可选的 TTS。
- **模式 3（双向实时语音后端）**：唤醒交接后由实时后端直接接管全双工音频流，支持自然随时插话；对话本身**不走 OneBot**。PC 侧提供 [`local_loopback`](../src/lx04_onebot/realtime/local_loopback.py) 文字/音频回环；云厂商实流仍经 [`RealtimeVoiceBackendStub`](../src/lx04_onebot/realtime/base.py) 诚实占位，音箱麦/喇叭交接待实机。

---

## 4. OneBot v11 连接方式（正向 / 反向 WebSocket 与本地回声）

| 模式 | 配置值 | 方向与用途 |
| :--- | :--- | :--- |
| **反向 WebSocket** | `reverse_ws` | `lx04-onebot` 作为客户端主动连接电脑上运行的 AstrBot（WebUI 常见 `http://127.0.0.1:6185`，`aiocqhttp` 反向 WS 常见 `ws://<HOST>:6199/ws`），携带 `X-Self-ID`、`X-Client-Role: Universal` 及可选 `Authorization: Bearer <token>`。 |
| **正向 WebSocket** | `forward_ws` | `lx04-onebot` 启动标准 OneBot v11 WebSocket 服务端（默认 `ws://127.0.0.1:8080/`），等待外部机器人框架主动连入。 |
| **本机标准 WS 回声** | `local_echo_ws` | 电脑端免 AstrBot 联调模式：自动拉起本机纯标准库 RFC 6455 OneBot 回声服务端并用反向 WS 客户端连接，跑通真实 JSON 协议帧、API Action 与 ACK。 |
| **进程内离线 Mock** | `mock` | 零 socket 离线联调与自动化单元测试模式。 |

---

## 5. 音箱端、电脑端与独立仓库协同形态

1. **音箱本机（LX04 + 社区官改 SP5.5）**：
   - 通过 [`lx04-flash`](https://github.com/gundamff/lx04-flash) 完成刷机、备份与 Kiosk APK 安装；
   - 运行薄 WebView Kiosk 壳加载局域网 `/orb`、`/settings`、`/status` 页面，并与唤醒/听写旁路、TTS 播报协同（尚未实机验证）。
2. **电脑 / 宿主机**：
   - 运行 `lx04-onebot` Web/OneBot/TTS 服务、额度状态采集器与 AstrBot 等 OneBot 机器人平台；
   - 可随时用浏览器访问与音箱完全一致的基础设置页与预览。
3. **独立与仓内插件**：
   - AstrBot 伴随插件独立维护于 [`lx04-astrbot-plugin`](https://github.com/gundamff/lx04-astrbot-plugin)，既可直接装入 AstrBot `data/plugins/`，也可由 `lx04-onebot` 按路径加载；
   - DSH 酒馆 / Hermes 原型暂留本仓 `plugins/`，后续可各自独立成仓。
4. **未来「日常管理」转发桥（`bridge/`）**：
   - 保持音箱只说标准 OneBot，未来在独立转发层完成到「日常管理」原生接口的协议转换；当前仅保留接口契约与未实现 Stub。
