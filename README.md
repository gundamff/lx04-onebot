# lx04-onebot（老爱桌面）

**老爱桌面** —— 把 **小米小爱触屏音箱 LX04** 打造成以**最佳体验**为目标的桌面 AI 语音助手。设备底座采用通过 [`lx04-flash`](https://github.com/gundamff/lx04-flash) 刷入的 **社区官改 SP5.5**；日常待机桌面由官方 **PhoneBox**（[`ersinkoc/phonebox`](https://github.com/ersinkoc/phonebox)，常见包名 `net.oxog.phonebox.deskpanel`）承载，语音唤醒后切入 `custom-html-only` 表情球页（`laoai-orb`）；本仓库承载宿主机核心运行时、OneBot v11 通道、TTS 合成与音箱端后台播报/过渡 Kiosk 壳。

> **设计态度：** 不写死单一后端，也不重复造轮子；优先用开放协议和可组合的分层把体验做好。

## 演示

[演示视频：改造小爱对接后端任意 agent 初步走通](https://www.bilibili.com/video/BV1aYCgzkErg/)（2026-12-06）

<p align="center">
  <img src="docs/images/lx04-standby.jpg" width="48%" alt="LX04 上的 PhoneBox 待机桌面" />
  <img src="docs/images/lx04-orb-thinking.jpg" width="48%" alt="表情球页：思考中" />
</p>
<p align="center">
  <img src="docs/images/lx04-orb-tts.jpg" width="48%" alt="表情球页：正在合成语音" />
  <img src="docs/images/lx04-orb-speaking.jpg" width="48%" alt="表情球页：播报与字幕" />
</p>

> [!NOTE]
> **当前交付状态（如实区分已验证与后续规划）**
> - **当前已交付（已在 LX04 真机、社区官改 SP5.5 上验证）**：**原生唤醒 + 轮次对话**（Path B 官方 ASR 截流：宿主机桥接监听 `MICO.cap` / `MICO.speech` 终稿 → 标准 OneBot v11 / AstrBot → TTS 合成与音箱 `STREAM_ALARM` 播报 + PhoneBox `laoai-orb` 表情球页；配套音箱 APK `:8876` 主动播报接口）。
> - **电脑端开箱可独立试跑**：`文字 → 标准 OneBot v11（本机回声 WS / AstrBot）→ 真实 TTS`、PhoneBox 电脑管理配置页（`:8875/phonebox/settings`）、表情球预览页（`:8875/orb` 与 `:8875/phonebox/orb`）。
> - **明确为未来规划（尚未交付）**：自定义 KWS（`custom_kws`）、全双工实时语音（`realtime-adapter` 云端实流）、完整离线自建语音链路。已知待优化项（端到端延迟拆解、偶发叠音收尾等）详见 [`docs/path-b-known-issues.md`](docs/path-b-known-issues.md)。
> - **实测延迟基准**：三种音箱对话后端（AstrBot / Grok Bot 插件 / 官方 DSH headless）分阶段耗时对比见 [`docs/path-b-backend-latency-compare-20261207.md`](docs/path-b-backend-latency-compare-20261207.md)；AstrBot 同后端多模型短句对比见 [`docs/path-b-latency-model-compare-20261206.md`](docs/path-b-latency-model-compare-20261206.md)。

---

## 1. 分层架构与能力组合

本项目不以「三种产品模式」包装能力，而是按**三层解耦**组织：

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

唤醒来源与对话管道是正交组合，而非互斥的「三选一」：

| 唤醒来源 (`wake`) \ 对话管道 (`pipeline`) | 轮次对话 (`turn` / `onebot`) | 实时对话 (`realtime` / `realtime-adapter`) | 原版透传 (`stock`) |
| :--- | :---: | :---: | :---: |
| **原生唤醒 (`native_xiaoai`)** | ✅ **当前唯一已交付主路径**（Path B + OneBot + TTS / 表情球） | 🚧 未来规划（保留中立接口与 PC 回环测试桩） | ✅ 保持原厂小爱（绝不停用米家） |
| **自定义 KWS (`custom_kws`)** | 🚧 未来规划（未实现） | 🚧 未来规划（未实现） | ❌ 无意义（配置护栏自动拒绝） |

- **当前交付范围**：仅 **原生唤醒 + 轮次对话**（Path B 官方 ASR 截流 + OneBot v11 + TTS + PhoneBox 表情球）。
- **静音门控与原生能力保留**：Path B 通过 `LocalAudioGate` 与 `AudioServiceMuteGuard` 抑制原生抢答叠音，播报前自动解除静音并走 `STREAM_ALARM`，同时保持 `com.xiaomi.micolauncher` 的 `PLAY_AUDIO` 在空闲期可用，不屏蔽官方闹钟与提醒。
- **实时层预留说明**：主流实时语音（OpenAI Realtime、Gemini Live、豆包 Seeduplex 等）虽同为 WebSocket 传输但语义各异，`src/lx04_onebot/realtime/` 仅预留中立抽象接口与 PC 端 `local_loopback` 调试桩，未来接通后建议由实时模型直接通过 tool calling 调用外部 Agent/工具，而不是把 OneBot 当流式外壳。

---

## 2. 待机桌面、表情球与端口分工

- **官方 PhoneBox 为当前待机桌面**：使用官方发布的 [ersinkoc/phonebox](https://github.com/ersinkoc/phonebox)（常见包名 `net.oxog.phonebox.deskpanel`；需 LX04 升级 System WebView 至 Chromium 83+，详见 `lx04-flash`）。**绝不反编译、不 fork、不 vendor PhoneBox APK**，仅调用其公开 HTTP API（`GET/PUT /api/settings`、`POST /api/goto/<page>`、`POST /api/push/<key>`）。
- **唤醒切入可替换的 PhoneBox 页面（默认 `laoai-orb`，可选自托管 `laoai-dsh-pet`）**：默认表情球（`laoai-orb`）作为 PhoneBox 的 `custom-html-only` 页面展示状态、底部紧凑字幕与真实 5 段 PCM WAV 频谱；同时在宿主机 `:8875` 自托管精简桌宠页（`laoai-dsh-pet` / `/phonebox/dsh-pet`），直接轮询 `/api/orb` 播放本地 12 段 `.webm` 动画子集（素材源自 [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet) v0.4.0，CC BY-NC-SA 4.0），支持本地点按互动与 Q 弹缩放（v1 无拖拽），**无需运行 DSH、dsh-pet 进程或 `:3080` 反代**。唤醒目标通过 `phonebox.orb_page_id` / `LX04_PHONEBOX_ORB_PAGE` 切换，详见 [`docs/phonebox-companion.md`](docs/phonebox-companion.md)。
- **Kiosk 壳定位**：[`device/android-webview-kiosk/`](device/android-webview-kiosk/README.md)（包名 `io.github.gundamff.lx04onebot`）主要作为后台服务（`KioskKeepAliveService`：设备侧 `STREAM_ALARM` TTS 播报、`LocalAudioGate`、对外主动播报 HTTP API `:8876`），其内置 WebView 界面仅作**未装 PhoneBox 或老 WebView 时的过渡/降级兜底**。
- **配置在电脑端完成**：音箱 4 寸屏不承担正式配置录入，统一在电脑浏览器打开 `http://127.0.0.1:8875/phonebox/settings`（或 `/settings`）修改并写入本机忽略文件 `config/config.local.toml`。
- **端口分工（避免冲突）**：
  - `:8765`：官方 PhoneBox 电脑 Agent 保留端口（**本仓库绝不抢占 `:8765`**）；
  - `:8875`：本仓库宿主机 Web / OneBot 预览与内部协助服务默认端口；
  - `:8876`：音箱端 APK（老爱桌面）对外主动播报与拉起表情球 HTTP API 默认端口（`/v1/health`、`/v1/show-orb`、`/v1/speak`、`/v1/stop`）。
- **系统边界**：**保持原厂 `MicoLauncher` 作为系统 HOME**、**不把伴随屏能力硬塞进基础终端**。

---

## 3. 三仓拆分与插件边界

整体项目按职责拆分为三个独立仓库：

| 仓库 | 核心职责与边界 | 地址 |
| :--- | :--- | :--- |
| **[lx04-onebot](https://github.com/gundamff/lx04-onebot)（本仓库）** | **老爱桌面** 音箱主体应用与宿主机运行时：[`device/`](device/README.md)（后台服务 + 过渡 Kiosk 壳 + `:8876` 主动播报 API）+ [`src/lx04_onebot/`](src/lx04_onebot/)（OneBot v11、TTS、PhoneBox 公开 API 同步、Web 预览与配置）+ [`config/`](config/)。`src/lx04_onebot/plugins/` 仅提供插件加载注册器与抽象接口。 | [gundamff/lx04-onebot](https://github.com/gundamff/lx04-onebot) |
| **[lx04-flash](https://github.com/gundamff/lx04-flash)** | **独立刷机、备份与设备准备仓库**：`-DryRun` 演练、底标 `LX04` 核对、刷前备份、社区官改 **SP5.5** 刷机指南、可选 WebView 升级准备、PhoneBox 配对指引、米家用户态停用、APK 安装授权与 `logcat` 采样脚本。 | [gundamff/lx04-flash](https://github.com/gundamff/lx04-flash) |
| **[lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)** | **独立 AstrBot 伴随插件仓库**：4 寸音箱专用系统提示词/技能、直连音箱 APK `:8876` 的主动播报客户端与指令入口（本仓库仅留指针 [`plugins/astrbot-companion/README.md`](plugins/astrbot-companion/README.md)）。 | [gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin) |

> **仓内遗留原型说明**：[`plugins/`](plugins/README.md) 下暂存 `dsh-tavern-companion`、`hermes-companion` 与早期遗留原型 `quota-status-board`。**日常桌面与最终额度展示统一走官方 PhoneBox**，`quota-status-board` 仅为历史遗留原型代码，不作为本仓库对外主推能力；配套的 `/status` 页亦仅作降级预览，不进入基础配置。

---

## 4. 快速开始

### 4.1 电脑端安装与试跑（无需硬件）

仅需 **Python 3.11+**，纯标准库起步即可运行测试、OneBot v11 本地回声联调、TTS 播报与 Web 预览：

```powershell
# Windows PowerShell
$env:PYTHONPATH = "src"

# 1. 运行自动化测试
python -m pytest

# 2. 校验无密钥示例配置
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

#### TTS 引擎与 MiMo TTS

- 默认 `tts.provider = "auto"`：读取到 `MIMO_API_KEY` / `LX04_MIMO_API_KEY`（或本机忽略文件 `config/secrets.local.json`）时优先使用 Xiaomi MiMo `mimo-v2.5-tts`（默认中文女声 `茉莉`，可在 `[tts] mimo_voice` 配置；官方标注 TTS 系列为限时免费，以小米文档为准）；否则回退至系统离线 TTS（Windows SAPI / macOS `say` / Linux `espeak-ng`）或纯标准库 `wav_fallback`。**切勿提交任何密钥。**

### 4.2 启动宿主机 Web 服务与接入 AstrBot

```powershell
$env:PYTHONPATH = "src"
python -m lx04_onebot --serve --host 0.0.0.0 --port 8875
```

浏览器打开（默认端口 **`:8875`**，避开 PhoneBox `:8765`）：

- **PhoneBox 电脑管理配置页**：`http://127.0.0.1:8875/phonebox/settings`（配置唤醒/管道组合、OneBot 连接，一键同步 `laoai-orb` 与可选 `laoai-dsh-pet` 页面，并选择唤醒目标页）
- **PhoneBox 表情球 / dsh-pet 桌宠页预览**：`http://127.0.0.1:8875/phonebox/orb` 与 `http://127.0.0.1:8875/phonebox/dsh-pet`
- **表情角色与文字对话联调页**：`http://127.0.0.1:8875/orb`（支持 4 寸屏 `800×480` 预览）
- **完整高级设置页**：`http://127.0.0.1:8875/settings`（仅写入本机忽略的 `config/config.local.toml` 与 `config/secrets.local.json`）

对接 **AstrBot**：
1. 在 AstrBot（WebUI 常见 `http://127.0.0.1:6185`）中启用 OneBot v11（`aiocqhttp`）反向 WebSocket（常见端口 `6199`）；
2. 在 `/phonebox/settings` 或 `config/config.local.toml` 将 `onebot.mode` 设为 `"reverse_ws"` 并填写 `reverse_ws_url = "ws://<宿主机IP>:6199/ws"`（Token 存环境变量 `LX04_ONEBOT_ACCESS_TOKEN` 或 `config/secrets.local.json`）；
3. 安装独立插件 **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)** 获取 4 寸音箱提示词与 `:8876` 主动播报指令。

### 4.3 在 LX04（SP5.5）真机部署 Path B 轮次对话

1. 前往 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** 完成 `-DryRun` 演练 → 核对机身底标 **`LX04`** → 刷前备份 → 刷入社区官改 **SP5.5** →（可选）升级 WebView 并配对官方 PhoneBox。
2. 在本仓库 [`device/android-webview-kiosk/`](device/android-webview-kiosk/README.md) 构建调试 APK（`:app:assembleDebug` + `:reopen:assembleDebug`）或从 [GitHub Actions](https://github.com/gundamff/lx04-onebot/actions/workflows/build-kiosk-apk.yml) 下载，再用 `lx04-flash` 的 `scripts/04-install-app-and-grant.ps1` 安装授权。
3. 在与音箱处于同一局域网的宿主机同步 PhoneBox `laoai-orb` 页面（`custom-html-only`）：
   ```powershell
   python scripts/phonebox_sync.py --phonebox-url http://127.0.0.1:8765 --lx04-url http://<宿主机局域网IP>:8875 --install --custom-html-only
   ```
4. 启用 Path B 并启动唤醒桥接（需显式指定你的设备序列号或设置 `$env:LX04_SERIAL`）：
   ```powershell
   .\scripts\mode2-path-b-enable.ps1 -Serial <device-serial>
   $env:LX04_SERIAL = "<device-serial>"
   $env:LX04_ASR_MODE = "official_intercept"
   python scripts/device_wake_bridge.py --asr-mode official_intercept
   ```
   完整原理、探测与一键回滚原版小爱步骤见 [`docs/path-b-official-asr-intercept.md`](docs/path-b-official-asr-intercept.md)。

---

## 5. 参考项目与借鉴边界（参考了什么 vs 未复制什么）

详细谱系对照见 [`docs/references.md`](docs/references.md)：

| 项目 | 协议 / 性质 | 本项目参考或使用的内容 | 明确不做 / 未复制的内容 |
| :--- | :--- | :--- | :--- |
| [ersinkoc/phonebox](https://github.com/ersinkoc/phonebox) | MIT | 作为当前待机桌面；仅通过官方公开 HTTP API 注册/切换 `laoai-orb` 页面，最终桌面与额度卡归口 PhoneBox | **不反编译、不 fork、不 vendor APK 或源码**；不抢占 `:8765` |
| [sam70361/aora-bot](https://github.com/sam70361/aora-bot) | MIT（受商标条款约束） | 接入主线 `@aora-bot/element@0.3.0` 表情引擎（保留 `third_party/aora-bot/` 许可与商标文件，标注 **Powered by Aora Bot**） | 产品命名为 **老爱桌面**，**不命名为 Aora Bot**，不用其官方 logo 作产品图标，不用旧版 `emotion-ball` 素材 |
| [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet) | 代码 MIT；默认素材 CC BY-NC-SA 4.0（大肥鱼社区二创） | 可选的自托管 PhoneBox 桌宠页（`laoai-dsh-pet`）仅收录 v0.4.0 默认角色的 12 个 `.webm` 片段子集（见 `src/lx04_onebot/web/static/dsh-pet-assets/LICENSE-ASSETS.md`），由 `:8875` 直接托管并轮询 `/api/orb` | **不复制源码、不整包 vendor 全量素材**；不运行 DSH / dsh-pet 进程；不搬运聊天/碎碎念/待办/余额/自带 TTS；v1 仅点击缩放无拖拽 |
| [Goldloli/xiaoai-deepseek-lx04](https://github.com/Goldloli/xiaoai-deepseek-lx04) | Apache 2.0 | 早期参考其「保留原厂唤醒 + 旁路截获官方 ASR + 临时静音抑制原厂抢答」思路 | **未整包复制其板端 Go/Magisk 实现**；当前为本仓库独立实现的宿主机 Path B（`MICO.cap`/`MICO.speech` + `LocalAudioGate`） |
| [syu-lk4b/xiaoai-lx04-agent-screen](https://github.com/syu-lk4b/xiaoai-lx04-agent-screen) | MIT | 早期仅参考 4 寸屏轮播与状态页交互思路 | 未整包引入代码，未复制背景视频，已剔除 Mac 专用工具 |
| [EtherealX2/DroidDeck-LX04](https://github.com/EtherealX2/DroidDeck-LX04) | MIT | 仅作 LX04 伴随能力与插件化扩展思路参考 | 不合并进主应用，不与 PhoneBox 缝合成单体 App |

---

## 6. 本仓库目录结构

```text
lx04-onebot/
├── README.md                            # 总览、三层架构、快速开始与参考边界
├── pyproject.toml                       # Python 包元信息（纯标准库起步，可选 ws/tts/dev）
├── device/                              # 音箱端说明与 Android 后台服务/过渡 Kiosk 壳（不提交 APK）
│   ├── README.md
│   └── android-webview-kiosk/
├── config/
│   ├── config.example.toml              # 无密钥基础配置模板
│   ├── status.sample.json               # 降级预览页示例数据
│   ├── status.sources.example.toml      # 遗留原型采集源示例配置
│   ├── dsh-tavern-companion.example.toml
│   ├── hermes-companion.example.toml
│   └── expression_packs/                # 表情角色预设目录
├── scripts/                             # Path B 宿主机桥接、静音守卫、PhoneBox 同步与探测脚本
├── third_party/                         # 前端 vendoring 组件的上游许可证与商标声明
├── src/lx04_onebot/                     # 主体应用核心逻辑与宿主机运行时
│   ├── config.py / models.py / pipeline.py
│   ├── wake/ / asr/                     # 唤醒/ASR 接口与 Path B 截流解析
│   ├── onebot/                          # OneBot v11 编解码 + 正/反向 WS + 纯标准库 WS + 本地回声
│   ├── realtime/                        # 预留实时对话中立接口 + PC local_loopback 调试桩
│   ├── phonebox/                        # 官方 PhoneBox 公开 HTTP API 客户端与 Custom HTML 页面构建器
│   ├── tts/                             # TTS（MiMo / 系统离线 / edge-tts / WAV 兜底）+ 5 段真实 PCM 频谱
│   ├── speaker_client.py                # 音箱 APK :8876 主动播报客户端
│   ├── text/                            # Markdown -> 音箱口语纯文本剥离
│   ├── plugins/                         # 插件加载注册器与中立抽象接口
│   ├── bridge/                          # 预留转发桥抽象接口 Stub
│   └── web/                             # 宿主机 Web 服务（:8875；/phonebox/orb + /phonebox/settings + /orb + /settings）
├── plugins/                             # 外部仓库指针与仓内原型（含遗留原型 quota-status-board，非对外主推能力）
├── docs/                                # 架构、模块、Path B 指南、已知问题、延迟对比、PhoneBox 集成与参考对照
└── tests/                               # 单元测试、端到端回归与仓边界校验
```

---

## 7. 开源致谢与许可证

- **Powered by Aora Bot**：表情角色引擎使用 [sam70361/aora-bot](https://github.com/sam70361/aora-bot) 当前 **MIT** 主线（`@aora-bot/element@0.3.0`）；上游 `LICENSE` 与 `TRADEMARKS.md` 保留在 [`third_party/aora-bot/`](third_party/aora-bot/)。
- **可选自托管桌宠素材（dsh-pet v0.4.0 子集）**：感谢 [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet)（上游代码 MIT，未复制；默认角色动画素材为大肥鱼社区二创，遵循 **CC BY-NC-SA 4.0**，非商用、公开使用与二创须署名并按相同方式共享）；本仓库仅收录 12 段精简 `.webm` 片段子集并附带 [`LICENSE-ASSETS.md`](src/lx04_onebot/web/static/dsh-pet-assets/LICENSE-ASSETS.md)。
- **前端组件**：使用 **Swiper** (`swiper@14.5.0`, MIT)、**Chart.js** (`chart.js@4.6.2`, MIT) 与 **Lucide** (`lucide@1.87.0`, ISC)，上游许可文件保留在 [`third_party/`](third_party/README.md)。
- **本项目许可证：许可待定（License TBD）**。当前阶段暂不添加仓库根目录 `LICENSE` 或 `NOTICE` 文件。
