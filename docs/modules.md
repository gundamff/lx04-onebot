# 目录与核心模块说明

本仓库按职责明确分为 **三大顶层组成**：
1. **音箱主体应用**（`device/` + `src/lx04_onebot/` + `config/`）：表情球、基础配置、三种对话模式、唤醒旁路与播报；其中 `src/lx04_onebot/` 纯 Python 3.11+ 标准库即可直接运行核心管道、OneBot 协议、真实 TTS 与统一 Web 预览服务，作为主体应用核心参考及今晚电脑端开发/试跑入口。
2. **刷机与安装脚本**（独立顶层 [`flash/`](../flash/README.md)）：底标 LX04 核对、备份、SP5.5 底座说明、主体应用安装授权与 SP5.5 logcat 采样脚本（不混入 `src/lx04_onebot/` 与 `device/`）。
3. **各 Agent 适配插件**（独立顶层 [`plugins/`](../plugins/README.md)）：AstrBot、DSH 酒馆、Hermes、额度看板等插件目录与 **PC prototype 适配器**。

## 模块状态总览

| 归属组成 | 模块 | 目录 / 文件 | 当前状态 | 是否需要 LX04 实机验证 |
| :--- | :--- | :--- | :--- | :--- |
| ① 音箱主体应用 | 配置与本地持久化 | `src/lx04_onebot/config.py`, `models.py` | 已实现 + 单元测试（含 LX04 型号与模式 1 米家红线校验、无密钥 TOML 保存、基础设置字段白名单） | 否 |
| ① 音箱主体应用 | 对话编排器 | `src/lx04_onebot/pipeline.py` | 已实现（支持三种对话模式分流、就近仲裁、去重、超时、表情球状态回调） | 否（PC 端已可完整联调） |
| ① 音箱主体应用 | 唤醒/获选监听 | `src/lx04_onebot/wake/` | 抽象接口 + Goldloli logcat 占位解析器 | **是（Goldloli 仅测过原厂 2.42.118，SP5.5 必须实机核对）** |
| ① 音箱主体应用 | 原厂 ASR 文本提取 | `src/lx04_onebot/asr/` | 抽象接口 + 可配置正则占位解析器 | **是（SP5.5 必须实机核对日志路径与字段）** |
| ① 音箱主体应用 | OneBot v11 适配 | `src/lx04_onebot/onebot/` | 协议编解码 + 反向 WS + 正向 WS + 纯标准库 RFC 6455 WS + 本地回声 WS 服务端 + Mock + 连通测试 | 否（今晚 PC 可连本地回声或 X1 AstrBot） |
| ① 音箱主体应用 | 模式 3 实时语音接口 | `src/lx04_onebot/realtime/` | 中立抽象接口 + **PC `local_loopback`**；云厂商（OpenAI Realtime / Gemini Live / 豆包 Seeduplex / Hermes）仍为诚实 stub；不走 OneBot | 云实流与音箱麦/喇叭交接待后续 / 实机 |
| ① 音箱主体应用 | TTS 播报 | `src/lx04_onebot/tts/` | 自动选择引擎（Windows SAPI 离线中文 / macOS `say` / Linux `espeak-ng`）+ 可选 `edge-tts` + 纯标准库 WAV 落盘兜底 + 本地命令 + HTTP + Console Stub | 电脑端已真出声/落盘；音箱端通道与音频焦点待实机测 |
| ① 音箱主体应用 | 统一 Web 与预览 | `src/lx04_onebot/web/` | 表情球实时预览 + 音箱/浏览器同套基础设置页 + 编码/额度状态轮播页（含 800×480 四寸屏模拟）；老 WebView 降级见 `docs/webview-compat.md`；优先读 `status.local.json` | 浏览器端已可测；降级逻辑已预备；LX04 SP5.5 实机渲染待验证 |
| ① 音箱主体应用 | 板端 WebView 壳 | `device/android-webview-kiosk/` | 薄 Kiosk WebView，加载同一套 `/orb` `/settings` `/status` | 可构建脚手架；**未实机验证** |
| ① 音箱主体应用 | 外部插件加载注册器 | `src/lx04_onebot/plugins/` | 清单加载器 + `load_plugin_adapter` + 中立接口；**不含**平台业务实现 | 否 |
| ① 音箱主体应用 | 日常管理转发桥 | `src/lx04_onebot/bridge/` | 抽象接口契约 + 显式未实现 Stub | 待后续独立对接「日常管理」API |
| ① 音箱主体应用 | 音箱板端主体落位 | `device/README.md` | 板端主体应用架构与 Goldloli 适配边界文档（刷机脚本已外迁至 `flash/`） | **是（实机后落地板端组件）** |
| ② 刷机与安装脚本 | 设备体检/备份/SP5.5/安装授权 | `flash/` | PowerShell 5.1 安全检查与脚本骨架 + SP5.5 核对说明 + Bash 伴随脚本（拒绝 X08E / 非 LX04，不内置 ROM） | **是（尚未实机验证，2026-12-04 到手后测）** |
| ③ 各 Agent 适配插件 | 平台插件目录与清单 | `plugins/` | Schema + AstrBot / DSH 酒馆 / Hermes / quota-status-board 的 **PC prototype 适配器**（可选装音箱或电脑） | 深度平台耦合与音箱侧安装待后续；**不需 LX04 即可测 lifecycle** |

---

## 核心模块详解

