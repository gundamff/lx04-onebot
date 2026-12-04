# 总体架构设计

## 1. 仓库三大组成与核心原则

为避免把刷机流程和平台扩展揉进音箱应用里，本仓库拆分为 **互不混杂的三块**：

1. **音箱主体应用**（[`device/`](../device/README.md) + [`src/lx04_onebot/`](../src/lx04_onebot/) + [`config/`](../config/)）：承载表情球、基础配置、三种对话模式、唤醒/听写旁路和播报；电脑端 Python 服务同时作为今晚开发与试跑预览入口；`src/lx04_onebot/plugins/` 仅作为外部 `plugins/` 的注册器与抽象接口。
2. **刷机和安装脚本**（独立顶层 [`flash/`](../flash/README.md)）：承载 LX04 底标与型号安全检查、刷前备份、社区官改 SP5.5 刷机指南、主体应用安装授权与 SP5.5 logcat 采样脚本（不内置镜像，拒绝 X08E，尚未实机验证）。
3. **各 Agent 适配插件**（独立顶层 [`plugins/`](../plugins/README.md)）：承载 AstrBot、DSH 酒馆、Hermes、额度看板等扩展插件（当前为 PC prototype 适配器；可选择安装到音箱或运行在电脑上）。

### 核心设计原则

1. **以最佳体验为目标，社区官改 SP5.5 为推荐底座**：不再以“尽量保留原厂系统”为限制；LX04 推荐刷入 **社区官改 SP5.5**（刷完多为「2.99.99 开发版」，从「英语绘本」进安卓桌面），以获得完整的音箱端界面、WebView、自定义表情球、本地服务保活与扩展插件能力。刷 SP5.5 **不等于**安装 Nabu。
2. **基本功能落在音箱主体应用上，电脑浏览器共用同套设置与预览**：
   - 自定义表情球、基础配置、三种对话模式、唤醒/听写旁路和播报均为**音箱主体应用**的基本功能；
   - 电脑浏览器打开同一套设置页和预览，是为了方便在 4 寸屏之外编辑长令牌以及实机到手前联调，不是把功能从音箱上拿掉。
