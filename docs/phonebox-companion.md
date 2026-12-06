# 官方 PhoneBox 集成与伴随屏说明（老爱桌面）

> **当前定位与边界**：
> - 产品名 **「老爱桌面」**；默认待机桌面 = **官方 PhoneBox**（[`ersinkoc/phonebox`](https://github.com/ersinkoc/phonebox)，常见包名 `net.oxog.phonebox.deskpanel`）；**语音唤醒 = 切入 PhoneBox 的 `custom-html-only` 表情球页（`laoai-orb`）**（Kiosk 覆盖层 Activity 仅保留作过渡/降级兜底）。
> - **配置方式**：音箱 4 寸屏不承担正式配置录入；配置统一在电脑端 `http://127.0.0.1:8875/phonebox/settings`（配合 PhoneBox 电脑管理页 `http://127.0.0.1:8765/settings`）完成，通过两个正交下拉选择 **对话管道/后端** × **唤醒来源**（当前已交付组合为 **原生唤醒 + 轮次对话**）。
> - **端口分工**：宿主机服务默认 **`http://<宿主机局域网IP>:8875`**，音箱 APK 主动播报服务默认 **`:8876`**；**绝不抢占 PhoneBox 默认端口 `:8765`**。
> - **集成方式**：**不反编译、不 fork、不 vendor PhoneBox APK 或源码**；仅调用其公开 HTTP API（`GET/PUT /api/settings`、`POST /api/goto/<page>`、`POST /api/push/<key>`）。最终日常卡片与额度展示归口官方 PhoneBox。
> - **职责边界**：唤醒截流（Path B）、设备侧静音门控、TTS 播报与后台保活仍由本仓库服务/桥接完成，不塞进 Custom HTML 沙盒。
> - **系统红线**：保持 `MicoLauncher` 为系统 HOME、不装闭源 Nabu、不把伴随屏能力硬塞进基础终端。详见 [`architecture.md`](architecture.md)、[`roadmap.md`](roadmap.md)、[`path-b-known-issues.md`](path-b-known-issues.md)。

社区开源的 [PhoneBox](https://github.com/ersinkoc/phonebox)（MIT）与 [DroidDeck-LX04](https://github.com/EtherealX2/DroidDeck-LX04)（MIT）各有侧重：前者桌面版式、卡片生态和配置完成度更高，后者在 LX04 伴随能力与插件化思路上具参考价值。本项目的原则是**保持各自独立，不将两者缝合成单体 App，也不整仓合并任何一方源码**。

---

## 1. 表情球页面化与电脑端管理配置

1. **PhoneBox 表情球页面（`GET /phonebox/orb` 与 `custom-html-only` 片段，宿主机 `:8875`）**：
   - 位于 `src/lx04_onebot/web/static/phonebox-orb.html` 与 `src/lx04_onebot/phonebox/client.py`：专为 4 寸横屏圆角屏幕设计，保持黑白表情球为视觉主体、底部紧凑字幕坞自动滚动并剥离 Markdown、真实 5 段 PCM WAV 音频频谱（`/api/audio/<name>/spectrum`，静音严格归零），以及播报结束自动回 PhoneBox 待机主页。**页面零配置表单**。
2. **PhoneBox 电脑管理配置页（`GET /phonebox/settings`）**：
   - `src/lx04_onebot/web/static/phonebox-settings.html`：提供两个正交下拉（对话管道/后端 × 唤醒来源，带矩阵护栏禁止 `stock_xiaoai + custom_kws`）、端口冲突检测（`:8875` 避开 PhoneBox `:8765`）、一键 `PUT /api/settings` 同步 `laoai-orb` 页面（推荐 `--custom-html-only`）、切页测试按钮与官方格式 JSON 导出（`{"phonebox":"pages","version":1,"pages":[...]}`）。
   - 音箱 4 寸屏访问 `/settings?device=1` 时自动锁定为只读提示，引导在电脑端完成配置。
3. **官方公开 HTTP API 客户端与同步 CLI（`src/lx04_onebot/phonebox/client.py`、`scripts/phonebox_sync.py`）**：
   - 仅调用 PhoneBox 公开端点：`GET/PUT /api/settings`、`POST /api/goto/<page>?countdown=0`、`POST /api/push/<key>`。
   - 命令行快速同步示例（在与音箱和 PhoneBox Agent 同局域网的宿主机执行）：
     ```powershell
     python scripts/phonebox_sync.py --phonebox-url http://127.0.0.1:8765 --lx04-url http://<宿主机局域网IP>:8875 --install --custom-html-only --goto laoai-orb
     ```
4. **唤醒切页 + 后台服务播报 + 播完回主页（`scripts/device_wake_bridge.py` + `KioskKeepAliveService`）**：
   - `device_wake_bridge.py` 支持 `--ui-mode`（`auto` / `phonebox_page` / `kiosk_activity`，默认 `auto` 优先走 PhoneBox 页面）。
   - 唤醒获选（`ARB_WON`）时切至 `laoai-orb` 页；收到回复后由音箱后台 `KioskKeepAliveService` 通过 `STREAM_ALARM` 播报 TTS（无需长期用覆盖层 Activity 盖住 PhoneBox）；播完上报 `/api/orb/tts-done` 并切回 PhoneBox 待机主页（配合页面 `idleSec` 双保险）。
5. **过渡 / 降级路径**：
   - 音箱壳内 `MainActivity` WebView 覆盖层仅作为过渡兼容路径（`--ui-mode kiosk_activity`、未装 PhoneBox、或老 WebView 未升级时降级使用）。

---

## 2. 设备准备与配对要点（三层分工）

### 2.1 设备底座共用（见 `lx04-flash`）
- 先按 [lx04-flash](https://github.com/gundamff/lx04-flash) 核对机身底标 **`LX04`**（绝不刷 `X08E`）、做好备份并刷入社区官改 **SP5.5**。
- **System WebView**：PhoneBox 面板要求 **Chromium 83+**（完整缩放建议 **105+**）。刷完先探测版本；若仍为旧版 Chromium（如 `61.x`），可参考 `lx04-flash` 的 `06-webview-upgrade-prep` 备份后升级（已在 LX04 + SP5.5 上验证可达 `138.x`）。不把 WebView 升级写进 App，也不提交任何 APK。

### 2.2 应用并存
- **默认待机**：官方 PhoneBox 卡片桌面（含日常与最终额度卡）。
- **语音唤醒**：切至 PhoneBox 内的 `laoai-orb` 页面。
- **常见包名**：用户态安装后常见为 `net.oxog.phonebox.deskpanel`（部分构建为 `com.ersinkoc.phonebox`），均可在配置中调整。
- 保持原厂 HOME 为 `com.xiaomi.micolauncher/.Launcher`，不装 Nabu。

### 2.3 官方配对与端口错开
- **优先官方 USB 配对**；如无摄像头扫码受阻，可用 `lx04-flash` 的 `scripts/07-phonebox-pair-hint.ps1` 通过 ADB 打开 `phonebox://pair?...` deep link 并在音箱 4 寸屏确认校验码（见 [ersinkoc/phonebox#175](https://github.com/ersinkoc/phonebox/issues/175)）。
- 宿主机同时运行 PhoneBox Agent（`:8765`）与 `lx04-onebot`（`:8875`）时，端口天然错开；音箱 APK 主动播报服务独立监听 `:8876`。

---

## 3. 明确不做的事

- 不反编译、不 fork、不 vendor PhoneBox APK 或源码；不与 DroidDeck-LX04 缝合成单体 App
- 不抢占 PhoneBox 默认端口 `:8765`
- 不在音箱 4 寸屏上做正式配置录入
- 不把截流 / 静音门控 / TTS 逻辑塞进 Custom HTML 沙盒
- 不安装也不反编译闭源 Nabu，不修改系统 HOME，不把 LX04 固件用于 `X08E`

---

## 参考链接

- PhoneBox 仓库：<https://github.com/ersinkoc/phonebox>
- PhoneBox 官方 SETUP：<https://github.com/ersinkoc/phonebox/blob/main/docs/SETUP.md>
- 无摄像头配对讨论：<https://github.com/ersinkoc/phonebox/issues/175>
- DroidDeck-LX04 仓库：<https://github.com/EtherealX2/DroidDeck-LX04>
- 刷机与设备准备仓库：[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)
- 老 WebView 降级说明：[webview-compat.md](webview-compat.md)
- Path B 已知问题与进展：[path-b-known-issues.md](path-b-known-issues.md)
