# lx04-onebot

把 **小米小爱触屏音箱 LX04** 打造成以**最佳体验**为目标的桌面 AI 语音助手：设备侧推荐底座为 **社区官改 SP5.5**，本仓库承载 **音箱主体应用**（自定义表情角色、基础配置、三种对话模式、唤醒/听写旁路与播报）、Android 薄 WebView/Kiosk 壳、统一 Web UI、额度采集器（`quota-status-board`）、Mode 3 PC 回环，以及暂留原型的 DSH 酒馆 / Hermes 适配器。

> [!WARNING]
> **当前状态：尚未在 LX04 实机上验证**
> - **电脑端已可实际跑通**：`文字 → 标准 OneBot v11（本地回声 WS / AstrBot）→ 真实 TTS 出声与落盘音频`、Mode 3 `local_loopback` 文本回环、本机额度采集器 `--collect-status`，以及浏览器里的 **统一基础设置页**、**表情角色实时预览**、**编码/额度状态看板预览**。
> - **尚未在 LX04 实机验证的部分**：社区官改 SP5.5 刷机实操、`Goldloli` logcat 旁路在 SP5.5 上的真实日志路径、板端 Kiosk APK 安装/保活/老 WebView 渲染与音频焦点、状态页在 LX04 屏幕上的实际部署效果。绝不编造“已在 LX04 实机跑通”。

---

## 1. 三仓拆分架构（职责清晰，互不混杂）

本项目已从单仓三块正式拆分为 **三个独立仓库**：

