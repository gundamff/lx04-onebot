# 目录与核心模块说明

本项目（**老爱桌面**）已拆分为三个独立仓库：
1. **音箱主体应用（本仓库 [`lx04-onebot`](https://github.com/gundamff/lx04-onebot)）**：`device/` + `src/lx04_onebot/` + `config/` + `scripts/`；以及暂存原型的 `plugins/`（含 DSH 酒馆 / Hermes 原型与历史遗留原型 `quota-status-board`，最终日常桌面与额度卡走官方 PhoneBox）。
2. **刷机与设备准备脚本（独立仓库 [`lx04-flash`](https://github.com/gundamff/lx04-flash)）**：底标 LX04 核对、备份、SP5.5 底座刷机指南、可选 WebView 升级准备、PhoneBox 配对、米家停用、APK 安装授权与 SP5.5 `logcat` 采样脚本。
3. **AstrBot 伴随插件（独立仓库 [`lx04-astrbot-plugin`](https://github.com/gundamff/lx04-astrbot-plugin)）**：4 寸音箱提示词/技能、音箱 APK `:8876` 主动播报客户端与 AstrBot 指令入口（本仓库仅留指针 [`plugins/astrbot-companion/README.md`](../plugins/astrbot-companion/README.md)）。

## 模块状态总览

| 归属 | 模块 | 目录 / 仓库 | 当前状态 | 是否需要 LX04 实机验证 |
| :--- | :--- | :--- | :--- | :--- |
| 本仓 · 主体应用 | 配置与本地持久化 | `src/lx04_onebot/config.py`, `models.py` | 已实现 + 单元测试（含 LX04 型号与原版小爱米家红线校验、无密钥 TOML 保存、基础设置字段白名单） | 否 |
| 本仓 · 主体应用 | 管道层对话编排器 | `src/lx04_onebot/pipeline.py` | 已实现（按管道/后端配置分流、就近仲裁、去重、超时、表情状态回调） | 否（PC 端已可完整联调） |
| 本仓 · 主体应用 | 设备层唤醒与 ASR 截流 | `src/lx04_onebot/wake/`, `asr/`, `scripts/device_wake_bridge.py` | Path B 官方 ASR 截流（`MICO.cap`/`MICO.speech` + `LocalAudioGate` / `AudioServiceMuteGuard`）已在 LX04 + SP5.5 实机跑通；自定义 KWS 为预留接口 | 不同固件批次仍建议先用 `probe_sp55_official_asr.py` 核对 |
| 本仓 · 主体应用 | OneBot v11 后端适配 | `src/lx04_onebot/onebot/` | 协议编解码 + 反向 WS + 正向 WS + 纯标准库 RFC 6455 WS + 本地回声 WS 服务端 + Mock + 连通测试 | 否（PC 可连本地回声或 AstrBot） |
| 本仓 · 主体应用 | 预留实时语音接口 | `src/lx04_onebot/realtime/` | 未来规划：中立抽象接口 + PC `local_loopback` 调试桩；云厂商实流仍为诚实 stub；不走 OneBot | 云实流与音箱麦/喇叭交接属于后续规划 |
| 本仓 · 主体应用 | TTS 播报与频谱 | `src/lx04_onebot/tts/` | MiMo TTS (`mimo-v2.5-tts`) / 系统离线 TTS（Windows SAPI / macOS `say` / Linux `espeak-ng`）/ 可选 `edge-tts` / WAV 兜底 + 5 段真实 PCM WAV 频谱提取 | 已随 Path B 跑通设备侧 `STREAM_ALARM` 播报 |
| 本仓 · 主体应用 | PhoneBox 公开 API 客户端 | `src/lx04_onebot/phonebox/`, `scripts/phonebox_sync.py` | 仅调用官方 PhoneBox 公开 HTTP API（`/api/settings`、`/api/goto`、`/api/push`）生成并同步 `custom-html-only` 表情球页 `laoai-orb`（不反编译/不 fork/不 vendor） | 已在 LX04 + SP5.5 + PhoneBox 联调 |
| 本仓 · 主体应用 | 宿主机 Web 与管理配置 | `src/lx04_onebot/web/` | 默认端口 `:8875`（避开 PhoneBox `:8765`）；提供 `/phonebox/orb`、`/phonebox/settings`、`/orb`、`/settings` 与老 WebView 降级（`docs/webview-compat.md`） | 浏览器端已可测；音箱主路线走 PhoneBox 页面 |
| 本仓 · 主体应用 | 音箱端后台服务与过渡壳 | `device/android-webview-kiosk/` | 主包 `io.github.gundamff.lx04onebot`（后台 `STREAM_ALARM` 播报、`LocalAudioGate`、`:8876` 主动播报 HTTP API + 过渡/降级 WebView 壳）+ 独立 UID 看护 `:reopen`（不提交 APK） | 需按本机 SP5.5 实测保活与看护行为 |
| 本仓 · 主体应用 | 音箱主动播报客户端 | `src/lx04_onebot/speaker_client.py` | 纯标准库 HTTP 客户端，直连音箱 APK `:8876/v1/*` | 否（PC 端单测已覆盖） |
| 本仓 · 主体应用 | 文本口语清洗 | `src/lx04_onebot/text/markdown_plain.py` | 纯标准库 Markdown 剥离，供字幕展示与 TTS 合成前清洗 | 否 |
| 本仓 · 主体应用 | 插件加载注册器 | `src/lx04_onebot/plugins/` | 清单加载器 + `load_plugin_adapter` + `load_plugin_adapter_from_dir` + 中立接口；**不含**平台业务实现 | 否 |
| 本仓 · 主体应用 | 日常管理转发桥 | `src/lx04_onebot/bridge/` | 抽象接口契约 + 显式未实现 Stub | 待后续独立对接 |
| 本仓 · 仓内原型 | DSH 酒馆 / Hermes / 遗留看板原型 | `plugins/dsh-tavern-companion/`, `plugins/hermes-companion/`, `plugins/quota-status-board/` | PC 可测原型代码；`quota-status-board` 为历史遗留原型（非对外主推能力，最终额度展示走官方 PhoneBox）；不碰闭源 Nabu APK | 深度平台耦合待后续 |
| 独立仓库 | 刷机、备份与设备准备 | **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** | PowerShell 5.1 / POSIX 安全检查、`-DryRun`、备份、SP5.5 指南、WebView 准备、PhoneBox 配对、APK 安装与 `logcat` 采样 | 已在 LX04 + SP5.5 验证核心步骤 |
| 独立仓库 | AstrBot 伴随插件 | **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)** | 4 寸音箱提示词/技能、`:8876` 主动播报客户端、AstrBot `metadata.yaml` / `main.py` / `adapter.py` | PC 单测已过；真实 AstrBot 长期运行待持续验证 |

---

## 核心模块详解

### 1. 配置与基础设置边界（`src/lx04_onebot/config.py`）
- 校验红线：
  - `device.expected_model` 必须为 `"LX04"`，拒绝 `X08E` 等其他型号；
  - 当后端为原版小爱（`stock_xiaoai`）时，仅允许原生唤醒且 `disable_mijia_in_stock_mode` 必须为 `False`（绝不停用米家）。
- `config_to_basic_settings_dict()` 严格导出基础设置白名单，排除各平台 LLM 密钥/选模型、额度看板、智能家居与插件私有项。
- 密钥与 PIN 仅从环境变量或已被 `.gitignore` 忽略的 `config/secrets.local.json` 读取。

### 2. OneBot v11 通信（`src/lx04_onebot/onebot/`）
- [`protocol.py`](../src/lx04_onebot/onebot/protocol.py)：纯标准库编解码。
- [`stdlib_ws.py`](../src/lx04_onebot/onebot/stdlib_ws.py)：纯标准库 RFC 6455 `ws://` 客户端与服务端。
- [`reverse_ws.py`](../src/lx04_onebot/onebot/reverse_ws.py)：反向 WS 客户端（主动连 AstrBot）。
- [`forward_ws.py`](../src/lx04_onebot/onebot/forward_ws.py)：正向 WS 服务端。
- [`local_echo_server.py`](../src/lx04_onebot/onebot/local_echo_server.py)：本机真实 OneBot v11 回声 WS 服务端与闭环网关。

### 3. TTS 播报与真实频谱（`src/lx04_onebot/tts/`）
- [`mimo_tts.py`](../src/lx04_onebot/tts/mimo_tts.py)、[`system_tts.py`](../src/lx04_onebot/tts/system_tts.py)、[`wav_fallback.py`](../src/lx04_onebot/tts/wav_fallback.py)、[`factory.py`](../src/lx04_onebot/tts/factory.py)、[`local_command.py`](../src/lx04_onebot/tts/local_command.py)、[`http_tts.py`](../src/lx04_onebot/tts/http_tts.py)、[`spectrum.py`](../src/lx04_onebot/tts/spectrum.py)。

### 4. 预留实时语音接口（`src/lx04_onebot/realtime/`）
- [`base.py`](../src/lx04_onebot/realtime/base.py)：厂商中立的 `RealtimeVoiceBackend` 抽象基类；云厂商仍返回 `RealtimeVoiceBackendStub`。
- [`local_loopback.py`](../src/lx04_onebot/realtime/local_loopback.py)：PC 可测回环调试桩；**不做** LX04 麦/喇叭交接。

### 5. 宿主机 Web 与 PhoneBox 页面服务（`src/lx04_onebot/web/`）
- [`runtime.py`](../src/lx04_onebot/web/runtime.py) 与 [`server.py`](../src/lx04_onebot/web/server.py)：默认监听 `:8875`（绝不抢占 PhoneBox `:8765`），提供 `/phonebox/orb`、`/phonebox/settings`、`/orb`、`/settings`、`/api/audio/<file>` 及 `/api/audio/<file>/spectrum`。

### 6. 外部插件注册器与中立接口（`src/lx04_onebot/plugins/`）
- [`registry.py`](../src/lx04_onebot/plugins/registry.py)：扫描本仓 `plugins/*/plugin.json`，提供 `load_plugin_adapter`（仓内原型）与 `load_plugin_adapter_from_dir`（按路径加载独立外部插件仓库，例如 `../lx04-astrbot-plugin`）。
- [`base.py`](../src/lx04_onebot/plugins/base.py)：中立 `AgentPluginAdapter` 生命周期；宿主源码不混入具体平台插件实现。
