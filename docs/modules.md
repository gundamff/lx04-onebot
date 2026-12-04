# 目录与核心模块说明

本项目已拆分为三个独立仓库：
1. **音箱主体应用（本仓库 [`lx04-onebot`](https://github.com/gundamff/lx04-onebot)）**：`device/` + `src/lx04_onebot/` + `config/` + `plugins/quota-status-board/`（以及暂留本仓的 DSH 酒馆 / Hermes 原型插件，后续可各自独立成仓）。
2. **刷机与安装脚本（独立仓库 [`lx04-flash`](https://github.com/gundamff/lx04-flash)）**：底标 LX04 核对、备份、SP5.5 底座刷机指南、Kiosk APK 安装授权与 SP5.5 `logcat` 采样脚本。
3. **AstrBot 伴随插件（独立仓库 [`lx04-astrbot-plugin`](https://github.com/gundamff/lx04-astrbot-plugin)）**：AstrBot 标准插件元数据、指令入口与 `lx04-onebot` 兼容适配器（本仓库仅留指针 [`plugins/astrbot-companion/README.md`](../plugins/astrbot-companion/README.md)）。

## 模块状态总览

| 归属 | 模块 | 目录 / 仓库 | 当前状态 | 是否需要 LX04 实机验证 |
| :--- | :--- | :--- | :--- | :--- |
| 本仓 · 主体应用 | 配置与本地持久化 | `src/lx04_onebot/config.py`, `models.py` | 已实现 + 单元测试（含 LX04 型号与模式 1 米家红线校验、无密钥 TOML 保存、基础设置字段白名单） | 否 |
| 本仓 · 主体应用 | 对话编排器 | `src/lx04_onebot/pipeline.py` | 已实现（支持三种对话模式分流、就近仲裁、去重、超时、表情状态回调） | 否（PC 端已可完整联调） |
| 本仓 · 主体应用 | 唤醒/获选监听 | `src/lx04_onebot/wake/` | 抽象接口 + Goldloli logcat 占位解析器 | **是（Goldloli 仅测过原厂 2.42.118，SP5.5 必须实机核对）** |
| 本仓 · 主体应用 | 原厂 ASR 文本提取 | `src/lx04_onebot/asr/` | 抽象接口 + 可配置正则占位解析器 | **是（SP5.5 必须实机核对日志路径与字段）** |
| 本仓 · 主体应用 | OneBot v11 适配 | `src/lx04_onebot/onebot/` | 协议编解码 + 反向 WS + 正向 WS + 纯标准库 RFC 6455 WS + 本地回声 WS 服务端 + Mock + 连通测试 | 否（PC 可连本地回声或 AstrBot） |
| 本仓 · 主体应用 | 模式 3 实时语音接口 | `src/lx04_onebot/realtime/` | 中立抽象接口 + **PC `local_loopback`**；云厂商仍为诚实 stub；不走 OneBot | 云实流与音箱麦/喇叭交接待后续 / 实机 |
| 本仓 · 主体应用 | TTS 播报 | `src/lx04_onebot/tts/` | 自动选择引擎（Windows SAPI / macOS `say` / Linux `espeak-ng`）+ 可选 `edge-tts` + 纯标准库 WAV 兜底 + 本地命令 + HTTP + Console Stub | 电脑端已真出声/落盘；音箱端通道与音频焦点待实机测 |
| 本仓 · 主体应用 | 统一 Web 与预览 | `src/lx04_onebot/web/` | 表情角色实时预览 + 音箱/浏览器同套基础设置页 + 编码/额度状态轮播页（含 800×480 四寸屏模拟）；老 WebView 降级见 `docs/webview-compat.md`；优先读 `status.local.json` | 浏览器端已可测；降级逻辑已预备；LX04 SP5.5 实机渲染待验证 |
| 本仓 · 主体应用 | 板端 WebView 壳 | `device/android-webview-kiosk/` | 薄 Kiosk WebView，加载同一套 `/orb` `/settings` `/status`（不提交 APK） | 可构建脚手架；**未实机验证** |
| 本仓 · 主体应用 | 插件加载注册器 | `src/lx04_onebot/plugins/` | 清单加载器 + `load_plugin_adapter` + `load_plugin_adapter_from_dir` + 中立接口；**不含**平台业务实现 | 否 |
| 本仓 · 主体应用 | 日常管理转发桥 | `src/lx04_onebot/bridge/` | 抽象接口契约 + 显式未实现 Stub | 待后续独立对接「日常管理」API |
| 本仓 · 仓内插件 | 额度看板采集器 | `plugins/quota-status-board/` | PC 可运行采集器与适配器，写入 `config/status.local.json` | 电脑端可测；LX04 屏幕展示待实机 |
| 本仓 · 仓内原型 | DSH 酒馆 / Hermes 原型 | `plugins/dsh-tavern-companion/`, `plugins/hermes-companion/` | PC 可测 prototype 适配器（暂留本仓，后续可各自独立成仓；不碰 Nabu APK） | 深度平台耦合与音箱侧安装待后续 |
| 独立仓库 | 刷机、备份与安装脚本 | **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** | PowerShell 5.1 / POSIX 安全检查、`-DryRun`、备份、SP5.5 指南、Kiosk APK 安装与 `logcat` 采样 | **是（尚未实机验证）** |
| 独立仓库 | AstrBot 伴随插件 | **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)** | AstrBot `metadata.yaml` + `_conf_schema.json` + `main.py` + `adapter.py` + `plugin.json`（prototype） | PC 单测已过；真实 AstrBot 进程与 LX04 实机待验证 |

---

## 核心模块详解

### 1. 配置与基础设置边界（`src/lx04_onebot/config.py`）
- 校验红线：
  - `device.expected_model` 必须为 `"LX04"`，拒绝 `X08E` 等其他型号；
  - 当 `conversation.mode == "stock_xiaoai"` 时，`disable_mijia_in_stock_mode` 必须为 `False`（绝不停用米家）。
- `config_to_basic_settings_dict()` 严格导出基础设置白名单，排除各平台 LLM 密钥/选模型、额度看板、智能家居与插件私有项。
- 密钥与 PIN 仅从环境变量或已被 `.gitignore` 忽略的 `config/secrets.local.json` 读取。

### 2. OneBot v11 通信（`src/lx04_onebot/onebot/`）
- [`protocol.py`](../src/lx04_onebot/onebot/protocol.py)：纯标准库编解码。
- [`stdlib_ws.py`](../src/lx04_onebot/onebot/stdlib_ws.py)：纯标准库 RFC 6455 `ws://` 客户端与服务端。
- [`reverse_ws.py`](../src/lx04_onebot/onebot/reverse_ws.py)：反向 WS 客户端（主动连 AstrBot）。
- [`forward_ws.py`](../src/lx04_onebot/onebot/forward_ws.py)：正向 WS 服务端。
- [`local_echo_server.py`](../src/lx04_onebot/onebot/local_echo_server.py)：本机真实 OneBot v11 回声 WS 服务端与闭环网关。

### 3. 真实 TTS 播报（`src/lx04_onebot/tts/`）
- [`system_tts.py`](../src/lx04_onebot/tts/system_tts.py)、[`wav_fallback.py`](../src/lx04_onebot/tts/wav_fallback.py)、[`factory.py`](../src/lx04_onebot/tts/factory.py)、[`local_command.py`](../src/lx04_onebot/tts/local_command.py)、[`http_tts.py`](../src/lx04_onebot/tts/http_tts.py)、[`console_stub.py`](../src/lx04_onebot/tts/console_stub.py)。

### 4. 模式 3 双向实时语音接口（`src/lx04_onebot/realtime/`）
- [`base.py`](../src/lx04_onebot/realtime/base.py)：厂商中立的 `RealtimeVoiceBackend` 抽象基类；云厂商仍返回 `RealtimeVoiceBackendStub`。
- [`local_loopback.py`](../src/lx04_onebot/realtime/local_loopback.py)：PC 可测回环后端（文字 `submit_text_turn` + 音频帧确认）；**不做** LX04 麦/喇叭交接。

### 5. 统一 Web 与预览服务（`src/lx04_onebot/web/`）
- [`runtime.py`](../src/lx04_onebot/web/runtime.py) 与 [`server.py`](../src/lx04_onebot/web/server.py)：提供 `/orb`（Powered by Aora Bot）、`/settings`、`/status`（优先 `config/status.local.json`）及 `/api/audio/<file>`。
- 额度采集：CLI `python -m lx04_onebot --collect-status`（实现位于 [`plugins/quota-status-board/`](../plugins/quota-status-board/)）。

### 6. 外部插件注册器与中立接口（`src/lx04_onebot/plugins/`）
- [`registry.py`](../src/lx04_onebot/plugins/registry.py)：扫描本仓 `plugins/*/plugin.json`，提供 `load_plugin_adapter`（仓内插件）与 `load_plugin_adapter_from_dir`（按路径加载独立仓库，例如 `../lx04-astrbot-plugin`）。
- [`base.py`](../src/lx04_onebot/plugins/base.py)：中立 `AgentPluginAdapter` 生命周期；宿主源码不混入具体平台插件实现。
