# lx04-onebot

把 **小米小爱触屏音箱 LX04** 打造成以**最佳体验**为目标的桌面 AI 语音助手：设备侧推荐底座为 **社区官改 SP5.5**，音箱主体应用承载自定义表情球、基础配置、三种对话模式（官方原版小爱 / OneBot 协议后端 / 双向实时语音后端）、唤醒/听写旁路与播报。

> [!WARNING]
> **当前状态：实机尚未到手（机器 2026-12-04 才到手，尚未在 LX04 实机验证）**  
> - **今晚电脑端已可实际跑通**：`文字 → 标准 OneBot v11（本地回声 WS / AstrBot）→ 真实 TTS 出声与落盘音频`，以及电脑浏览器里的 **统一基础设置页**、**表情球实时预览**、**编码/额度状态页预览**，还有 `flash/` 脚本的 `-DryRun` 与型号红线自检。  
> - **尚未在 LX04 实机验证的部分**：社区官改 SP5.5 刷机实操、`flash/` 实机执行、`Goldloli` logcat 旁路在 SP5.5 上的真实日志路径、板端主体应用 APK 打包/WebView/保活与音频焦点、状态页在 LX04 屏幕上的实际部署效果。绝不编造“已在 LX04 实机跑通”。

---

## 1. 仓库三大组成（严格拆分，互不混杂）

本仓库按职责明确拆为 **三块**，刷机脚本和各平台插件均**不揉进**音箱主体应用：

| 组成部分 | 对应目录 | 核心职责与边界 | 当前状态 |
| :--- | :--- | :--- | :--- |
| **① 音箱主体应用** | [`device/`](device/README.md) + [`src/lx04_onebot/`](src/lx04_onebot/) + [`config/`](config/) | **安装到 LX04 音箱中的主体应用**：自定义表情球、基础配置、三种对话模式（官方原版小爱 / OneBot 后端 / 双向实时语音后端）、唤醒/听写旁路和播报。<br>`src/lx04_onebot/` 同时作为今晚电脑端开发与试跑预览入口；其 [`src/lx04_onebot/plugins/`](src/lx04_onebot/plugins/) **仅作为外部 `plugins/` 目录的清单加载注册器与抽象接口**，不含刷机脚本，也不含任何平台插件本体。<br>板端薄 WebView 壳见 [`device/android-webview-kiosk/`](device/android-webview-kiosk/README.md)（可构建脚手架，**未实机验证**；老 WebView 降级见 [`docs/webview-compat.md`](docs/webview-compat.md)）。 | 电脑端核心逻辑、OneBot、TTS 与 Web 预览已可跑；WebView 降级与 Kiosk 工程已预备；SP5.5 实机安装/旁路待验证 |
| **② 刷机和安装脚本** | [`flash/`](flash/README.md)（独立顶层目录） | **LX04 设备准备与部署流程**：核对底标 `LX04`、读取当前固件并备份、社区官改 **SP5.5** 底座刷机核对指南、安装音箱主体应用与授予权限、SP5.5 `logcat` 采样核对。<br>严格拒绝 `X08E` 及任何非 `LX04` 设备；**不内置固件镜像**，仅引用 `https://xiaoai.qgmzmy.me/lx04/rom`。 | 安全检查逻辑已单测，支持 `-DryRun` 演练；**尚未实机验证（2026-12-04 才到手）** |
| **③ 各 Agent 适配插件** | [`plugins/`](plugins/README.md)（独立顶层目录） | **面向各平台的额外扩展能力**：**AstrBot**、**DSH 酒馆**、**Hermes** 等适配插件，以及额外能力 **编码与额度状态看板** 桥接。安装时可按需选择装到 **音箱（`speaker`）** 或运行在 **电脑（`pc`）**；插件选项不进基础设置页。 | **第一版仅保留插件接口、目录与清单占位**，具体平台按优先级后续对接（不假装已完成） |

### 目标、推荐底座与功能分工口径

