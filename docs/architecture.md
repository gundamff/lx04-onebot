# 总体架构设计（老爱桌面 / `lx04-onebot`）

## 1. 三仓拆分架构与核心原则

产品名 **「老爱桌面」**。为避免把刷机流程、第三方伴随屏源码和平台伴随插件揉进音箱主体应用里，整体方案拆分为 **三个职责独立的仓库**：

1. **音箱主体应用（本仓库 [`lx04-onebot`](https://github.com/gundamff/lx04-onebot)）**：
   - [`device/`](../device/README.md)（含 **老爱桌面** 薄 Android WebView/Kiosk 壳）+ [`src/lx04_onebot/`](../src/lx04_onebot/) + [`config/`](../config/)：承载表情角色（Powered by [Aora Bot](https://github.com/sam70361/aora-bot) / 黑白表情球）、基础配置、三种对话模式、唤醒/听写旁路契约、真实 TTS 播报、Mode 3 `local_loopback`、统一 Web UI，以及与官方 PhoneBox APK 的待机/唤醒切换桥接；
   - [`plugins/quota-status-board/`](../plugins/quota-status-board/README.md) 承载本地额度采集器（供自家降级看板 `/status` 与本地数据验证使用；**WebView 升至 138 后最终额度卡走官方 PhoneBox**）；[`plugins/dsh-tavern-companion/`](../plugins/dsh-tavern-companion/) 与 [`plugins/hermes-companion/`](../plugins/hermes-companion/) 暂留为仓内原型，未来可各自独立成仓；
   - `src/lx04_onebot/plugins/` 仅作为插件加载注册器与抽象接口（支持按路径加载独立外部插件仓库），不含平台插件本体，**也不整仓合并 PhoneBox 源码或提交 APK**。
2. **刷机、备份与安装脚本（独立仓库 [`lx04-flash`](https://github.com/gundamff/lx04-flash)）**：
   - 承载 `-DryRun` 演练、LX04 底标与型号红线校验（拒绝 `X08E`）、刷前备份、社区官改 **SP5.5** 刷机指南、Kiosk APK 安装授权与 SP5.5 `logcat` 采样脚本（不内置镜像，尚未实机验证）。
3. **AstrBot 伴随插件（独立仓库 [`lx04-astrbot-plugin`](https://github.com/gundamff/lx04-astrbot-plugin)）**：
   - 承载标准 AstrBot 插件元数据（`metadata.yaml`、`_conf_schema.json`、`main.py`）与 `lx04-onebot` 兼容适配器（`plugin.json`、`adapter.py`），本仓库不保留第二份副本。

### 核心设计原则

1. **以最佳体验为目标，社区官改 SP5.5 为推荐底座，守住系统安全红线**：
   - LX04 推荐刷入 **社区官改 SP5.5**（刷完多为「2.99.99 开发版」，从「英语绘本」进安卓桌面）；
   - **不设默认 HOME**（保留原厂 `MicoLauncher` 作为系统 HOME 与底层就近唤醒仲裁；`.HomeLauncherAlias` 默认禁用）；
   - **不装 Nabu**（刷 SP5.5 不等于安装闭源 Nabu，绝不反编译也不复用闭源 Nabu 签名 APK）；
   - **不改 app-op**（不在设备上执行 `appops ignore` 或改写 `persist.mi.aivs.ip` 等侵入式系统覆写）。
2. **WebView 138 升级后的待机与唤醒分工（老爱桌面 × 官方 PhoneBox）**：
   - **默认待机目标 = 官方 PhoneBox 卡片（最终额度卡走 PhoneBox）**：不整仓合并 PhoneBox 源码、不提交 APK；采用可维护的用户态集成，安装官方 PhoneBox APK（默认实机包名 `net.oxog.phonebox.deskpanel`，部分构建可能为 `com.ersinkoc.phonebox`，**全部在壳与设置页中可配置**），待机态由 **老爱桌面** 壳通过用户态 `Intent` 拉起 PhoneBox；
   - **语音唤醒 = Aora / 黑白表情球**：唤醒时通过 `returnToOrb` 切回 **老爱桌面** 表情球，对话结束后再经 `startPhoneBoxStandby` 回到 PhoneBox 待机卡片；
   - **降级兜底**：WebView 未达标（如原厂 Chromium 61 级）或尚未安装官方 PhoneBox APK 时，自动降级为本仓自带卡片待机（`#standbyHome` / `/status`）。
3. **三种对话链路不变，并列可选**：用户可在基础配置里自由选择「模式 1 官方原版小爱 / 模式 2 OneBot 协议后端 / 模式 3 双向实时语音后端」；基本功能落在音箱主体应用上，电脑浏览器共用同套设置与预览。
4. **复用开源，不从零造轮子，不反编译闭源 APK**：
   - 设备侧唤醒与识别旁路主路径复用并适配 [`Goldloli/xiaoai-deepseek-lx04`](https://github.com/Goldloli/xiaoai-deepseek-lx04)（Apache 2.0），沿用「小爱同学」唤醒与原厂 ASR/TTS（或可配置 TTS 引擎）；
   - **绝不**编造未经实机验证的 Goldloli / SP5.5 正则。
5. **额外能力插件化、看板与伴随屏解耦**：
   - AstrBot 伴随插件独立于 [`lx04-astrbot-plugin`](https://github.com/gundamff/lx04-astrbot-plugin)；DSH 酒馆 / Hermes 暂留原型，未来可各自独立拆仓；
   - 最终额度卡走官方 PhoneBox，本仓自家卡片待机与 `/status` 看板仅作 WebView 未达标或未装 PhoneBox 时的降级预览，不放进基础配置。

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

1. **音箱本机（LX04 + 社区官改 SP5.5 + WebView 138）**：
   - 通过 [`lx04-flash`](https://github.com/gundamff/lx04-flash) 完成底标核对、备份、SP5.5 刷机、可选 WebView 138 升级与 **老爱桌面** 壳 APK 安装；
   - 运行 **老爱桌面** 薄 WebView 壳（不设默认 HOME、不装 Nabu、不改 app-op）：待机态按可配置包名/Activity 通过用户态 `Intent` 拉起官方 PhoneBox 卡片（未装或 WebView 未达标时自动降级为本机卡片待机），语音唤醒时切回 Aora / 黑白表情球，并与唤醒/听写旁路、TTS 播报协同。
2. **电脑 / 宿主机**：
   - 运行 `lx04-onebot` Web/OneBot/TTS 服务、AstrBot 等 OneBot 机器人平台，以及官方 PhoneBox Agent（承接最终待机卡片与额度卡）；
   - 可随时用浏览器访问与音箱完全一致的基础设置页与预览。
3. **独立与仓内插件**：
   - AstrBot 伴随插件独立维护于 [`lx04-astrbot-plugin`](https://github.com/gundamff/lx04-astrbot-plugin)，既可直接装入 AstrBot `data/plugins/`，也可由 `lx04-onebot` 按路径加载；
   - `quota-status-board` 采集器（供降级看板使用）与 DSH 酒馆 / Hermes 原型暂留本仓 `plugins/`，后续可各自独立成仓。
4. **未来「日常管理」转发桥（`bridge/`）**：
   - 保持音箱只说标准 OneBot，未来在独立转发层完成到「日常管理」原生接口的协议转换；当前仅保留接口契约与未实现 Stub。

---

## 6. 升级后集成官方 PhoneBox：三阶段架构（阶段 A → B → C）

为避免整仓合并第三方源码造成维护灾难，**老爱桌面** 采用 **「WebView 升级 → 用户态安装官方 PhoneBox APK → 壳内 Intent 切换」** 三阶段可维护集成架构：

| 阶段 | 目标与操作边界 | 产物 / 责任归属 | 降级与安全红线 |
| :--- | :--- | :--- | :--- |
| **阶段 A · WebView 升级（→ 138）** | 在 LX04 + SP5.5 底座上先探测并备份原厂 System WebView（常见 61 级），再按 [`lx04-flash`](https://github.com/gundamff/lx04-flash) 可选准备流程升至 **WebView 138**，满足官方 PhoneBox 与现代 Web 前端渲染需求。 | [`lx04-flash`](https://github.com/gundamff/lx04-flash)（`06-webview-upgrade-prep`）与实机操作 | 升级前自动走 [`webview-compat.md`](webview-compat.md) CSS 降级 + **老爱桌面** 自家卡片待机；严格校验底标 `LX04`，绝不碰 `X08E`。 |
| **阶段 B · 用户态安装官方 PhoneBox APK** | 通过用户态 `adb install` 安装官方 PhoneBox APK（默认实机包名 `net.oxog.phonebox.deskpanel`，部分构建可能为 `com.ersinkoc.phonebox`，均在壳与设置中可配置）并完成 USB/Wi-Fi 配对；**最终待机卡片与额度卡走官方 PhoneBox**。 | 官方 PhoneBox 发行版 + 电脑侧 PhoneBox Agent（独立维护） | **不整仓合并 PhoneBox 源码，不提交任何 APK**；不装 Nabu；不设默认 HOME；不改 app-op。 |
| **阶段 C · 老爱桌面壳待机/唤醒切换** | **老爱桌面** Android 壳（`MainActivity` + `KioskJsBridge`）与 Web JS（`window.LaoAiStage`）持有可配置的 `phonebox_package` / `phonebox_activity` 与开关：<br>• **待机态**调用 `startPhoneBoxStandby()`，以用户态 `Intent` 拉起官方 PhoneBox；<br>• **语音唤醒态**（或悬浮返回入口 / `ACTION_RETURN_TO_ORB`）调用 `returnToOrb()`，切回 Aora / 黑白表情球；对话结束后再回 PhoneBox 待机。 | 本仓 [`device/android-webview-kiosk/`](../device/android-webview-kiosk/README.md) + `src/lx04_onebot/web/static/` | 若未安装 PhoneBox APK、包名未命中、开关关闭或 WebView 未达标，`startPhoneBoxStandby()` 返回 `false` 并**自动降级为现有自家卡片待机**；三种对话链路（原厂小爱 / OneBot / 实时语音）保持不变。 |

```mermaid
flowchart LR
    StageA["阶段 A：LX04 SP5.5 WebView 升级至 138\n（未达标则自动走降级路径）"]
    StageB["阶段 B：用户态安装官方 PhoneBox APK\n（默认实机包名 net.oxog.phonebox.deskpanel）\n最终额度卡走 PhoneBox"]
    StageC["阶段 C：老爱桌面壳与 JS 切换\n不设 HOME / 不装 Nabu / 不改 app-op"]

    StageA --> StageB --> StageC

    subgraph Runtime["运行时待机 / 唤醒状态切换"]
        direction TB
        StandbyCheck{"WebView ≥ 138 且\n已装 PhoneBox APK？"}
        PB["官方 PhoneBox 卡片待机\n（含最终额度卡）"]
        Fallback["自家卡片待机降级\n（#standbyHome）"]
        Orb["老爱桌面 · Aora / 黑白表情球\n（三种对话链路不变）"]

        StandbyCheck -->|"是：startPhoneBoxStandby()\n用户态 Intent 拉起"| PB
        StandbyCheck -->|"否：自动降级"| Fallback
        PB -->|"语音唤醒 / 返回入口\nreturnToOrb()"| Orb
        Fallback -->|"语音唤醒\nreturnToOrb()"| Orb
        Orb -->|"对话结束 / 返回待机\nstartPhoneBoxStandby()"| StandbyCheck
    end

    StageC --> Runtime
```
