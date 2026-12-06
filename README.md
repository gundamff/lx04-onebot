# lx04-onebot

把 **小米小爱触屏音箱 LX04** 打造成以**最佳体验**为目标的桌面 AI 语音助手：设备侧推荐底座为 **社区官改 SP5.5**，本仓库承载 **音箱主体应用**（自定义表情角色、基础配置、三种对话模式与两种唤醒来源（两个正交维度）、听写旁路与播报）、Android 薄 WebView/Kiosk 壳、统一 Web UI、额度采集器（`quota-status-board`）、Mode 3 PC 回环，以及暂留原型的 DSH 酒馆 / Hermes 适配器。

> **作者说：** 本人不喜欢任何写死的实现路径和重复造轮子，所以虽然已经有了很多成熟方案，但是它们都搞得太封闭了。

> [!NOTE]
> **当前状态（2026-12-05，Asia/Hong_Kong）**
> - **已在这台 LX04 实机跑通（序列 `21065/A9NJ92919`）**：社区官改 **SP5.5** 已刷；Path B **官方 ASR 截流**（主机桥接读 logcat `MICO.cap` / `MICO.speech` 终稿 → OneBot/AstrBot → 设备侧 TTS）已实机可用；当前安装尖端 **`c5d7359`**（设备侧 `LocalAudioGate`）；用户 21:46 反馈「讲个笑话」听感「这次好多了」（叠音已缓解、未关单）。
> - **电脑端仍可独立跑通**：`文字 → 标准 OneBot v11（本地回声 WS / AstrBot）→ 真实 TTS`、Mode 3 `local_loopback`、额度采集器、浏览器预览页。
> - **仍未完成 / 未完整验证**：自定义 KWS 完整实现、模式 3 各家 realtime 实流、显示与会话收尾（长句滚动、播完回 PhoneBox 待机、再次唤醒我方输出、真实频谱）、表情球作为 PhoneBox 页面 + 配置进 PhoneBox 管理页、出球冷启动与 OneBot 段延迟优化。详见 [`docs/open-issues-2026-12-05-path-b.md`](docs/open-issues-2026-12-05-path-b.md) 与 [Issue #3](https://github.com/gundamff/lx04-onebot/issues/3)。

---


### TTS / 播报

- 支持 Xiaomi MiMo 开放平台 `mimo-v2.5-tts`（provider=`mimo_tts`；`auto` 在读到 Key 时优先使用）。
- 官方定价页将 TTS 系列标注为**限时免费**（非永久免费；结束日以小米文档为准）。
- 密钥：环境变量 `MIMO_API_KEY` / `LX04_MIMO_API_KEY`，或 gitignored 的 `config/secrets.local.json`（字段 `MIMO_API_KEY` / `mimo_api_key`）；**勿提交密钥**。
- 默认预置中文女声音色：`茉莉`（可在 `[tts] mimo_voice` 配置）。合成 WAV 后仍走 Path B 设备侧播报。

## 1. 三仓拆分架构（职责清晰，互不混杂）

本项目已从单仓三块正式拆分为 **三个独立仓库**：

| 仓库 | 核心职责与边界 | 当前状态 |
| :--- | :--- | :--- |
| **[lx04-onebot](https://github.com/gundamff/lx04-onebot)（本仓库）** | **音箱主体应用与本地运行时**：[`device/`](device/README.md)（含 [`device/android-webview-kiosk/`](device/android-webview-kiosk/README.md) 薄 WebView 壳）+ [`src/lx04_onebot/`](src/lx04_onebot/) + [`config/`](config/)；以及 [`plugins/`](plugins/README.md) 下的 `quota-status-board` 采集器和暂留本仓的 **DSH 酒馆 / Hermes** 原型插件（后续成熟后可各自独立成仓）。<br>`src/lx04_onebot/plugins/` 仅作为插件加载注册器与抽象接口（支持按路径加载独立外部插件仓库），不含刷机脚本与平台插件本体。 | PC 端核心逻辑、OneBot、TTS、Mode 3 回环、Web 预览与额度采集已可跑；老 WebView 降级（[`docs/webview-compat.md`](docs/webview-compat.md)）与 Kiosk 工程已预备；**LX04 SP5.5 + Path B 官方 ASR 截流已在实机跑通**（安装尖端 `c5d7359`）；显示/会话收尾与 PhoneBox 页面化仍待完成 |
| **[lx04-flash](https://github.com/gundamff/lx04-flash)** | **独立刷机、备份与安装脚本仓库**：`-DryRun` 演练、底标 `LX04` 核对、严格拒绝 `X08E` 及非 `LX04` 设备、刷前备份、社区官改 **SP5.5** 刷机指南、Kiosk APK 安装与授权、SP5.5 `logcat` 采样核对。不内置固件镜像，仅引用 `https://xiaoai.qgmzmy.me/lx04/rom`。 | 安全红线逻辑与 `-DryRun` 已单测；**尚未在 LX04 实机验证** |
| **[lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)** | **独立 AstrBot 伴随插件仓库**：AstrBot 标准插件元数据（`metadata.yaml`、`_conf_schema.json`、`main.py`）、`lx04-onebot` 兼容适配器（`plugin.json`、`adapter.py`）与无密钥示例配置。本仓库不再保留第二份 AstrBot 插件副本（指针见 [`plugins/astrbot-companion/README.md`](plugins/astrbot-companion/README.md)）。 | PC 端辅助函数与生命周期已单测；真实 AstrBot 进程加载与 LX04 实机联调待验证 |

### 目标、推荐底座与功能分工口径

- **目标**：追求**最佳体验**，而不是“尽量保留原厂系统”。
- **推荐设备底座**：**社区官改 SP5.5**（刷完多为「2.99.99 开发版」，从「英语绘本」进入完整安卓桌面）。刷 SP5.5 **不等于**安装闭源 Nabu，本项目**不反编译也不复用闭源 Nabu 签名 APK**。
- **音箱基本功能不外移**：自定义表情角色（Powered by [Aora Bot](https://github.com/sam70361/aora-bot)）、基础配置、唤醒/听写旁路和播报都属于**音箱主体应用**的核心能力；电脑浏览器打开同一套设置页与预览，是为了避免在 4 寸屏上输入长令牌以及实机联调，**绝不是**把功能从音箱上拿掉。
- **额外能力与未来桥接边界**：
  - **编码与额度看板**（OpenCode Go、Cursor、Gemini / 反重力）属于额外能力，**不放进基础配置**；由 [`plugins/quota-status-board/`](plugins/quota-status-board/README.md) 采集写入本地忽略文件 `config/status.local.json`（仓库不放任何真实 Token）。
  - **PhoneBox 与表情球（落地口径）**：**不反编译、不 fork、不 vendor PhoneBox APK**；官方仓 [ersinkoc/phonebox](https://github.com/ersinkoc/phonebox) 仅作公开接口参考。表情球（精灵球）作为 **PhoneBox 的一个页面**（Pages + Custom HTML，或 Android 7+ 网页地址组件）；唤醒时切到该页（webhook / rules / `phonebox.goto` / `PUT /api/settings`），**不要长期用覆盖层 Activity 盖住 PhoneBox**。播完走 PhoneBox 自带空闲回主页。**配置不放在音箱 4 寸屏上**，做到电脑上 PhoneBox 管理页（常见 `http://127.0.0.1:8875/settings`（本仓预览；**音箱小屏不再做配置**，正式配置进 PhoneBox 管理页））；设置项仍是两个下拉（维度 A/B）。我们自己的预览服务现网常用 `http://192.168.31.161:8875`，**不得抢 PhoneBox 的 8765**。唤醒截流、设备侧 mute、TTS、保活仍由本仓服务/桥接做，不进 Custom HTML 沙盒。伴随能力不塞进基础终端。详见 [`docs/phonebox-companion.md`](docs/phonebox-companion.md)。
  - **DSH 酒馆 / Hermes 适配器**：目前作为原型暂留于 `plugins/`，后续按需要拆分为各自独立仓库。
  - **`OneBot → 「日常管理」` 转发桥**（[`src/lx04_onebot/bridge/`](src/lx04_onebot/bridge/)）当前仅预留抽象接口与显式未实现的 Stub，**尚未打通**。

---

## 2. 对话模式与唤醒来源（两个正交维度）

### 2.1 为什么拆成两个维度

早期设计把「唤醒」塞进某一个模式里，配置项互相纠缠。实际上这是两件独立的事：

| 维度 | 决定什么 | 可选值 |
| :--- | :--- | :--- |
| **A · 对话模式** | 一轮对话怎么流转 | 官方原版 / 轮次对话 / 实时对话 |
| **B · 唤醒来源** | 谁判断「用户在叫我」 | 原生「小爱同学」 / 自定义 KWS |

两者是矩阵关系，不是三选一：

| | 原生唤醒 | 自定义 KWS |
| :--- | :---: | :---: |
| 官方原版 | ✅ 唯一可行 | ❌ 无意义 |
| 轮次对话 | ✅ 推荐 | ✅ 可行 |
| 实时对话 | ✅ 推荐 | ✅ 可行 |

因此配置页是**两个下拉框**，而不是三个互斥单选项。

### 2.2 维度 A · 三种对话模式

> **命名说明**：不再使用「单向 TTS / 双向 TTS」的说法。TTS 三种模式里都有，真正的区别在**对话形态**——是一问一答，还是能随时插话。旧命名会让文档与配置项长期需要额外解释。

**模式 1 · 官方原版小爱（`stock_xiaoai`）**
不接管任何环节，唤醒后完全走原厂小爱。**此模式下绝不停用米家**（配置校验内建红线保护）。

**模式 2 · 轮次对话（`turn_based`，代号沿用 `onebot`）**
轮次式（turn-based）一问一答：用户说完 → 系统接手 → 回复播报。对话文本通过标准 **OneBot v11**（正向/反向 WebSocket 及本地回声测试）交给电脑上的机器人（如 **AstrBot**，WebUI 常见 `http://127.0.0.1:6185`，反向 WS 端口常见 `6199`，地址全部通过配置项指定；配套伴随插件见 [lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)），再经可配置 TTS 播报。

- **优点**：OneBot 生态完全开放，文本与 TTS 链路透明可控，任何现有机器人后端零改动接入
- **代价**：不能半句插话，每轮都要等完整链路走完

**模式 3 · 实时对话（`realtime_voice`）**
流式全双工，可随时打断。对接实时语音后端（**OpenAI Realtime**、**Gemini Live**、**豆包 Seeduplex**、**Hermes** 或兼容端点），**不锁死 Nabu 闭源体系**；提供 PC 可测的 `local_loopback` 文字/音频回环（[`src/lx04_onebot/realtime/`](src/lx04_onebot/realtime/base.py)）。**此模式下对话文本不经 OneBot**，但任务执行仍可通过 tool calling 回到 OneBot 或其他 agent（见 2.5）。

### 2.3 维度 B · 唤醒来源

**原生「小爱同学」**：沿用原厂唤醒与多设备就近仲裁，本机获选后由主体应用接手。唤醒率与仲裁机制成熟、不额外吃算力；强依赖原厂链路。**官方 ASR 截流路径已在 SP5.5 实机验证可用**（logcat `MICO.cap` / `MICO.speech` 终稿 → Path B 桥接）；自定义 KWS 仍未完整实现。

**自定义 KWS**：自己跑关键词检测（sherpa-onnx 等），彻底脱离原厂。掌控力最强、可自定义唤醒词；代价是要额外吃 CPU（LX04 为 MT8167 + 1 GB RAM），且失去原厂的多设备就近仲裁。

### 2.4 实时语音的接入现实：WebSocket 覆盖到哪

主流实时语音服务的**传输层基本都是 WebSocket**：

| 服务 | 传输 | 消息形态 |
| :--- | :--- | :--- |
| OpenAI Realtime | WebSocket | JSON 事件 + base64 音频 |
| Gemini Live | WebSocket | `BidiGenerateContent` |
| 豆包 Seeduplex | WebSocket | 二进制帧 + JSON 混合 |
| 阿里 / 腾讯实时 ASR | WebSocket | 各家自定义 |

**传输统一，语义不统一。** 所以 `realtime/` 不做「万能协议」，而是抽象基类 + N 个 adapter：

```text
src/lx04_onebot/realtime/
├── base.py              # 抽象契约：connect / send_audio / recv_event / close
├── local_loopback.py    # 已有的本地回环（PC 联调）
├── openai_realtime.py   # OpenAI 事件格式（Azure 兼容）
├── gemini_live.py       # BidiGenerateContent
└── doubao.py            # 二进制帧
```

新增一家 = 新增一个 adapter，上层无需改动。

### 2.5 模式三的关键决策：谁调用工具

实时语音接通之后，「执行具体任务」有两种接法：

**方案 a（推荐）· 实时模型自己调 tool**

```text
用户说话 → 实时模型理解 → function call → tool 执行器 → 转发 AstrBot / HA / DSH
                                                              ↓
                                                   结果回灌模型 → 语音回答
```

延迟最低，模型可边等工具结果边组织话术。代价是要为实时层写一套 tool schema 与执行器；前提是所选实时模型支持 function calling（OpenAI Realtime、Gemini Live 均支持）。

**方案 b（不推荐）· 实时模型只做语音**

```text
用户说话 → 实时模型转文本 → agent 决策 → 文本 → 实时模型合成
```

agent 侧零改动，但全双工随即失去意义——agent 回得慢，用户照样要等，本质上只是「模式 2 套了个流式外壳」。

**结论：选 a。** 否则模式 3 的投入换不来体验提升。

### 2.6 三层架构：三模式共用设备层

```text
┌─ 设备层 ─────────────────────────────┐
│ 唤醒 / 环形缓冲录音 / 静音门控 / 播放 │  ← 三模式共用
├─ 管道层 ─────────────────────────────┤
│ 对话状态机（轮次 or 实时）            │  ← 按模式切换
├─ 后端层 ─────────────────────────────┤
│ stock / onebot / realtime-adapter    │  ← 按配置切换
└─────────────────────────────────────┘
```

设备层是三种模式的公共底座。环形缓冲、mute 时机、VAD 这些在模式 2 踩的坑，做一次三处受益。

### 2.7 三个体验问题的根因与解法

模式 2 仍有体验问题，但**不要写成「官方截流没有时序信号、只能靠猜」**。官方链路本身带有可用信号：ASR final、`ScrollText`、`Speak`、仲裁 WON 等；Path B 已在吃这些信号。

曾出现的叠音，**主因是 mute 太晚**（官方已 Speak，我方才 mute）。`c5d7359` 设备侧 `LocalAudioGate` 后用户反馈「这次好多了」，叠音**已缓解、未关单**。当前主要延迟仍在 **OneBot/AstrBot 段**（live 样本 ASR→OneBot ≈11s），不是「没有环形缓冲」造成的。

环形缓冲主要服务「**不丢用户开头**」（唤醒确认后回溯取句首），是设备层可选强化，**不是**当前延迟的主因，也**不得**用来论证「要换掉已经跑通的官方 ASR 截流主路」。

Goldloli 路线流畅（1–2 秒等待仍可接受），是因为它**寄生在原厂时序上**并尽早 mute；这是官方截流路线的结构性优势，必须保留。

**解法（对照现状）**

| 问题 | 根因（按现状） | 解法 |
| :--- | :--- | :--- |
| **重音（重叠）** | mute 触发点太靠后，官方已出声 | 唤醒/ASR final 即 fast-mute + 设备侧 `LocalAudioGate`；全程持有静音直到自己播完（`c5d7359` 后已缓解） |
| **静音/句首** | 若走自采麦，VAD 切轮次易丢开头 | 设备端可选**常开录音 + 环形缓冲 3–5 秒**，唤醒后回溯取句首；**现网模式 2 主路仍是官方 ASR 截流，不依赖自建云端 ASR** |
| **延时** | 识别到手后 OneBot/AstrBot/TTS 串行偏慢 | 拆 OneBot/AstrBot 排队与 TTS 耗时；流式与按句分段是后续优化，不是换主路的理由 |

**优先级**：保住官方截流主路与 mute 时机 → 显示/会话收尾（见 Issue #3）→ 延迟拆解 → 环形缓冲等设备层强化（可选）→ 模式 3 最后做。

### 2.8 落地顺序

三个模式不追求同时完成，按依赖关系推进。**现网模式 2 主路是官方 ASR 截流（Path B）**，已经实机跑通；**不得**把「模式 2 + 环形缓冲 + 自建云端 ASR」写成会冲掉当前主路的分水岭。

| 步骤 | 内容 | 依赖 / 说明 |
| :--- | :--- | :--- |
| 1 | 模式 1 保持现状 | — |
| 2 | **模式 2 · 官方 ASR 截流（Path B，现网主路）** | 已跑通：`MICO.cap`/`MICO.speech` → OneBot → TTS；继续修 mute/显示/会话/延迟 |
| 2b | 设备层可选强化：环形缓冲 / 自采麦 / 自建云端 ASR | **可选**，服务不丢句首等；**不得擅自换掉已跑通的官方截流** |
| 3 | 模式 2 + 自定义 KWS（维度 B） | 唤醒解耦；未完整实现 |
| 4 | 模式 3 + 单个 realtime adapter | **最后做**；复用设备层唤醒/缓冲/静音/播放 |
| 5 | 模式 3 + tool calling 执行器（方案 a） | 第 4 步之后 |

**分水岭是步骤 2（官方截流主路稳住）**，不是「换成自建云端 ASR」。模式 3 仍最后做；选方案 a（实时模型自己 tool calling），不要把 OneBot 当流式外壳。

### 基础配置范围边界

- **放进基础配置的**：**维度 A 对话模式三选一**（官方原版 / 轮次对话 / 实时对话，含模式 3 所需的实时语音后端地址与本地密钥）、**维度 B 唤醒来源二选一**（原生「小爱同学」/ 自定义 KWS，含 KWS 模型路径与灵敏度）、连接（电脑地址和端口、OneBot 正向/反向 WebSocket、访问令牌、机器人标识、连接状态、自动重连、测试连通）、唤醒与拾音（获选后是否接手、聆听超时、环形缓冲时长）、播报（电脑下发/本机 TTS、音色、语速、音量、是否允许插话）、表情角色与屏幕（主题/预设选择与导入、空闲/聆听/思考/说话显示、字幕开关与字号、空闲时角色/时钟/息屏、亮度与自动息屏）、维护（设备名称、设置页本地 PIN 保护、运行日志、应用版本、恢复默认）。
- **明确不放进基础配置的**：各平台 LLM API 密钥与选模型（模式 3 实时语音自身后端地址和密钥除外）、额度看板、智能家居，以及某个插件自己的选项。
- **密钥安全**：所有访问令牌、API 密钥、PIN 码仅存环境变量或已被 `.gitignore` 忽略的 `config/secrets.local.json`，**绝不写入示例配置或提交到仓库**。

### 2.9 表情球作为 PhoneBox 页面，配置进管理页

用户要求（2026-12-05）：精灵球（表情球）作为 PhoneBox 的一个页面出现，配置页也集成到 PhoneBox；音箱小屏不再做配置，要配置从 PhoneBox 管理页做。

**判定：可行。** 落地口径：

1. **不反编译、不 fork、不 vendor** PhoneBox APK；[ersinkoc/phonebox](https://github.com/ersinkoc/phonebox) 只作公开接口参考。
2. **表情球 = PhoneBox 页面**：用官方 Pages + Custom HTML，或 Android 7+ 网页地址组件。唤醒时切到该页（webhook / rules / `phonebox.goto` / `PUT /api/settings`）。不要再用本仓覆盖层 Activity 把 PhoneBox 盖住当长期方案。播完跑 PhoneBox 自带空闲回主页（对齐「播完不回待机」）。
3. **配置在电脑管理页**：官方常见 `http://127.0.0.1:8765/settings`。不能往它原生设置列表硬塞一级菜单（插件系统仍在路线图）；用官方 add-on / 页面 / `PUT /api/settings` 把配置做进管理侧。设置项仍是**两个下拉**（维度 A 对话模式、维度 B 唤醒来源）。
4. **端口**：本仓预览现网 `http://192.168.31.161:8875`；PhoneBox 管理页常用 `:8765`。文档与实现必须避开冲突，**不要抢 8765**。
5. **职责边界**：唤醒截流、设备侧 mute、TTS、保活仍由本仓服务/桥接；页面只负责显示与点按。不装 Nabu、不改 HOME（仍是 MicoLauncher）、不做模式 3 全面实现；不把伴随屏能力塞进基础终端。

同步文档：[`docs/phonebox-companion.md`](docs/phonebox-companion.md)、[`docs/overnight-goal-2026-12-05.md`](docs/overnight-goal-2026-12-05.md)、[Issue #3](https://github.com/gundamff/lx04-onebot/issues/3)。

---

## 3. 电脑端安装与试跑（无需等待硬件）

### 3.1 环境与安装

仅需 **Python 3.11+**，克隆后开箱零外部依赖即可跑通全部电脑端预览与联调功能（前端所用的 MIT 主线 **Aora Bot** Web Component 与 **Swiper / Chart.js / Lucide** 看板构建产物已直接 vendoring 至 `src/lx04_onebot/web/static/vendor/`，上游许可证与商标声明保留在 [`third_party/`](third_party/README.md)；后端内建纯标准库 RFC 6455 `ws://` 客户端/服务端、本地 OneBot 回声服务、Windows SAPI 离线中文人声 / macOS `say` / Linux `espeak-ng` + 纯标准库 WAV 兜底合成，以及统一 Web 预览服务）：

```powershell
# Windows PowerShell 试跑验证
$env:PYTHONPATH = "src"

# 1. 运行单元测试（OneBot、TTS、Aora Bot / 看板 Web 预览、Mode 3 回环、状态采集与仓边界校验）
python -m pytest

# 2. 校验无密钥示例配置
python -m lx04_onebot --check-config config/config.example.toml
```

#### 可选增强依赖（按需安装）

```bash
# 如需连接 wss:// 加密 WebSocket 或开发测试工具：
pip install -e ".[ws,dev]"

# 如需更自然的神经网络中文语音（edge-tts）：
pip install -e ".[tts]"
```

**TTS 引擎策略与无引擎兜底**：
- 默认 `tts.provider = "auto"`：Windows 优先内置离线 SAPI，macOS 优先 `say`，Linux 优先 `espeak-ng` / `espeak`（也可设为 `local_command` 接 Piper / Sherpa-ONNX）；无语音引擎时自动回退到纯标准库 `wav_fallback` 写出可播放 `.wav` 到 `audio_cache/`。

### 3.2 命令行试跑：`文字 → 标准 OneBot → 真实 TTS`

默认配置 [`config/config.example.toml`](config/config.example.toml) 的 `onebot.mode = "local_echo_ws"` 会在本机自动拉起标准 RFC 6455 OneBot v11 回声 WebSocket 服务端：

```powershell
$env:PYTHONPATH = "src"

# 1. 运行端到端演示（包含：未获选唤醒忽略 + 获选 -> 标准 OneBot WS -> 真实 TTS 出声与落盘）
python -m lx04_onebot --demo

# 2. 单句脚本测试
python -m lx04_onebot --send "你好，帮我测一下本地 OneBot 语音播报"

# 3. 交互式终端对话
python -m lx04_onebot --repl

# 注：加上 --no-play 可静默只写 WAV 到 audio_cache/ 不外放扬声器
```

#### 对接 AstrBot

1. 复制 `config/config.example.toml` 为 `config/config.local.toml`（已被 `.gitignore` 忽略），或直接在下方浏览器基础设置页中修改并保存；
2. 在 AstrBot（WebUI 常见为 `http://127.0.0.1:6185`）中启用 OneBot v11（`aiocqhttp`）反向 WebSocket（常见端口 `6199`）；
3. 将 `onebot.mode` 改为 `"reverse_ws"`，填入实际 `reverse_ws_url = "ws://<宿主机IP>:6199/ws"`；若启用了 Token，请通过环境变量 `LX04_ONEBOT_ACCESS_TOKEN` 或设置页本地输入（写入未追踪的 `config/secrets.local.json`）；
4. 如需表情联动、TTS 分段和 AstrBot 内置辅助指令，请安装独立插件仓库：**[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)**；
5. 暂时没有 AstrBot 时，可在另一个终端运行 `python -m lx04_onebot --echo-server --port 6199` 测试跨进程 `reverse_ws`。

### 3.3 浏览器打开：表情角色 / 基础设置 / 额度状态看板

启动统一本地 Web 服务。**注意端口**：PhoneBox 电脑管理页常见占用 `http://127.0.0.1:8765/settings`；本仓预览服务现网常用 **`http://192.168.31.161:8875`**（文档若仍写 `:8765` 仅作历史默认，**实现时不得抢 PhoneBox 的 8765**）。供局域网访问时可传 `--host 0.0.0.0` 与显式 `--port`：

```powershell
$env:PYTHONPATH = "src"
python -m lx04_onebot --serve
```

在浏览器中打开（本仓默认端口 **`:8875`**，避开 PhoneBox 电脑管理页默认 **`:8765`**）：

- **PhoneBox 表情球页面（音箱侧，主路线）**：`http://127.0.0.1:8875/phonebox/orb`
  - 作为官方 PhoneBox 的 `laoai-orb` 页面承载（`Pages` + `Custom HTML` / 网页地址组件）；支持圆角安全边距长文本自动滚动、问句自动收起、真实 5 段音频频谱与播报完自动回 PhoneBox 主页；页面内**不含任何配置表单**。
- **PhoneBox 电脑管理配置页（两个正交下拉）**：`http://127.0.0.1:8875/phonebox/settings`
  - 供电脑端从 PhoneBox 管理页（`http://127.0.0.1:8765/settings`）侧配置 **维度 A · 对话模式** × **维度 B · 唤醒来源**，并支持一键 `PUT /api/settings` 写入 PhoneBox `laoai-orb` 页面或导出页面 JSON（也可用命令行 `python scripts/phonebox_sync.py --install`）。
- **表情角色（Powered by Aora Bot）& 实时文字对话联调**：`http://127.0.0.1:8875/orb`（勿与 PhoneBox 8765 冲突）
  - 已接入 MIT 主线 [sam70361/aora-bot](https://github.com/sam70361/aora-bot)（`@aora-bot/element@0.3.0`）`<aora-bot>` Web Component，映射空闲 `idle` / 聆听 `listening` / 思考 `thinking` / 说话 `dictating`；在老 WebView 上自动走 CSS 表情球降级（[`docs/webview-compat.md`](docs/webview-compat.md)）。
  - 右上角支持 **「4 寸屏预览 (800×480)」**。
- **电脑端完整基础设置页**：`http://127.0.0.1:8875/settings`（音箱 4 寸屏访问时自动锁定为只读跳转提示，引导至电脑管理页）
  - 保存仅写入本地忽略文件 `config/config.local.toml` 与 `config/secrets.local.json`，不污染仓库。
- **编码与额度状态看板预览（额外能力，非基础配置）**：`http://127.0.0.1:8875/status`
  - 基于 **Swiper (MIT)** + **Chart.js (MIT)** + **Lucide (ISC)**（老 WebView 下自动降级 CSS 轮播与条形图）；
  - 默认读取无密钥示例 [`config/status.sample.json`](config/status.sample.json)；运行采集器写入被忽略的 `config/status.local.json` 后自动接管展示：

```powershell
$env:PYTHONPATH = "src"
# 复制 config/status.sources.example.toml -> config/status.sources.local.toml 后执行：
python -m lx04_onebot --collect-status
```

- **模式 3 PC 回环**：将维度 A 设为「实时对话」并保持 `realtime.provider = "local_loopback"`，即可在 `/orb` 做文字 → 实时对话 → TTS 联调；云厂商实流仍为占位。

---

## 4. LX04 刷机、安装与 SP5.5 实机部署（已拆至 `lx04-flash`）

> [!CAUTION]
> **刷机、刷前备份、社区官改 SP5.5 指南、Kiosk APK 安装授权与 SP5.5 `logcat` 采样脚本已全部迁至独立仓库：[https://github.com/gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)**。
> - **绝对红线**：先在电脑跑 `-DryRun` 演练；翻看机身底标严格确认是 **`LX04`**；**严禁将 LX04 固件或脚本用于 `X08E` 或其他机型**；务必先备份再刷 **社区官改 SP5.5**；不要反编译闭源 Nabu APK；官方截流正则以实机 `MICO.cap`/`MICO.speech` 为准，已验证可用；仍不要编造未采样过的路径。

简明联动步骤（刷机与 Path B 截流已在本机 LX04 验证；下列安装/地址配置仍按实机迭代）：

1. 前往 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** 按顺序完成 `-DryRun` → 底标确认与设备检查 → 备份 → 刷入社区官改 SP5.5。
2. 在本仓库 [`device/android-webview-kiosk/`](device/android-webview-kiosk/README.md) 使用本机 Android SDK 同时构建薄 Kiosk 主壳与跨 UID 看护 Debug APK（`:app:assembleDebug` + `:reopen:assembleDebug`），或从 [GitHub Actions](https://github.com/gundamff/lx04-onebot/actions/workflows/build-kiosk-apk.yml) 下载 `app-debug` 与 `reopen-debug` 两个调试 APK（仓库不提交 `*.apk` 与 `gradle-wrapper.jar`）。
3. 使用 `lx04-flash` 的 `scripts/04-install-app-and-grant.ps1` 安装主壳 APK（图标名 **老爱桌面**，负责后台 `KioskKeepAliveService` TTS 播报与设备侧 `LocalAudioGate` 静音保活）并授予权限，再一并安装 `reopen-debug.apk`（独立包 `io.github.gundamff.lx04onebot.reopen`，图标名 **老爱桌面·看护**）。表情球显示优先通过电脑端 `http://127.0.0.1:8875/phonebox/settings` 或 `python scripts/phonebox_sync.py --install` 注册为官方 PhoneBox 页面（`http://<电脑局域网IP>:8875/phonebox/orb`）；旧壳内 `/orb` 覆盖层仅作过渡兼容（入口说明见 [`device/android-webview-kiosk/MICOLAUNCHER-ENTRY.md`](device/android-webview-kiosk/MICOLAUNCHER-ENTRY.md)）。
4. 使用 `lx04-flash` 的 `scripts/05-capture-logcat-sp55.ps1` 抓取实机 `logcat` 核对 Goldloli 唤醒/获选/ASR 路径（Goldloli 仅在原厂 `2.42.118` 上验证过），脱敏后再将实测正则填入本机 `config/config.local.toml`。

详见 [`docs/hardware-notes.md`](docs/hardware-notes.md) 与 [gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)。

---

## 5. 本仓库目录结构

```text
lx04-onebot/
├── README.md                            # 总览、三仓分工、电脑端试跑与部署指针
├── pyproject.toml                       # Python 包元信息（纯标准库起步，可选 ws/tts/dev）
├── device/                              # 音箱端板端说明与薄 Android WebView/Kiosk 脚手架（不提交 APK）
│   ├── README.md
│   └── android-webview-kiosk/
├── config/
│   ├── config.example.toml              # 无密钥基础配置模板（三模式/OneBot/TTS/Aora 角色与屏幕/维护）
│   ├── status.sample.json               # 额外额度与编码状态页无密钥示例数据
│   ├── status.sources.example.toml      # 本机额度采集源示例配置
│   ├── dsh-tavern-companion.example.toml
│   ├── hermes-companion.example.toml
│   └── expression_packs/                # Aora Bot 角色预设目录
├── third_party/                         # 前端 vendoring 组件的上游许可证与商标声明
├── src/lx04_onebot/                     # 音箱主体应用核心逻辑 & 电脑端预览运行时
│   ├── config.py / models.py / pipeline.py
│   ├── wake/ / asr/                     # 唤醒/ASR 接口与 Path B 官方 logcat 截流（`MICO.cap`/`MICO.speech` 已实机验证）
│   ├── onebot/                          # OneBot v11 编解码 + 正/反向 WS + 纯标准库 WS + 本地回声
│   ├── realtime/                        # 模式 3 实时对话中立接口 + adapter 骨架 + PC local_loopback
│   ├── phonebox/                        # 官方 PhoneBox 公开 HTTP API 客户端与页面/Custom HTML 构建器（不碰 APK）
│   ├── tts/                             # 真实 TTS（Windows SAPI/macOS/Linux/edge-tts/WAV 兜底）+ 5 段真实 PCM 频谱提取
│   ├── plugins/                         # 宿主插件加载注册器（支持仓内与外部独立仓库路径加载）
│   ├── bridge/                          # OneBot -> 日常管理转发桥接口契约与 Stub
│   └── web/                             # 统一 Web 服务（:8875；/phonebox/orb + /phonebox/settings + /orb + /settings + /status）
├── plugins/                             # 仓内保留插件与外部仓库指针
│   ├── README.md
│   ├── plugin-manifest.schema.json
│   ├── astrbot-companion/README.md      # 指针 -> https://github.com/gundamff/lx04-astrbot-plugin
│   ├── quota-status-board/              # [prototype] 本机额度采集 -> config/status.local.json
│   ├── dsh-tavern-companion/            # [prototype] DSH 酒馆原型（后续可独立拆仓）
│   └── hermes-companion/                # [prototype] Hermes 原型（后续可独立拆仓，不碰 Nabu APK）
├── docs/                                # 架构、模块、WebView 兼容、硬件整合说明、参考、路线图与可选伴随屏融合口径
└── tests/                               # 单元测试、端到端联调与仓边界校验
```

---

## 6. 开源致谢与许可证

- **Powered by Aora Bot**：表情角色引擎使用 [sam70361/aora-bot](https://github.com/sam70361/aora-bot) 当前 **MIT** 主线（`@aora-bot/element@0.3.0`）；上游 `LICENSE` 与 `TRADEMARKS.md` 保留在 [`third_party/aora-bot/`](third_party/aora-bot/)。遵循其商标政策：本项目不命名为 Aora Bot 或易混淆名称，不使用其官方 logo 作为本产品图标。
- **状态看板前端组件**：使用 **Swiper** (`swiper@14.5.0`, MIT)、**Chart.js** (`chart.js@4.6.2`, MIT) 与 **Lucide** (`lucide@1.87.0`, ISC)，上游许可文件均保留在 [`third_party/`](third_party/README.md)。
- 编码与额度状态页的轮播与本地 JSON 驱动思路参考 [syu-lk4b/xiaoai-lx04-agent-screen](https://github.com/syu-lk4b/xiaoai-lx04-agent-screen)（MIT，基于 [cenzihao1987-svg/lx04-status-display](https://github.com/cenzihao1987-svg/lx04-status-display)），未整包引入其代码，未复制背景视频，已剔除 Mac 专用功能。
- 设备侧唤醒/识别主路径参考并拟适配 [Goldloli/xiaoai-deepseek-lx04](https://github.com/Goldloli/xiaoai-deepseek-lx04)（Apache 2.0）。
- **本项目许可证：许可待定（License TBD）**。当前阶段暂不添加仓库根目录 `LICENSE` 或 `NOTICE` 文件。