- **目标**：追求**最佳体验**，而不是“尽量保留原厂系统”。
- **推荐设备底座**：**社区官改 SP5.5**（刷完多为「2.99.99 开发版」，从「英语绘本」进入完整安卓桌面）。刷 SP5.5 **不等于**安装闭源 Nabu，本项目**不反编译也不修改 Nabu 官方签名 APK**。
- **音箱基本功能不外移**：自定义表情球、基础配置、唤醒/听写旁路和播报都属于**音箱主体应用**的核心能力；电脑浏览器打开同一套设置页与预览，是为了避免在 4 寸屏上输入长令牌以及实机到手前联调，**绝不是**把功能从音箱上拿掉。
- **额外能力与未来桥接边界**：
  - **编码与额度看板**（OpenCode Go、Cursor、Gemini / 反重力）属于额外能力，**不放进基础配置**；额度数字由本机或局域网桥接服务写入本地忽略文件提供（仓库不放任何真实 Token）。
  - **`OneBot → 「日常管理」` 转发桥**（[`src/lx04_onebot/bridge/`](src/lx04_onebot/bridge/)）当前仅预留抽象接口与显式未实现的 Stub，**尚未打通**。

---

## 2. 三种并列对话模式（音箱主体应用基础配置内可选）

在基础设置中提供三项并列单选：

1. **模式 1 · 官方原版小爱（`stock_xiaoai`）**：不接管问答，唤醒后完全走原厂小爱。**此模式下绝不停用米家**（配置校验内建红线保护）。
2. **模式 2 · OneBot 协议后端（`onebot`）**：沿用原厂「小爱同学」唤醒与多设备就近仲裁，本机获选后接手，将原厂 ASR 识别文本通过标准 **OneBot v11**（支持正向/反向 WebSocket 及本地回声测试）发给电脑上的机器人（如家里 X1 上的 **AstrBot**，其 WebUI 常见为 `http://127.0.0.1:6185`，反向 WS 端口常见为 `6199`，地址全部通过配置项指定），再经可配置 TTS 播报。
   - **交互边界说明**：模式 2 是**一问一答（Turn-based）**链路，在随时半句插话/全双工抢话能力上弱于实时语音方案，换取完全开放的 OneBot 生态与透明可控的文本/TTS 链路。
3. **模式 3 · 双向实时语音 / 双向 TTS 后端（`realtime_voice`）**：类似 `deploy-nabu-lx04` 的实时语音体验，但**不锁死 Nabu 闭源体系**；直接对接 **OpenAI Realtime**、**Gemini Live**、**豆包 Seeduplex**、**Hermes** 或兼容端点。唤醒仍可由小爱接手，随后把麦克风和喇叭移交实时会话。**此模式下对话本身不走 OneBot**。第一版先留好配置结构与中立接口（[`src/lx04_onebot/realtime/`](src/lx04_onebot/realtime/base.py)），后续按优先级逐平台对接。

### 基础配置范围边界

- **放进基础配置的**：对话模式三选一（含模式 3 所需的实时语音后端地址与本地密钥）、连接（电脑地址和端口、OneBot 正向/反向 WebSocket、访问令牌、机器人标识、连接状态、自动重连、测试连通）、唤醒与拾音（固定原厂「小爱同学」、获选后是否接手、聆听超时）、播报（电脑下发/本机 TTS、音色、语速、音量、是否允许插话）、表情球与屏幕（主题/表情包选择与导入、空闲/聆听/思考/说话显示、字幕开关与字号、空闲时表情球/时钟/息屏、亮度与自动息屏）、维护（设备名称、设置页本地 PIN 保护、运行日志、应用版本、恢复默认）。
- **明确不放进基础配置的**：各平台 LLM API 密钥与选模型（模式 3 实时语音自身后端地址和密钥除外）、额度看板、智能家居，以及某个插件自己的选项。
- **密钥安全**：所有访问令牌、API 密钥、PIN 码仅存环境变量或已被 `.gitignore` 忽略的 `config/secrets.local.json`，**绝不写入示例配置或提交到仓库**。

---

## 3. 今晚在电脑上安装与试跑（无需等待硬件）

### 3.1 环境与安装