| 仓库 | 核心职责与边界 | 当前状态 |
| :--- | :--- | :--- |
| **[lx04-onebot](https://github.com/gundamff/lx04-onebot)（本仓库）** | **音箱主体应用与本地运行时**：[`device/`](device/README.md)（含 [`device/android-webview-kiosk/`](device/android-webview-kiosk/README.md) 薄 WebView 壳）+ [`src/lx04_onebot/`](src/lx04_onebot/) + [`config/`](config/)；以及 [`plugins/`](plugins/README.md) 下的 `quota-status-board` 采集器和暂留本仓的 **DSH 酒馆 / Hermes** 原型插件（后续成熟后可各自独立成仓）。<br>`src/lx04_onebot/plugins/` 仅作为插件加载注册器与抽象接口（支持按路径加载独立外部插件仓库），不含刷机脚本与平台插件本体。 | PC 端核心逻辑、OneBot、TTS、Mode 3 回环、Web 预览与额度采集已可跑；老 WebView 降级（[`docs/webview-compat.md`](docs/webview-compat.md)）与 Kiosk 工程已预备；LX04/SP5.5 实机待验证 |
| **[lx04-flash](https://github.com/gundamff/lx04-flash)** | **独立刷机、备份与安装脚本仓库**：`-DryRun` 演练、底标 `LX04` 核对、严格拒绝 `X08E` 及非 `LX04` 设备、刷前备份、社区官改 **SP5.5** 刷机指南、Kiosk APK 安装与授权、SP5.5 `logcat` 采样核对。不内置固件镜像，仅引用 `https://xiaoai.qgmzmy.me/lx04/rom`。 | 安全红线逻辑与 `-DryRun` 已单测；**尚未在 LX04 实机验证** |
| **[lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)** | **独立 AstrBot 伴随插件仓库**：AstrBot 标准插件元数据（`metadata.yaml`、`_conf_schema.json`、`main.py`）、`lx04-onebot` 兼容适配器（`plugin.json`、`adapter.py`）与无密钥示例配置。本仓库不再保留第二份 AstrBot 插件副本（指针见 [`plugins/astrbot-companion/README.md`](plugins/astrbot-companion/README.md)）。 | PC 端辅助函数与生命周期已单测；真实 AstrBot 进程加载与 LX04 实机联调待验证 |

### 目标、推荐底座与功能分工口径

- **目标**：追求**最佳体验**，而不是“尽量保留原厂系统”。
- **推荐设备底座**：**社区官改 SP5.5**（刷完多为「2.99.99 开发版」，从「英语绘本」进入完整安卓桌面）。刷 SP5.5 **不等于**安装闭源 Nabu，本项目**不反编译也不复用闭源 Nabu 签名 APK**。
- **音箱基本功能不外移**：自定义表情角色（Powered by [Aora Bot](https://github.com/sam70361/aora-bot)）、基础配置、唤醒/听写旁路和播报都属于**音箱主体应用**的核心能力；电脑浏览器打开同一套设置页与预览，是为了避免在 4 寸屏上输入长令牌以及实机联调，**绝不是**把功能从音箱上拿掉。
- **额外能力与未来桥接边界**：
  - **编码与额度看板**（OpenCode Go、Cursor、Gemini / 反重力）属于额外能力，**不放进基础配置**；由 [`plugins/quota-status-board/`](plugins/quota-status-board/README.md) 采集写入本地忽略文件 `config/status.local.json`（仓库不放任何真实 Token）。
  - **可选伴随屏**：做成我们自己的伴随屏——观感、版式、模板和交互完成度参考 [PhoneBox](https://github.com/ersinkoc/phonebox)，能力与设备适配对齐 [DroidDeck-LX04](https://github.com/EtherealX2/DroidDeck-LX04) 里对 LX04 更实用的部分；不把两个 App 缝成一个，也不整仓合并。短期刷完后两者都可作可选第三方 App 装着当参考。融合口径见 [`docs/phonebox-companion.md`](docs/phonebox-companion.md)；**尚未在 LX04 实机验证**。
  - **DSH 酒馆 / Hermes 适配器**：目前作为原型暂留于 `plugins/`，后续按需要拆分为各自独立仓库。
  - **`OneBot → 「日常管理」` 转发桥**（[`src/lx04_onebot/bridge/`](src/lx04_onebot/bridge/)）当前仅预留抽象接口与显式未实现的 Stub，**尚未打通**。

---

## 2. 三种并列对话模式（音箱主体应用基础配置内可选）

在基础设置中提供三项并列单选：

1. **模式 1 · 官方原版小爱（`stock_xiaoai`）**：不接管问答，唤醒后完全走原厂小爱。**此模式下绝不停用米家**（配置校验内建红线保护）。
2. **模式 2 · OneBot 协议后端（`onebot`）**：沿用原厂「小爱同学」唤醒与多设备就近仲裁，本机获选后接手，将原厂 ASR 识别文本通过标准 **OneBot v11**（支持正向/反向 WebSocket 及本地回声测试）发给电脑上的机器人（如 **AstrBot**，其 WebUI 常见为 `http://127.0.0.1:6185`，反向 WS 端口常见为 `6199`，地址全部通过配置项指定；配套伴随插件见 [lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)），再经可配置 TTS 播报。
   - **交互边界说明**：模式 2 是**一问一答（Turn-based）**链路，在随时半句插话/全双工抢话能力上弱于实时语音方案，换取完全开放的 OneBot 生态与透明可控的文本/TTS 链路。
3. **模式 3 · 双向实时语音 / 双向 TTS 后端（`realtime_voice`）**：类似实时全双工体验，但**不锁死 Nabu 闭源体系**；预留对接 **OpenAI Realtime**、**Gemini Live**、**豆包 Seeduplex**、**Hermes** 或兼容端点的中立接口（[`src/lx04_onebot/realtime/`](src/lx04_onebot/realtime/base.py)），并提供 PC 可测的 `local_loopback` 文字/音频回环。**此模式下对话本身不走 OneBot**。

### 基础配置范围边界

- **放进基础配置的**：对话模式三选一（含模式 3 所需的实时语音后端地址与本地密钥）、连接（电脑地址和端口、OneBot 正向/反向 WebSocket、访问令牌、机器人标识、连接状态、自动重连、测试连通）、唤醒与拾音（固定原厂「小爱同学」、获选后是否接手、聆听超时）、播报（电脑下发/本机 TTS、音色、语速、音量、是否允许插话）、表情角色与屏幕（主题/预设选择与导入、空闲/聆听/思考/说话显示、字幕开关与字号、空闲时角色/时钟/息屏、亮度与自动息屏）、维护（设备名称、设置页本地 PIN 保护、运行日志、应用版本、恢复默认）。
- **明确不放进基础配置的**：各平台 LLM API 密钥与选模型（模式 3 实时语音自身后端地址和密钥除外）、额度看板、智能家居，以及某个插件自己的选项。
- **密钥安全**：所有访问令牌、API 密钥、PIN 码仅存环境变量或已被 `.gitignore` 忽略的 `config/secrets.local.json`，**绝不写入示例配置或提交到仓库**。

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

启动统一本地 Web 服务（默认 `http://127.0.0.1:8765`；供局域网音箱 Kiosk 访问时可传 `--host 0.0.0.0`）：

```powershell
$env:PYTHONPATH = "src"
python -m lx04_onebot --serve
```

在浏览器中打开：

- **表情角色（Powered by Aora Bot）& 实时文字对话联调**：`http://127.0.0.1:8765/orb`
  - 已接入 MIT 主线 [sam70361/aora-bot](https://github.com/sam70361/aora-bot)（`@aora-bot/element@0.3.0`）`<aora-bot>` Web Component，映射空闲 `idle` / 聆听 `listening` / 思考 `thinking` / 说话 `dictating`；在老 WebView 上自动走 CSS 表情球降级（[`docs/webview-compat.md`](docs/webview-compat.md)）。
  - 右上角支持 **「4 寸屏预览 (800×480)」**。
- **统一基础设置页（音箱与浏览器同套页面）**：`http://127.0.0.1:8765/settings`
  - 保存仅写入本地忽略文件 `config/config.local.toml` 与 `config/secrets.local.json`，不污染仓库。
- **编码与额度状态看板预览（额外能力，非基础配置）**：`http://127.0.0.1:8765/status`
  - 基于 **Swiper (MIT)** + **Chart.js (MIT)** + **Lucide (ISC)**（老 WebView 下自动降级 CSS 轮播与条形图）；
  - 默认读取无密钥示例 [`config/status.sample.json`](config/status.sample.json)；运行采集器写入被忽略的 `config/status.local.json` 后自动接管展示：

```powershell
$env:PYTHONPATH = "src"
# 复制 config/status.sources.example.toml -> config/status.sources.local.toml 后执行：
python -m lx04_onebot --collect-status
```

- **模式 3 PC 回环**：将对话模式设为「双向实时语音」并保持 `realtime.provider = "local_loopback"`，即可在 `/orb` 做文字 → Mode 3 → TTS 联调；云厂商实流仍为占位。

---

## 4. LX04 刷机、安装与 SP5.5 实机部署（已拆至 `lx04-flash`）

> [!CAUTION]
> **刷机、刷前备份、社区官改 SP5.5 指南、Kiosk APK 安装授权与 SP5.5 `logcat` 采样脚本已全部迁至独立仓库：[https://github.com/gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)**。
> - **绝对红线**：先在电脑跑 `-DryRun` 演练；翻看机身底标严格确认是 **`LX04`**；**严禁将 LX04 固件或脚本用于 `X08E` 或其他机型**；务必先备份再刷 **社区官改 SP5.5**；不要反编译闭源 Nabu APK；不要提前编造 SP5.5 的 Goldloli `logcat` 正则。

简明联动步骤（全部尚未在 LX04 实机验证）：

1. 前往 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** 按顺序完成 `-DryRun` → 底标确认与设备检查 → 备份 → 刷入社区官改 SP5.5。
2. 在本仓库 [`device/android-webview-kiosk/`](device/android-webview-kiosk/README.md) 使用本机 Android SDK 同时构建薄 Kiosk 主壳与跨 UID 看护 Debug APK（`:app:assembleDebug` + `:reopen:assembleDebug`），或从 [GitHub Actions](https://github.com/gundamff/lx04-onebot/actions/workflows/build-kiosk-apk.yml) 下载 `app-debug` 与 `reopen-debug` 两个调试 APK（仓库不提交 `*.apk` 与 `gradle-wrapper.jar`）。
3. 使用 `lx04-flash` 的 `scripts/04-install-app-and-grant.ps1` 安装主壳 APK（图标名 **老爱桌面**）并授予权限，再一并安装 `reopen-debug.apk`（独立包 `io.github.gundamff.lx04onebot.reopen`，图标名 **老爱桌面·看护**，用于在切回 MicoLauncher 或主包被强停时保留返回悬浮入口并尝试跨 UID 拉起；若两包均被强停则需手动重进）。随后在音箱端打开 **老爱桌面**，在设置页或长按左下角将电脑服务地址指向电脑局域网 IP（如 `http://<电脑局域网IP>:8765/orb`，并在 `/orb` / `/settings` / `/status` 间切换；入口说明见 [`device/android-webview-kiosk/MICOLAUNCHER-ENTRY.md`](device/android-webview-kiosk/MICOLAUNCHER-ENTRY.md)）。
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
│   ├── wake/ / asr/                     # 唤醒/ASR 接口与未验证 Goldloli logcat 占位解析器
│   ├── onebot/                          # OneBot v11 编解码 + 正/反向 WS + 纯标准库 WS + 本地回声
│   ├── realtime/                        # 模式 3 双向实时语音中立接口 + PC local_loopback
│   ├── tts/                             # 真实 TTS（Windows SAPI/macOS/Linux/edge-tts/WAV 兜底）
│   ├── plugins/                         # 宿主插件加载注册器（支持仓内与外部独立仓库路径加载）
│   ├── bridge/                          # OneBot -> 日常管理转发桥接口契约与 Stub
│   └── web/                             # 统一 Web 服务（/orb + /settings + /status + 老 WebView 降级）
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