### 1. 配置与基础设置边界（`src/lx04_onebot/config.py`）
- 校验红线：
  - `device.expected_model` 必须为 `"LX04"`，拒绝 `X08E` 等其他型号；
  - 当 `conversation.mode == "stock_xiaoai"` 时，`disable_mijia_in_stock_mode` 必须为 `False`（绝不停用米家）。
- `config_to_basic_settings_dict()` 严格导出基础设置白名单（对话模式 + 模式 3 后端地址/密钥状态、OneBot 连接、唤醒与拾音、播报、表情球与屏幕、维护），排除各平台 LLM 密钥/选模型、额度看板、智能家居与插件私有项。
- 密钥与 PIN 仅从环境变量或已被 `.gitignore` 忽略的 `config/secrets.local.json` 读取。

### 2. OneBot v11 通信（`src/lx04_onebot/onebot/`）
- [`protocol.py`](../src/lx04_onebot/onebot/protocol.py)：纯标准库编解码（握手头、`lifecycle.connect`、`heartbeat`、`message` 事件、`send_private_msg`/`send_group_msg`/`send_msg` 解析与 CQ 码清理）。
- [`stdlib_ws.py`](../src/lx04_onebot/onebot/stdlib_ws.py)：纯标准库 RFC 6455 `ws://` 客户端与服务端，零外部依赖即可跑真实 WebSocket 帧。
- [`reverse_ws.py`](../src/lx04_onebot/onebot/reverse_ws.py)：反向 WS 客户端（主动连 AstrBot），已装 `websockets` 时优先使用它，未安装时 `ws://` 自动降级到纯标准库客户端。
- [`forward_ws.py`](../src/lx04_onebot/onebot/forward_ws.py)：正向 WS 服务端，支持令牌校验并等待外部机器人框架连入。
- [`local_echo_server.py`](../src/lx04_onebot/onebot/local_echo_server.py)：本机真实 OneBot v11 回声 WS 服务端与闭环网关，免 AstrBot 也能验证完整协议往返。

### 3. 真实 TTS 播报（`src/lx04_onebot/tts/`）
- [`system_tts.py`](../src/lx04_onebot/tts/system_tts.py)：Windows SAPI（离线中文 `Microsoft Huihui Desktop` 等）、macOS `say`、Linux `espeak-ng`/`espeak`，均生成真实 `.wav` 到 `audio_cache/` 并支持扬声器出声与 `stop()` 打断。
- [`wav_fallback.py`](../src/lx04_onebot/tts/wav_fallback.py)：纯标准库 WAV 音频生成器，确保在无语音引擎环境下也至少写出可播放的 `.wav` 文件到磁盘。
- [`factory.py`](../src/lx04_onebot/tts/factory.py)：`AutoTTSProvider`（系统语音 → 可选 `edge-tts` → 磁盘 WAV 兜底）与 `EdgeTTSProvider`（可选 `pip install edge-tts`）。
- 保留 [`local_command.py`](../src/lx04_onebot/tts/local_command.py)（接 Piper / Sherpa-ONNX）、[`http_tts.py`](../src/lx04_onebot/tts/http_tts.py) 与单测用的 [`console_stub.py`](../src/lx04_onebot/tts/console_stub.py)。

### 4. 模式 3 双向实时语音接口（`src/lx04_onebot/realtime/`）
- [`base.py`](../src/lx04_onebot/realtime/base.py)：定义厂商中立的 `RealtimeVoiceBackend` 抽象基类（`open_session`、`send_audio`、`interrupt`、`receive_events`、`close_session`），覆盖 OpenAI Realtime、Gemini Live、豆包 Seeduplex、Hermes、`local_loopback` 与自定义端点；云厂商仍返回 `RealtimeVoiceBackendStub`。
- [`local_loopback.py`](../src/lx04_onebot/realtime/local_loopback.py)：PC 可测回环后端（文字 `submit_text_turn` + 音频帧确认）；**不做** LX04 麦/喇叭交接。

### 5. 统一 Web 与预览服务（`src/lx04_onebot/web/`）
- [`runtime.py`](../src/lx04_onebot/web/runtime.py) 与 [`server.py`](../src/lx04_onebot/web/server.py)：纯标准库 `ThreadingHTTPServer`，支持安全的静态资源及 `static/vendor/` 目录直出，提供 `/orb`（接入 MIT 主线 `@aora-bot/element` `<aora-bot>` 角色引擎与实时对话）、`/settings`（音箱与电脑同套基础设置页，支持 Aora 角色/画风/变体/配色/脸型配置与 `.json` 预设导入、连通测试与 TTS 试听）、`/status`（额外能力：基于 Swiper + Chart.js + Lucide 的编码与额度轮播看板；优先 `config/status.local.json`）以及 `/api/audio/<file>` 音频直出。
- 额度采集：CLI `python3 -m lx04_onebot --collect-status`（实现位于 [`plugins/quota-status-board/`](../plugins/quota-status-board/)）。

### 6. 外部插件注册器与中立接口（`src/lx04_onebot/plugins/`）
- [`registry.py`](../src/lx04_onebot/plugins/registry.py)：扫描顶层 `plugins/*/plugin.json`，解析 `supported_targets`，并以 importlib 加载 `entrypoint`（`adapter.py:ClassName`）。
- [`base.py`](../src/lx04_onebot/plugins/base.py)：中立 `AgentPluginAdapter` 生命周期；具体平台插件本体必须留在顶层 [`plugins/`](../plugins/README.md)。