仅需 **Python 3.11+**，克隆后开箱零外部依赖即可跑通全部电脑端预览与联调功能（无需额外 Node 构建步骤：前端所用的 MIT 主线 **Aora Bot** Web Component 与 **Swiper / Chart.js / Lucide** 看板构建产物已直接 vendoring 至 `src/lx04_onebot/web/static/vendor/`，上游许可证与商标声明保留在 [`third_party/`](third_party/README.md)；后端内建纯标准库 RFC 6455 `ws://` 客户端/服务端、本地 OneBot 回声服务、Windows SAPI 离线中文人声 / macOS `say` / Linux `espeak-ng` + 纯标准库 WAV 兜底合成，以及统一 Web 预览服务）：

```powershell
# Windows PowerShell 试跑验证
$env:PYTHONPATH = "src"

# 1. 运行单元测试（含 OneBot、TTS、Aora Bot / 看板 Web 预览、插件注册与 flash 安全检查）
python -m pytest

# 2. 校验无密钥示例配置
python -m lx04_onebot --check-config config/config.example.toml
```

（若在其他 Shell 或已执行 `pip install -e .`，可用 `PYTHONPATH=src python ...` 或直接运行 `lx04-onebot`。）

#### 可选增强依赖（按需安装）

```bash
# 如需连接 wss:// 加密 WebSocket 或更丰富的 WS 特性：
pip install -e ".[ws,dev]"

# 如需更自然的神经网络中文语音（edge-tts）：
pip install -e ".[tts]"
```

**TTS 引擎策略与无引擎兜底**：
- 默认 `tts.provider = "auto"`：
  - **Windows**：自动调用内置离线 SAPI（如 `Microsoft Huihui Desktop` 中文女声），直接合成真实人声 `.wav` 落盘到 `audio_cache/`（已被 `.gitignore` 忽略）并可经扬声器出声；
  - **macOS**：自动调用内置 `say` 合成 `.wav` 并播放；
  - **Linux**：自动检测 `espeak-ng` / `espeak`（或将 `tts.provider` 设为 `local_command` 接入离线 **Piper** / **Sherpa-ONNX**）；
  - **若本机未安装任何语音引擎**：自动回退到纯 Python 标准库 `wav_fallback`，仍会生成真实可播放的 `.wav` 音频文件写到 `audio_cache/`（并在网页端 `<audio>` 中播放），**绝不会只做 console stub**。

### 3.2 命令行试跑：`文字 → 标准 OneBot → 真实 TTS`

默认配置 [`config/config.example.toml`](config/config.example.toml) 的 `onebot.mode = "local_echo_ws"` 会在本机自动拉起标准 RFC 6455 OneBot v11 回声 WebSocket 服务端，**没有 AstrBot 也能验完真协议帧 + 真 TTS**：

```powershell
# PowerShell（Windows）
$env:PYTHONPATH = "src"

# 1. 运行端到端演示（包含：未获选唤醒忽略 + 获选 -> 标准 OneBot WS -> 真实 TTS 出声与落盘）
python -m lx04_onebot --demo

# 2. 单句脚本测试（将任意文本发给 OneBot 后端并生成/播报音频）
python -m lx04_onebot --send "你好，帮我测一下本地 OneBot 语音播报"

# 3. 交互式终端对话
python -m lx04_onebot --repl

# 注：加上 --no-play 可静默只写 WAV 到 audio_cache/ 不外放扬声器
```

#### 对接家里 X1 上的 AstrBot

1. 复制 `config/config.example.toml` 为 `config/config.local.toml`（已被 `.gitignore` 忽略），或直接在下方浏览器基础设置页中修改并保存；
2. AstrBot 本机管理 WebUI 常见为 `http://127.0.0.1:6185`，请在 AstrBot 中启用 OneBot v11（`aiocqhttp`）反向 WebSocket（常见端口 `6199`）；
3. 将 `onebot.mode` 改为 `"reverse_ws"`，填入实际 `reverse_ws_url = "ws://<X1内网IP>:6199/ws"`；若启用了 Token，请通过环境变量 `LX04_ONEBOT_ACCESS_TOKEN` 或设置页本地输入（写入未追踪的 `config/secrets.local.json`）；
4. 如果暂时没有 AstrBot，也可以在另一个终端跑 `python -m lx04_onebot --echo-server --port 6199`，测试真实跨进程 `reverse_ws` 联调。

### 3.3 浏览器打开：表情球 / 基础设置 / 额度状态页预览

启动统一本地 Web 服务（默认 `http://127.0.0.1:8765`）：