3. **三种对话模式并列可选**：用户可在基础配置里自由选择「官方原版小爱 / OneBot 协议后端 / 双向实时语音后端」。
4. **复用开源，不从零造轮子，不反编译闭源 APK**：
   - 设备侧唤醒与识别旁路主路径复用并适配 [`Goldloli/xiaoai-deepseek-lx04`](https://github.com/Goldloli/xiaoai-deepseek-lx04)（Apache 2.0），沿用「小爱同学」唤醒与原厂 ASR/TTS（或可配置 TTS 引擎）；
   - **绝不**反编译或修改闭源 Nabu 官方签名 APK。
5. **额外能力插件化、看板独立化**：
   - 各 bot 平台扩展（AstrBot、DSH 酒馆、Hermes 等）以独立插件形式留在 `plugins/`，安装时可选装音箱或电脑；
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
    RealtimeHandoff <-->|"中立抽象接口（第一版预留）"| RealtimeProviders["OpenAI Realtime / Gemini Live / 豆包 Seeduplex / Hermes"]
```

---

## 3. 模式 2（OneBot）一问一答状态机与表情球联动

核心编排器 [`src/lx04_onebot/pipeline.py`](../src/lx04_onebot/pipeline.py) 管理模式 2 的单轮对话，并通过回调实时驱动表情球状态（`idle` / `listening` / `thinking` / `speaking`）：

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> WAKE_HEARD: 收到 WAKE_HEARD（仅听到唤醒）
    WAKE_HEARD --> IDLE: 超时未获选 / ARBITRATION_LOST
    WAKE_HEARD --> ARBITRATION_WON: 收到 ARBITRATION_WON（本机获选，表情球 -> listening）
    IDLE --> ARBITRATION_WON: 直接收到 ARBITRATION_WON
    ARBITRATION_WON --> WAITING_AGENT: 收到有效 ASR 最终文本（表情球 -> thinking）
    ARBITRATION_WON --> IDLE: 聆听超时 / 空文本 / 去重命中
    WAITING_AGENT --> SPEAKING: 收到 OneBot 回复文本（表情球 -> speaking）
    WAITING_AGENT --> IDLE: 等待回复超时 / 出错
    SPEAKING --> IDLE: TTS 播报完成（表情球 -> idle）
    SPEAKING --> ARBITRATION_WON: 允许插话时收到新获选（尽力中止当前 TTS）
```

### 插话能力对比（模式 2 vs 模式 3）

- **模式 2（OneBot 一问一答）**：依赖再次唤醒或基础 `TTSProvider.stop()` 中断，**插话体验天然弱于实时全双工**；优势是完全开放的 OneBot 生态（AstrBot / DSH 酒馆 / 任意 OneBot Agent）与自由可选的 TTS。
- **模式 3（双向实时语音后端）**：唤醒交接后由实时后端直接接管全双工音频流，支持自然随时插话；对话本身**不走 OneBot**。PC 侧提供 [`local_loopback`](../src/lx04_onebot/realtime/local_loopback.py) 文字/音频回环；云厂商实流仍经 [`RealtimeVoiceBackendStub`](../src/lx04_onebot/realtime/base.py) 诚实占位，音箱麦/喇叭交接待实机。

---

## 4. OneBot v11 连接方式（正向 / 反向 WebSocket 与本地回声）

| 模式 | 配置值 | 方向与用途 |
| :--- | :--- | :--- |
| **反向 WebSocket** | `reverse_ws` | `lx04-onebot` 作为客户端主动连接电脑/X1 上运行的 AstrBot（WebUI 常见 `http://127.0.0.1:6185`，`aiocqhttp` 反向 WS 常见 `ws://<HOST>:6199/ws`），携带 `X-Self-ID`、`X-Client-Role: Universal` 及可选 `Authorization: Bearer <token>`。 |
| **正向 WebSocket** | `forward_ws` | `lx04-onebot` 启动标准 OneBot v11 WebSocket 服务端（默认 `ws://127.0.0.1:8080/`），等待外部机器人框架主动连入。 |
| **本机标准 WS 回声** | `local_echo_ws` | 今晚电脑端免 AstrBot 联调模式：自动拉起本机纯标准库 RFC 6455 OneBot 回声服务端并用反向 WS 客户端连接，跑通真实 JSON 协议帧、API Action 与 ACK。 |
| **进程内离线 Mock** | `mock` | 零 socket 离线联调与自动化单元测试模式。 |

---

## 5. 音箱端与电脑端协同形态

1. **音箱本机（LX04 + 社区官改 SP5.5）**：
   - 运行自定义表情球界面、基础配置页、唤醒/听写旁路（复用 Goldloli 思路，**SP5.5 实机必须核对 logcat 路径**）与本地/下发 TTS 播报；
   - 可选以 Kiosk / WebView 展示独立于基础配置之外的编码/额度状态轮播页（尚未实机验证）。
2. **电脑 / 宿主机（如家里 X1）**：
   - 运行 AstrBot 等 OneBot 机器人平台，以及可选的宿主机 TTS 服务、状态看板本地数据采集器；
   - 可随时用电脑浏览器访问与音箱完全一致的基础设置页与表情球/状态页预览，便于输入长令牌与开发调试。
3. **扩展插件（`plugins/`）**：
   - AstrBot、DSH 酒馆、Hermes 等平台的扩展能力以插件形态解耦，安装时可选择装到音箱或跑在电脑上。
4. **未来「日常管理」转发桥（`bridge/`）**：
   - 保持音箱只说标准 OneBot，未来在独立转发层完成到「日常管理」原生接口的协议转换；当前仅保留接口契约与未实现 Stub。
