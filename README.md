# lx04-onebot（老爱桌面）

**老爱桌面** —— 把 **小米小爱触屏音箱 LX04** 打造成以**最佳体验**为目标的桌面 AI 语音助手。

> 我个人的需求场景是这样的： 要在主力机在玩游戏，副屏在刷B站，其他机器或者后台的agent在干活的时候 我可以不中断游戏甚至不拿起手机的情况 跟agent交互 让它继续干

设备底座采用通过 [`lx04-flash`](https://github.com/gundamff/lx04-flash) 刷入的 **社区官改 SP5.5**；日常待机桌面由官方 **PhoneBox**（[`ersinkoc/phonebox`](https://github.com/ersinkoc/phonebox)）承载，语音唤醒后切入表情球（`laoai-orb`）或自托管桌宠（`laoai-dsh-pet`）；本仓库提供宿主机运行时、OneBot v11 通道、TTS 语音播报与音箱端后台服务。

> **设计态度：** 不写死单一后端，也不重复造轮子；优先用开放协议和可组合的分层把体验做好。参与开发与工程边界详见 [`CONTRIBUTING.md`](CONTRIBUTING.md)。

## 演示

[演示视频：改造小爱对接后端任意 agent 初步走通](https://www.bilibili.com/video/BV1aYCgzkErg/)

<p align="center">
  <img src="docs/images/lx04-standby.jpg" width="48%" alt="LX04 上的 PhoneBox 待机桌面" />
  <img src="docs/images/lx04-orb-thinking.jpg" width="48%" alt="表情球页：思考中" />
</p>
<p align="center">
  <img src="docs/images/lx04-orb-tts.jpg" width="48%" alt="表情球页：正在合成语音" />
  <img src="docs/images/lx04-orb-speaking.jpg" width="48%" alt="表情球页：播报与字幕" />
</p>

> [!NOTE]
> **当前能力说明**
> - **当前可用（已在 LX04 + 社区官改 SP5.5 验证）**：**原生小爱同学唤醒 + 轮次对话**（对接标准 OneBot v11 / AstrBot、TTS 合成与音箱 `STREAM_ALARM` 播报、PhoneBox 表情球 / 自托管桌宠页，以及音箱 APK `:8876` 主动播报）。
> - **电脑端开箱可试跑**：`文字 → 标准 OneBot v11（本机回声 WS / AstrBot）→ 真实 TTS`、电脑端配置向导（`:8875/phonebox/settings`）、表情球与桌宠预览（`:8875/orb`、`:8875/phonebox/orb`、`:8875/phonebox/dsh-pet`）。
> - **可选实时语音**：保留豆包 Seeduplex，也可选 [Google Live（Gemini Live）](#google-live-实时语音)。默认仍是轮次对话。
> - **后续规划**：自定义唤醒词（`custom_kws`）、完整离线自建语音链路。已知待优化项详见 [`docs/path-b-known-issues.md`](docs/path-b-known-issues.md)。
> - **实测延迟基准**：不同音箱对话后端分阶段耗时对比见 [`docs/path-b-backend-latency-compare-20261207.md`](docs/path-b-backend-latency-compare-20261207.md)；同后端多模型短句对比见 [`docs/path-b-latency-model-compare-20261206.md`](docs/path-b-latency-model-compare-20261206.md)。

---

## 1. 分层架构与能力组合

本项目按**三层解耦**组织：

```text
┌─ 设备层 ─────────────────────────────┐
│ 唤醒 / 环形缓冲录音 / 静音门控 / 播放 │  ← 公共硬件抽象与音频通道
├─ 管道层 ─────────────────────────────┤
│ 对话状态机（轮次 turn or 实时 realtime）│  ← 控制一轮对话的流转形态
├─ 后端层 ─────────────────────────────┤
│ stock / onebot / realtime-adapter    │  ← 对接原版小爱、OneBot 或实时后端
└─────────────────────────────────────┘
```

### 能力组合矩阵（`wake × pipeline`）

| 唤醒来源 (`wake`) \ 对话管道 (`pipeline`) | 轮次对话 (`turn` / `onebot`) | 实时对话 (`realtime` / `realtime-adapter`) | 原版透传 (`stock`) |
| :--- | :---: | :---: | :---: |
| **原生唤醒 (`native_xiaoai`)** | ✅ **当前推荐组合**（OneBot + TTS + 桌面表情球/桌宠） | 可选豆包、Google Live 或本机回环 | ✅ 保持原版小爱与米家 |
| **自定义 KWS (`custom_kws`)** | 🚧 即将推出 | 🚧 即将推出 | ❌ 不可混用（配置自动校验） |

- **静音门控与原生能力保留**：回答接管期间通过设备侧静音门控抑制原厂抢答叠音，播报我方回复前自动解除静音并走 `STREAM_ALARM`，空闲期不影响原厂闹钟与提醒。
- **实时语音**：`src/lx04_onebot/realtime/` 提供厂商中立接口、独立的 Google Live / 豆包适配器与本机回环调试，不把 OneBot 当流式外壳。

### Google Live 实时语音

1. 在运行 LX04 服务的主机上用同一个 Python 环境安装 `python -m pip install -e ".[ws]"`，并确认主机能访问 `generativelanguage.googleapis.com`。
2. 打开 `/phonebox/settings`，选择「实时全双工 → 实时语音服务」，服务商选「Google Live（Gemini Live）」并保存。模型留空使用 `gemini-live-1`；地址自动使用 Google Developer API 的 `BidiGenerateContent`。切回原服务商时，会恢复切换前的连接配置。
3. API Key 可在向导中保存到本机，也可在宿主服务环境设置 `LX04_GEMINI_LIVE_API_KEY` 或 `GEMINI_API_KEY`，或在 Git 忽略的 `config/secrets.local.json` 中填写 `gemini_live_api_key`。Google 不读取共享的 `LX04_REALTIME_API_KEY` 或 `realtime_api_key`；已有 Google 密钥若存在共享项中，请迁到 Google 专用项。

使用音箱时需要运行现有唤醒桥并保留 `realtime.handoff_after_xiaoai_wake = true`。麦克风和播放走主机中继：上行通常是 16 kHz PCM16，下行是 24 kHz PCM16。Google 密钥不下发音箱；Google 路径不启用豆包的设备原生直连或本地 Agent 工具。设置页的 Google 连接检查只确认本机密钥是否已配置，不会连 Google。

### 主机外网代理

在 `/phonebox/settings` 的「核对与保存」步骤找到「主机外网代理」，填写 `http://主机:端口`（HTTP 或混合端口），再点「保存本机配置」。代理与 LX04 运行在同一台电脑时，主机可填 `127.0.0.1`，端口填代理软件的实际端口。若开启了设置 PIN 保护，保存前在向导中输入 PIN。

- 实时语音代理需要 `websockets >= 15`；旧环境可运行 `python -m pip install -e ".[ws-proxy]"`。未启用代理不要求升级现有的 `.[ws]` 依赖。
- 未启用时沿用原连接方式。启用后，主机侧 Google Live、豆包、MiMo、Edge TTS 以及外网 HTTP TTS、HTTP 识别和 Jev 请求使用该代理。回环/私有 IP、单段主机名及 `.local` 等局域网地址直连；自定义内网域名可加入 LX04 主机进程的 `NO_PROXY`（适用于内置 HTTP 和实时语音客户端）。音箱、PhoneBox、本机 OneBot、设备原生豆包直连不使用此设置。
- 页面只显示是否启用。代理地址可包含用户名和密码，只保存在 Git 忽略的 `config/secrets.local.json`，不下发给音箱。已保存后，留空保留原地址；勾选「保存时清空代理」并保存即可关闭。下一次实时连接使用新设置。

---

## 2. 待机桌面、音箱形象与端口分工

- **官方 PhoneBox 作为待机桌面**：使用官方 [PhoneBox](https://github.com/ersinkoc/phonebox)（常见包名 `net.oxog.phonebox.deskpanel`；需 LX04 升级 System WebView 至 Chromium 83+，详见 `lx04-flash`）承载日常待机与卡片展示，通过其公开接口注册与切换桌面页。
- **两种可选音箱桌面形象（在向导第 5 步「音箱桌面配置」选择）**：
  - **默认表情球（`laoai-orb`）**：优先加载宿主机 `:8875` 上的 Aora Bot 角色引擎，支持自定义角色、画风、变体、配色与脸型，配合底部自动滚动字幕与真实 5 段 PCM 音频频谱；旧 WebView 环境下自动降级为内置 CSS 表情球。
  - **自托管桌宠（`laoai-dsh-pet`）**：由宿主机 `:8875` 直接托管，内置默认角色全量 `.webm`（素材源自 [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet)，CC BY-NC-SA 4.0），随待机/聆听/思考/播报切换，并支持单击/双击/无聊/主动指定片段；无需额外运行其他进程。详见 [`docs/phonebox-companion.md`](docs/phonebox-companion.md)。
- **音箱端后台服务与降级壳**：[`device/android-webview-kiosk/`](device/android-webview-kiosk/README.md)（包名 `io.github.gundamff.lx04onebot`）负责设备侧 `STREAM_ALARM` TTS 播报、静音门控与 `:8876` 主动播报接口；内置 WebView 界面仅在未装 PhoneBox 或旧 WebView 时作过渡兜底。
- **配置统一在电脑端完成**：音箱 4 寸屏不承担正式配置录入，在电脑浏览器打开 `http://127.0.0.1:8875/phonebox/settings` 按向导配置即可（配置仅保存到本机忽略文件 `config/config.local.toml`）。
- **端口分工**：
  - `:8765`：官方 PhoneBox 电脑 Agent 默认端口；
  - `:8875`：本仓库宿主机 Web 服务、配置向导与预览默认端口；
  - `:8876`：音箱端 APK 主动播报与拉起桌面页 HTTP API 默认端口。
- **保持原厂 HOME**：保留 `MicoLauncher` 作为系统桌面与底层唤醒仲裁。

---

## 3. 三仓拆分与插件边界

整体方案按职责拆分为三个独立仓库：

| 仓库 | 核心职责 | 地址 |
| :--- | :--- | :--- |
| **[lx04-onebot](https://github.com/gundamff/lx04-onebot)（本仓库）** | **老爱桌面** 音箱主体应用与宿主机运行时：[`device/`](device/README.md)（后台服务 + 过渡壳 + `:8876` 主动播报）+ [`src/lx04_onebot/`](src/lx04_onebot/)（OneBot v11、TTS、PhoneBox 页面同步、Web 预览与配置向导）+ [`config/`](config/)。 | [gundamff/lx04-onebot](https://github.com/gundamff/lx04-onebot) |
| **[lx04-flash](https://github.com/gundamff/lx04-flash)** | **独立刷机、备份与设备准备仓库**：`-DryRun` 演练、刷前备份、社区官改 **SP5.5** 刷机指南、可选 WebView 升级准备、PhoneBox 配对指引、APK 安装授权与日志采样脚本。 | [gundamff/lx04-flash](https://github.com/gundamff/lx04-flash) |
| **[lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)** | **独立 AstrBot 伴随插件仓库**：4 寸音箱专用提示词/技能、直连音箱 APK `:8876` 的主动播报客户端与指令入口（本仓库仅留指针 [`plugins/astrbot-companion/README.md`](plugins/astrbot-companion/README.md)）。 | [gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin) |

> **仓内原型说明**：[`plugins/`](plugins/README.md) 下暂存 `dsh-tavern-companion`、`hermes-companion` 与早期遗留原型 `quota-status-board`（日常桌面与额度卡片统一交由官方 PhoneBox 承载）。

---

## 4. 快速开始

### 4.1 电脑端安装与试跑（无需硬件）

仅需 **Python 3.11+**，纯标准库起步即可运行测试、OneBot v11 本地回声联调、TTS 播报与 Web 预览：

```powershell
# Windows PowerShell
$env:PYTHONPATH = "src"

# 1. 运行自动化测试
python -m pytest

# 2. 校验示例配置
python -m lx04_onebot --check-config config/config.example.toml

# 3. 命令行端到端演示（标准 OneBot v11 本地回声 WS -> TTS）
python -m lx04_onebot --demo
python -m lx04_onebot --send "你好，帮我测一下本地 OneBot 语音播报"
```

可选增强依赖（按需安装）：

```bash
pip install -e ".[ws,dev]"   # 如需 wss:// 或开发工具
pip install -e ".[tts]"      # 如需 edge-tts
```

#### TTS 语音引擎

- 默认 `tts.provider = "auto"`：本机配置了 MiMo 密钥（环境变量 `MIMO_API_KEY` / `LX04_MIMO_API_KEY` 或本机 `config/secrets.local.json`）时优先使用 Xiaomi MiMo `mimo-v2.5-tts`（默认中文女声 `茉莉`）；否则自动回退至本机系统离线语音（Windows SAPI / macOS `say` / Linux `espeak-ng`）或基础提示音。

### 4.2 启动宿主机 Web 服务与接入 AstrBot

Windows 日常启动用仓库自带脚本，克隆下来即可，不依赖本机额外目录。没有控制台窗口，也没有任何窗口 UI；通知区域有托盘图标，单击打开配置向导，右键可以打开日志、登录时启动或退出。脚本会把本仓库 `src` 放进 `PYTHONPATH`，并优先使用仓库里的 `.venv`。

```powershell
.\scripts\windows\lx04-onebot.ps1 -Action install   # 登录自启 + 开始菜单，并立即启动
.\scripts\windows\lx04-onebot.ps1 -Action start
.\scripts\windows\lx04-onebot.ps1 -Action stop
.\scripts\windows\lx04-onebot.ps1 -Action uninstall
```

`pythonw` 没有控制台时，输出写到 `%LOCALAPPDATA%\lx04-onebot\agent.log`。调试要停在控制台时：

```powershell
$env:PYTHONPATH = "src"
python -m lx04_onebot --serve --host 0.0.0.0 --port 8875 --no-tray
```

Linux 与 macOS 仍用同一条命令；`--no-tray` 在非 Windows 上会被忽略，保留或去掉都可以。

浏览器打开（默认端口 **`:8875`**）：

- **电脑端配置向导**：`http://127.0.0.1:8875/phonebox/settings`（分步配置唤醒、语音、OneBot 连接，并在第 5 步「音箱桌面配置」中选择表情球/自托管桌宠、搭配外观并一键写入音箱桌面）
- **音箱桌面页预览**：`http://127.0.0.1:8875/phonebox/orb`（表情球）与 `http://127.0.0.1:8875/phonebox/dsh-pet`（自托管桌宠）
- **角色与对话联调页**：`http://127.0.0.1:8875/orb`（支持 4 寸屏 `800×480` 预览）
- **高级设置页**：`http://127.0.0.1:8875/settings`

对接 **AstrBot**：
1. 在 AstrBot（WebUI 常见 `http://127.0.0.1:6185`）中启用 OneBot v11（`aiocqhttp`）反向 WebSocket（常见端口 `6199`）；
2. 在 `/phonebox/settings` 中将 OneBot 模式设为「反向 WebSocket」并填写 `ws://<宿主机IP>:6199/ws`（如有访问令牌，保存在本机环境变量 `LX04_ONEBOT_ACCESS_TOKEN` 或 `config/secrets.local.json`）；
3. 安装独立插件 **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)** 获取 4 寸音箱提示词与 `:8876` 主动播报指令。

### 4.3 在 LX04（SP5.5）真机部署

1. 前往 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** 完成演练、刷前备份、刷入社区官改 **SP5.5**，并按需升级 WebView、配对官方 PhoneBox。
2. 在 [`device/android-webview-kiosk/`](device/android-webview-kiosk/README.md) 构建 APK 或从 [GitHub Actions](https://github.com/gundamff/lx04-onebot/actions/workflows/build-kiosk-apk.yml) 下载，使用 `lx04-flash` 安装并授权。
3. 在电脑浏览器打开 `http://127.0.0.1:8875/phonebox/settings` 第 5 步「音箱桌面配置」写入桌面页，或通过命令行同步：
   ```powershell
   python scripts/phonebox_sync.py --phonebox-url http://127.0.0.1:8765 --lx04-url http://<宿主机局域网IP>:8875 --install --custom-html-only
   ```
4. 启用官方 ASR 截流并启动宿主机唤醒桥接（通过 `-Serial` 或环境变量 `$env:LX04_SERIAL` 指定目标 ADB 设备）：
   ```powershell
   .\scripts\mode2-path-b-enable.ps1 -Serial <adb-device-id>
   $env:LX04_SERIAL = "<adb-device-id>"
   $env:LX04_ASR_MODE = "official_intercept"
   python scripts/device_wake_bridge.py --asr-mode official_intercept
   ```
   完整原理、探测与一键回滚步骤见 [`docs/path-b-official-asr-intercept.md`](docs/path-b-official-asr-intercept.md)。

---

## 5. 参考项目与生态协同

详细谱系对照见 [`docs/references.md`](docs/references.md)，贡献者工程与合规纪律见 [`CONTRIBUTING.md`](CONTRIBUTING.md)：

| 项目 | 协议 | 使用或参考内容 |
| :--- | :--- | :--- |
| [ersinkoc/phonebox](https://github.com/ersinkoc/phonebox) | MIT | 作为日常待机桌面与卡片承载方，通过其公开接口注册与切换桌面页。 |
| [sam70361/aora-bot](https://github.com/sam70361/aora-bot) | MIT（受商标条款约束） | 表情球角色引擎（`@aora-bot/element@0.3.0`，保留 `third_party/aora-bot/` 许可与商标声明，标注 **Powered by Aora Bot**）。 |
| [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet) | 代码 MIT；默认素材 CC BY-NC-SA 4.0（大肥鱼社区二创） | 可选自托管桌宠页（`laoai-dsh-pet`）收录默认角色全量 `.webm`（catalog 钉 0.4.14；见 `src/lx04_onebot/web/static/dsh-pet-assets/LICENSE-ASSETS.md`）。 |
| [Goldloli/xiaoai-deepseek-lx04](https://github.com/Goldloli/xiaoai-deepseek-lx04) | Apache 2.0 | 早期参考其保留原厂唤醒 + 旁路读取官方 ASR + 临时静音抑制原厂抢答的思路。 |
| [syu-lk4b/xiaoai-lx04-agent-screen](https://github.com/syu-lk4b/xiaoai-lx04-agent-screen) | MIT | 早期参考 4 寸屏轮播与状态页交互思路。 |
| [EtherealX2/DroidDeck-LX04](https://github.com/EtherealX2/DroidDeck-LX04) | MIT | 参考 LX04 伴随能力与插件化扩展思路。 |

---

## 6. 本仓库目录结构

```text
lx04-onebot/
├── README.md                            # 项目介绍、架构概览与快速开始
├── CONTRIBUTING.md                      # 贡献者指南、工程边界与合规纪律
├── pyproject.toml                       # Python 包元信息（纯标准库起步，可选 ws/tts/dev）
├── device/                              # 音箱端说明与 Android 后台服务/过渡 Kiosk 壳
│   ├── README.md
│   └── android-webview-kiosk/
├── config/                              # 示例配置模板与角色预设目录（不含密钥）
├── scripts/                             # 宿主机唤醒桥接、静音守卫、PhoneBox 同步与探测脚本
├── third_party/                         # 第三方前端组件的上游许可证与商标声明
├── src/lx04_onebot/                     # 宿主机核心运行时
│   ├── config.py / models.py / pipeline.py
│   ├── wake/ / asr/                     # 唤醒/ASR 接口与官方截流解析
│   ├── onebot/                          # OneBot v11 编解码 + 正/反向 WS + 本地回声
│   ├── realtime/                        # 预留实时对话中立接口 + PC 回环调试桩
│   ├── phonebox/                        # PhoneBox 公开接口客户端与页面构建器
│   ├── tts/                             # TTS（MiMo / 系统离线 / edge-tts / 兜底）+ 5 段 PCM 频谱
│   ├── speaker_client.py                # 音箱 APK :8876 主动播报客户端
│   ├── text/                            # Markdown -> 音箱口语纯文本剥离
│   ├── plugins/                         # 插件加载注册器与中立抽象接口
│   ├── bridge/                          # 预留转发桥抽象接口 Stub
│   └── web/                             # 宿主机 Web 服务（:8875；配置向导、表情球、桌宠与预览）
├── plugins/                             # 外部仓库指针与仓内原型
├── docs/                                # 架构、模块、指南、已知问题、延迟对比与参考对照
└── tests/                               # 单元测试、端到端回归与仓边界校验
```

---

## 7. 开源致谢与许可证

- **Powered by Aora Bot**：表情角色引擎使用 [sam70361/aora-bot](https://github.com/sam70361/aora-bot) 当前 **MIT** 主线（`@aora-bot/element@0.3.0`）；上游 `LICENSE` 与 `TRADEMARKS.md` 保留在 [`third_party/aora-bot/`](third_party/aora-bot/)。
- **可选自托管桌宠素材（dsh-pet 默认角色全量 `.webm`）**：感谢 [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet)（默认角色动画素材为大肥鱼社区二创，遵循 **CC BY-NC-SA 4.0**，非商用、公开使用与二创须署名并按相同方式共享）；本仓库收录默认角色全量 `.webm` 并附带 [`LICENSE-ASSETS.md`](src/lx04_onebot/web/static/dsh-pet-assets/LICENSE-ASSETS.md) / [`TRIGGER-MATRIX.md`](src/lx04_onebot/web/static/dsh-pet-assets/TRIGGER-MATRIX.md)。
- **前端组件**：使用 **Swiper** (`swiper@14.5.0`, MIT)、**Chart.js** (`chart.js@4.6.2`, MIT) 与 **Lucide** (`lucide@1.87.0`, ISC)，上游许可文件保留在 [`third_party/`](third_party/README.md)。
- **本项目许可证：许可待定（License TBD）**。当前阶段暂不添加仓库根目录 `LICENSE` 或 `NOTICE` 文件。