```powershell
$env:PYTHONPATH = "src"
python -m lx04_onebot --serve
```

在电脑浏览器中打开：

- **表情角色（Powered by Aora Bot）& 实时文字对话联调**：`http://127.0.0.1:8765/orb`
  - 已接入 MIT 主线 [sam70361/aora-bot](https://github.com/sam70361/aora-bot)（`@aora-bot/element@0.3.0`）的 `<aora-bot>` Web Component 真实角色引擎，并完整映射至本项目状态机：
    - **空闲 `idle`** → `idle`（自然呼吸眨眼 + 偶发闲置小动作；仍支持切换时钟 / 息屏待机）；
    - **聆听 `listening`** → `listening` + `emphasis` 放大聚睛 + 轻跳 + 拾音光晕；
    - **思考 `thinking`** → `thinking`（上望扫描 + 思维气泡点特效）；
    - **说话 `speaking`** → `dictating`（动态张嘴说话 + 声波特效，支持回放 `<audio>` 联动）；
  - 右侧支持一键试换多种 Aora 角色/画风预设，并可直接输入文字触发真实 `OneBot → TTS` 闭环；
  - 右上角可点击 **「4 寸屏预览 (800×480)」** 直观预览 LX04 屏幕比例，角色与字幕自动按 800×480 适配缩放。
- **统一基础设置页（音箱与浏览器同套页面）**：`http://127.0.0.1:8765/settings`
  - 修改对话模式、OneBot 正/反向 WS 连接与「测试连通」、唤醒超时、TTS 音色/语速/音量与「试听」、**Aora 角色预设与角色/画风/变体/配色/脸型实时预览**（支持 `.json` 预设导入）、设备名/本地 PIN/日志/恢复默认；
  - 保存只写入本地忽略文件 `config/config.local.toml` 与 `config/secrets.local.json`，不污染仓库。
- **编码与额度状态看板预览（额外能力，非基础配置）**：`http://127.0.0.1:8765/status`
  - 采用 **Swiper (MIT)** 多页触控轮播 + **Chart.js (MIT)** 环形额度仪表盘/占比对比图 + **Lucide (ISC)** 矢量图标重做，具备 HUD 顶栏时钟、数据源呼吸灯、自动轮播开关与进度条，以及 4 寸屏 800×480 适配；
  - 展示 **OpenCode Go**、**Cursor**、**Gemini / 反重力** 额度仪表盘、编码任务与本机桥接遥测、以及插件与实机就绪清单（不含 Mac 专用功能与第三方版权背景视频）；
  - 默认读取无密钥示例 [`config/status.sample.json`](config/status.sample.json)；运行采集器写入被忽略的 `config/status.local.json` 后刷新即可接管展示：

```powershell
$env:PYTHONPATH = "src"
# 先复制 config/status.sources.example.toml → config/status.sources.local.toml，并按需写 feeds
python -m lx04_onebot --collect-status
```

- **模式 3 PC 回环**：在基础设置中将对话模式设为「双向实时语音」，并保持 `realtime.provider = "local_loopback"`（见 [`config/config.example.toml`](config/config.example.toml)），即可在 `/orb` 做文字→Mode3→TTS 联调；云厂商实流仍为占位。

### 3.4 今晚预览刷机/安装脚本（`-DryRun`，不接设备）

```powershell
powershell -ExecutionPolicy Bypass -File .\flash\01-check-device.ps1 -DryRun
powershell -ExecutionPolicy Bypass -File .\flash\04-install-app-and-grant.ps1 -DryRun
```

---

## 4. 明天（2026-12-04 晚）LX04 实机步骤与 SP5.5 刷机风险

> [!CAUTION]
> **尚未实机验证（机器 2026-12-04 才到手）· 绝对安全红线**：
> 1. **到手第一步先翻看机身底标，确认型号严格为 `LX04`**。
> 2. **绝对不要**用任何 LX04 固件或 `flash/` 脚本去刷家里现有的 **X08E**！所有 [`flash/`](flash/README.md) 脚本检测到非 `LX04` 或 `X08E` 均会立即退出。
> 3. **本仓库不内置任何固件镜像**，固件仅引用社区资料站 [https://xiaoai.qgmzmy.me/lx04/rom](https://xiaoai.qgmzmy.me/lx04/rom)。

### 实机操作顺序（按 `flash/` 编号逐步执行）

1. **核对底标并查当前固件**（[`flash/01-check-device.ps1`](flash/01-check-device.ps1)）：先亲眼核对底标严格为 **`LX04`**（绝不碰 X08E），开机记录当前固件版本号、屏幕批次特征与网络信息。
2. **做好刷前备份**（[`flash/02-backup-device.ps1`](flash/02-backup-device.ps1)）：先保存机内只读系统快照并按社区流程完成必要底层备份（备份仅留本机 `dumps/` / `flash/backups/`，绝不提交到仓库）。
3. **刷入社区官改 SP5.5 底座**（[`flash/03-flash-sp55-guide.md`](flash/03-flash-sp55-guide.md)）：固件出处为 [xiaoai.qgmzmy.me/lx04/rom](https://xiaoai.qgmzmy.me/lx04/rom)（站点文件日期停在约 `2024-03-22`，文件名里的「最新」仅是当年标签）。刷完 SP5.5 多显示为 **「2.99.99 开发版」**，通过 **「英语绘本」** 进入安卓桌面。
4. **安装音箱主体应用与授权**（[`flash/04-install-app-and-grant.ps1`](flash/04-install-app-and-grant.ps1)）：完成板端主体应用封装后安装 APK，并核对 `READ_LOGS`、悬浮窗与电池优化白名单等授权（本步骤尚未实机验证）。
5. **实机核对 Goldloli logcat 路径（关键必做！）**（[`flash/05-capture-logcat-sp55.ps1`](flash/05-capture-logcat-sp55.ps1)）：
   - 本项目设备侧唤醒/ASR 主路径复用并适配 [**Goldloli/xiaoai-deepseek-lx04**](https://github.com/Goldloli/xiaoai-deepseek-lx04)（Apache 2.0，保留原厂「小爱同学」和原厂 ASR/TTS，从 logcat 旁路取识别文本）；
   - **但 Goldloli 只在原厂 `2.42.118` 上验证过，刷到 SP5.5 后日志路径、Tag、获选字段与原厂播报抑制行为都可能不同**，**实机必须重新抓 logcat 核对**，不能假定原厂路径在 SP5.5 上原样可用；
   - 将核对后的正则填入本地 `config/config.local.toml` 的 `[device.logcat_patterns]` 并用 `WakeLogcatParser` / `AsrLogcatParser` 离线回放验证。
6. **联调主体应用与可选插件**：在电脑浏览器打开同一套基础设置页配置 AstrBot 地址与本地 Token，验证三种对话模式与音箱播报闭环；按需后续对接 `plugins/` 下的平台插件。
   - **备用验通路**：若明晚主路径（SP5.5 上 Goldloli logcat 旁路）一时未就绪，可临时借助 [`yihong0618/xiaogpt`](https://github.com/yihong0618/xiaogpt)（免 root、走小米云接口，LX04 可能需要 `--use_command`）先验证音箱发声与交互，但它不是本项目的主架构。

### 固件三类说明与风险速查（来源：`xiaoai.qgmzmy.me/lx04/rom`）

| 类别 | 包含版本与特征 | 建议与风险提示 |
| :--- | :--- | :--- |
| **官改** | **SP2**（2.31.16 等早期包）、**SP4**（2.99.99）、**SP5**（2.34.5）、**SP5.5（推荐首选）**（刷完多为「2.99.99 开发版」，从「英语绘本」进安卓桌面；Nabu 和 `xiaoai-lx04-agent-screen` 均按它写）、**SP6**（目录内为 `Image sp6.zip`，入口改为「更多桌面」） | **首选 SP5.5**。**不要把 SP6 当首选**（验证少，有锁屏相册、米家、个别重启问题）。**特别注意**：官改文件夹里的 `mi_AS04-rom-user-2.6.8.rar` 其实是**官方包**，不要当官改刷！ |
| **正式版** | 主要是 `Lx04-2.30.4`；教程「恢复官方」常用 `2.6.8` | 仅作救命包，不作日常系统。**高风险**：2020 年后部分机换过屏，刷 `2.6.8` 会花屏，2021 年后有变砖报告；从 SP5.5 或高于 2.99 刷回官方也可能先花屏，需配网后走官方更新。 |
| **工程 ROM** | 更接近工程机 / AOSP | **不要用**：站点写明部分机型花屏且暂无解决方法，且通常保不住原厂唤醒。 |

更详细的实机勘察清单见 [docs/hardware-notes.md](docs/hardware-notes.md) 与 [flash/README.md](flash/README.md)。

---

## 5. 状态页在 LX04 实机上的部署规划（尚未实机验证）

额度与编码状态页属于**额外能力**（不放进基础配置，对应插件清单见 [`plugins/quota-status-board/plugin.json`](plugins/quota-status-board/plugin.json)）：

1. 在电脑或局域网宿主机（如 X1）配置 [`config/status.sources.example.toml`](config/status.sources.example.toml) → `config/status.sources.local.toml`，用 feed 文件或 HTTP hook 接入 OpenCode Go / Cursor / Gemini（密钥只放 `secrets.local.json`），然后运行 `python3 -m lx04_onebot --collect-status` 写入被忽略的 `config/status.local.json`；无本地文件时 `/status` 仍回落示例 JSON，**不会**把 sample 数字伪装成 live；
2. 在刷好 **SP5.5** 的 LX04 上，从「英语绘本」进入安卓桌面后，使用轻量 WebView / 全屏 Kiosk 浏览器打开 `http://<宿主机内网IP>:8765/status`（或在音箱主体应用 WebView 容器里在 `/orb` 表情球与 `/status` 状态轮播间切换）；
3. **当前状态：采集桥接已可在 PC 运行；尚未在真实 LX04（Android 8.1 WebView 内核）上实机验证轮播**；页面侧已加老 WebView 降级（见 [`docs/webview-compat.md`](docs/webview-compat.md)），板端可用 [`device/android-webview-kiosk/`](device/android-webview-kiosk/README.md) 自行构建安装，实机核验仍待机器到手。

---

## 6. 仓库目录结构（三大组成一目了然）

```text
lx04-onebot/
├── README.md                            # 总览、三块组成、今晚电脑试跑与明晚实机步骤
├── pyproject.toml                       # Python 包元信息（纯标准库起步，可选 ws/tts/dev）
│
├── 【第 1 块：安装到音箱中的主体应用（含今晚电脑预览/联调入口）】
├── device/
│   └── README.md                        # 音箱主体应用板端落位与 Goldloli 旁路适配说明（刷机脚本已外迁至 flash/）
├── config/
│   ├── config.example.toml              # 无密钥基础配置模板（三模式/OneBot/TTS/Aora 角色与屏幕/维护）
│   ├── status.sample.json               # 额外额度与编码状态页无密钥示例数据
│   └── expression_packs/                # Aora Bot 角色预设目录（支持自定义 JSON 导入）
├── third_party/                         # 前端 vendoring 组件的上游许可证与商标声明（根目录暂不附 LICENSE）
│   ├── README.md                        # 第三方组件版本、路径与合规清单
│   ├── aora-bot/                        # @aora-bot/element (MIT) LICENSE 与 TRADEMARKS.md
│   ├── swiper/                          # swiper (MIT) LICENSE
│   ├── chartjs/                         # chart.js (MIT) LICENSE.md
│   └── lucide/                          # lucide (ISC) LICENSE
├── src/lx04_onebot/                     # 音箱主体应用核心逻辑 & 电脑端开发/试跑入口（不含刷机脚本与插件本体）
│   ├── config.py                        # TOML 配置加载/校验/本地持久化与基础设置视图
│   ├── models.py                        # 三模式、状态机、表情球与 TTS 结果模型
│   ├── pipeline.py                      # 一问一答编排器（联动表情球状态）
│   ├── wake/                            # 唤醒/获选接口 + Goldloli logcat 占位解析器
│   ├── asr/                             # 原厂 ASR 文本提取接口 + 占位解析器
│   ├── onebot/                          # OneBot v11 编解码 + 正/反向 WS + 纯标准库 WS + 本地回声
│   ├── realtime/                        # 模式 3 双向实时语音中立抽象接口（第一版占位）
│   ├── tts/                             # 真实 TTS（Windows SAPI/macOS/Linux/edge-tts/WAV 落盘兜底）
│   ├── plugins/                         # 仅做外部 plugins/ 的清单加载注册器与抽象接口（无平台插件实现）
│   ├── bridge/                          # OneBot -> 日常管理转发桥接口契约与未实现 Stub
│   └── web/                             # 统一 Web 服务（表情球预览 + 基础设置 + 额度状态页）
│
├── 【第 2 块：独立刷机和安装脚本（尚未实机验证，机器 2026-12-04 到手）】
├── flash/
│   ├── README.md                        # 刷机/安装总说明、LX04 红线与 ROM 三类风险表
│   ├── _guard_lx04.ps1                  # 公共 LX04 型号与底标红线校验（拒绝 X08E / 非 LX04）
│   ├── check-lx04-adb.sh                # POSIX Shell 版安全检查伴随脚本
│   ├── 01-check-device.ps1              # 第 1 步：核对底标 LX04 + 查当前固件版本
│   ├── 02-backup-device.ps1             # 第 2 步：记录当前固件与系统快照备份到 dumps/
│   ├── 03-flash-sp55-guide.md           # 第 3 步：社区官改 SP5.5 底座刷机核对说明（不内置镜像）
│   ├── 04-install-app-and-grant.ps1     # 第 4 步：安装主体应用 APK 与授予所需权限
│   └── 05-capture-logcat-sp55.ps1       # 第 5 步：SP5.5 实机抓 logcat 核对 Goldloli 路径
│
├── 【第 3 块：独立各 Agent 适配插件（PC prototype 适配器；深度耦合待后续）】
├── plugins/
│   ├── README.md                        # 插件机制规范、安装位置（音箱/电脑）与对接优先级
│   ├── plugin-manifest.schema.json      # plugin.json 清单 Schema
│   ├── astrbot-companion/               # [prototype] AstrBot 伴随（探测/表情/TTS 分段）
│   ├── dsh-tavern-companion/            # [prototype] DSH 酒馆 persona / mood 映射
│   ├── hermes-companion/                # [prototype] Mode 3 handoff hooks（不碰 Nabu APK）
│   └── quota-status-board/              # [prototype] 本机额度采集 → status.local.json
│
├── docs/                                # 架构、硬件风险、模块、参考与路线图文档
└── tests/                               # 单元测试、本地端到端联调与 flash 安全红线单测
```

---

## 7. 开源致谢与许可证

- **Powered by Aora Bot**：表情角色引擎使用 [sam70361/aora-bot](https://github.com/sam70361/aora-bot) 当前 **MIT** 主线（`@aora-bot/element@0.3.0`，代码与角色设计均为 MIT，未使用 `emotion-ball` 旧分支或旧社区许可视觉资产）；上游 MIT 版权声明与 `TRADEMARKS.md` 保留在 [`third_party/aora-bot/`](third_party/aora-bot/)。遵循其商标政策：本项目不命名为 Aora Bot 或易混淆名称，不使用其官方 logo 作为本产品图标。
- **状态看板前端组件**：使用 **Swiper** (`swiper@14.5.0`, MIT)、**Chart.js** (`chart.js@4.6.2`, MIT) 与 **Lucide** (`lucide@1.87.0`, ISC)，构建产物已 vendoring 于 `src/lx04_onebot/web/static/vendor/`，上游许可文件均保留在 [`third_party/`](third_party/README.md)。
- 编码与额度状态页的多页轮播与本地 JSON 驱动思路参考 [syu-lk4b/xiaoai-lx04-agent-screen](https://github.com/syu-lk4b/xiaoai-lx04-agent-screen)（MIT，基于 [cenzihao1987-svg/lx04-status-display](https://github.com/cenzihao1987-svg/lx04-status-display)），未整包引入其代码，未复制其背景视频，已剔除 Mac 专用功能。
- 设备侧唤醒/识别主路径参考并拟适配 [Goldloli/xiaoai-deepseek-lx04](https://github.com/Goldloli/xiaoai-deepseek-lx04)（Apache 2.0）；后续如收录或改编其源码，将严格保留其版权声明与 `NOTICE` 要求。
- **本项目许可证：许可待定（License TBD）**。当前阶段暂不添加仓库根目录 `LICENSE` 或 `NOTICE` 文件。
