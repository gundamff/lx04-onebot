# 官方 PhoneBox 集成与伴随屏口径（老爱桌面）

> **最新口径（2026-12-05，Asia/Hong_Kong）**：
> - 产品名 **「老爱桌面」**；默认待机目标 = **官方 PhoneBox 卡片**；**语音唤醒 = 表情球（精灵球）作为 PhoneBox 的一个页面**（不再把覆盖层 Activity 盖住 PhoneBox 当长期方案）。
> - **配置**：不在音箱 4 寸屏上做配置；配置进电脑上 **PhoneBox 管理页**（常见 `http://127.0.0.1:8765/settings`）。设置项为两个下拉（维度 A 对话模式 / 维度 B 唤醒来源）。
> - **端口**：本仓预览服务现网常用 `http://192.168.31.161:8875`；**不得抢 PhoneBox 的 8765**。
> - **集成方式**：**不反编译、不 fork、不 vendor PhoneBox APK**；[ersinkoc/phonebox](https://github.com/ersinkoc/phonebox) 仅作公开接口参考。用官方 Pages + Custom HTML（或 Android 7+ 网页地址组件）承载表情球；唤醒时 `phonebox.goto` / webhook / rules / `PUT /api/settings` 切页；播完走 PhoneBox 自带空闲回主页。
> - **职责**：唤醒截流、设备侧 mute、TTS、保活仍由本仓服务/桥接；页面只负责显示与点按。三种对话链路不变；模式 3 最后做。
> - **红线**：不设默认 HOME、不装 Nabu、不改 app-op；不把伴随屏能力塞进基础终端。详见 [`architecture.md`](architecture.md)、[`roadmap.md`](roadmap.md)、[`overnight-goal-2026-12-05.md`](overnight-goal-2026-12-05.md)、[Issue #3](https://github.com/gundamff/lx04-onebot/issues/3)。

要把社区开源的 [PhoneBox](https://github.com/ersinkoc/phonebox)（MIT）和 [DroidDeck-LX04](https://github.com/EtherealX2/DroidDeck-LX04)（MIT）都吸收进来：前者界面、版式和交互完成度更好，后者对这台机器的功能更全面。落地**不是把两个 App 缝成一个，也不整仓合并任何一方**。

## 表情球页面化与管理页配置（2026-12-05 已落地）

### 为什么改

用户明确：精灵球应作为 PhoneBox 的一个页面；配置也集成到 PhoneBox；音箱小屏不再做配置，要从电脑管理页做。判定：**可行**，且正好对齐「播完不回待机 / 表情球死滞」——用 PhoneBox 自带空闲回主页，而不是我们自己盖一层 Activity 再猜何时退场。

### 已落地实现

1. **PhoneBox 表情球页面（`GET /phonebox/orb`，端口默认 `:8875`）**：
   - `src/lx04_onebot/web/static/phonebox-orb.html`：专供 PhoneBox `html` 组件（12×6 全屏，`options.url` 或内联 `options.html` 降级）加载；具备四寸圆角屏安全边距、长回复提词自动滚动 + 触控暂停、问句 2.2s 自动收起、真实 5 段 PCM WAV 音频频谱（`/api/audio/<name>/spectrum`，静音严格归零）、会眨眼/张嘴的活表情球，以及 TTS 结束自动 `phonebox.goto("1")` / `POST /api/phonebox/goto` 回待机主页。**页面零配置表单**。
2. **PhoneBox 电脑管理配置页（`GET /phonebox/settings`）**：
   - `src/lx04_onebot/web/static/phonebox-settings.html`：提供两个正交下拉（**维度 A · 对话模式** `stock_xiaoai` / `onebot (turn_based)` / `realtime_voice` × **维度 B · 唤醒来源** `native_xiaoai` / `custom_kws`，并自带矩阵护栏禁止 `stock_xiaoai + custom_kws`）、端口冲突检测（`:8875` 避开 PhoneBox `:8765`）、一键 `PUT /api/settings` 写入 PhoneBox 页面（`laoai-orb` 启用、`laoai-settings` 设为 `enabled: false` 不出现在音箱轮播页、同时注册 `laoai-settings` 电脑侧快捷入口）、切页测试按钮与官方格式导入导出 JSON（`{"phonebox":"pages","version":1,"pages":[...]}`）。
   - 音箱 4 寸屏访问 `/settings?device=1` 时自动隐藏配置表单，仅显示「请在电脑 PhoneBox 管理页配置」提示卡；Android 壳布局 `activity_main.xml` 也隐藏了左下角设置齿轮按钮。
3. **官方公开 HTTP API 客户端与同步 CLI（`src/lx04_onebot/phonebox/client.py`、`scripts/phonebox_sync.py`）**：
   - 仅调用 PhoneBox 公开端点：`GET/PUT /api/settings`、`POST /api/goto/<page>?countdown=0`、`POST /api/push/<key>`，并由本仓 Web 服务提供 `/api/phonebox/status`、`/api/phonebox/page-json`、`/api/phonebox/config`、`/api/phonebox/install`、`/api/phonebox/goto` 及跨端口 CORS。
   - 命令行快速同步示例：
     ```powershell
     python scripts/phonebox_sync.py --phonebox-url http://127.0.0.1:8765 --lx04-url http://<电脑局域网IP>:8875 --install --goto laoai-orb
     ```
4. **唤醒切页 + 后台服务播报 + 播完回主页（`scripts/device_wake_bridge.py` + `KioskKeepAliveService`）**：
   - `device_wake_bridge.py` 新增 `--ui-mode`（`auto` / `phonebox_page` / `kiosk_activity`，默认 `auto` 优先走 PhoneBox 页面）。
   - 唤醒获选（`ARB_WON`）时调用 `POST /api/goto/laoai-orb?countdown=0` 切到 PhoneBox 表情球页；收到我方回答后通过 `KioskKeepAliveService` 的 `ACTION_PLAY_TTS` 在后台 `STREAM_ALARM` 直接播放 TTS（不再拉起 `MainActivity` 盖住 PhoneBox）；播放结束调用 `/api/orb/tts-done` 并触发 `POST /api/goto/1?countdown=0` 回到 PhoneBox 待机主页（配合页面 `idleSec: 15` 双保险）。
5. **废弃 / 过渡路径**：
   - 老爱桌面壳内「`startPhoneBoxStandby` + `MainActivity` `returnToOrb` 覆盖层」已标记为**过渡兼容路径**（`--ui-mode kiosk_activity` 或 PhoneBox Agent 不可达时降级使用）；长期主路线为 **PhoneBox 页面 + `KioskKeepAliveService` 后台服务**。

### 明确不做

- 反编译 / fork / vendor PhoneBox APK
- 抢占 PhoneBox 默认 `8765`
- 在音箱 4 寸屏上继续做正式配置录入
- 把截流/mute/TTS 逻辑塞进 Custom HTML 沙盒
- 装 Nabu、改 HOME、模式 3 全面实现

---

## 历史融合方式（三层，仍有效的部分）

### 1. 设备准备共用

刷机与 WebView 是共用地基：这一步同时服务于 PhoneBox 和本仓库自己的 Kiosk 壳（同样是 WebView 容器）。DroidDeck-LX04 不依赖 WebView，但刷机与 ADB 仍然共用。

- 先刷机、开启 ADB（原厂不能装三方 APK）。具体流程见独立仓库 [lx04-flash](https://github.com/gundamff/lx04-flash)。
- **刷前必须核对机身底标是 `LX04`**。
- **WebView**：刷完先查实际版本。够 Chromium 83 就先不动系统；不够再升级，并作为 `lx04-flash` 的可选准备步骤，**不要写进 App**。改系统分区前先备份原包。
- PhoneBox 面板要求 **Chromium 83+**，缩放在 **105+** 才完整。官方安装说明见 [SETUP.md](https://github.com/ersinkoc/phonebox/blob/main/docs/SETUP.md)。

### 2. 应用并存（更新后）

- **默认待机**：官方 PhoneBox 卡片。
- **语音唤醒**：切到 PhoneBox 内的表情球页面（不是长期用本仓 Activity 盖住 PhoneBox）。
- **包名**：用户态安装后常见 `net.oxog.phonebox.deskpanel`（部分构建 `com.ersinkoc.phonebox`），可配置。
- 代码仓库保持独立，**绝不把 PhoneBox 或 DroidDeck-LX04 整仓合并进 `lx04-onebot`，也不提交任何 APK**。
- **不设默认 HOME、不装 Nabu、不改 app-op**。

### 3. 操作融合（工具链）

- 用现有 ADB 环境安装可选第三方 APK（PhoneBox）。
- **PhoneBox 优先走官方 USB 配对**。
- 需要时可用 deep link：`adb shell am start -a android.intent.action.VIEW -d "phonebox://pair?..."`（见 [issue #175](https://github.com/ersinkoc/phonebox/issues/175)）。
- 电脑侧 PhoneBox Agent 与本仓库的 host 一起跑时，**错开端口**（PhoneBox 8765 / 本仓 8875）。

---

## 明确不做的事

- 不把 PhoneBox 与 DroidDeck-LX04 缝成一个 App，也不整仓合并任何一方。
- 不把伴随能力并进基础的 AI 交互终端。
- 不反编译闭源 Nabu APK。
- 不把未经实机核对的 WebView 改包、重签、补类步骤写成标准流程。
- 不把 LX04 固件或本项目刷机脚本用于 X08E 及其他非 LX04 机型。
- 不用自建云端 ASR 推掉已跑通的官方 ASR 截流主路。

---

## 参考链接

- PhoneBox 仓库：<https://github.com/ersinkoc/phonebox>
- PhoneBox 官方 SETUP：<https://github.com/ersinkoc/phonebox/blob/main/docs/SETUP.md>
- 无摄像头配对相关讨论：<https://github.com/ersinkoc/phonebox/issues/175>
- DroidDeck-LX04 仓库：<https://github.com/EtherealX2/DroidDeck-LX04>
- 本项目刷机与安装脚本仓库：[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)
- 本仓库老 WebView 降级说明：[webview-compat.md](webview-compat.md)
- 今晚目标书：[overnight-goal-2026-12-05.md](overnight-goal-2026-12-05.md)
