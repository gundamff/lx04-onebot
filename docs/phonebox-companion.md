# 官方 PhoneBox 集成与伴随屏口径（老爱桌面）

> **最新口径（2026-12-05，Asia/Hong_Kong）**：
> - 产品名 **「老爱桌面」**；默认待机目标 = **官方 PhoneBox 卡片**；**语音唤醒 = 表情球（精灵球）作为 PhoneBox 的一个页面**（不再把覆盖层 Activity 盖住 PhoneBox 当长期方案）。
> - **配置**：不在音箱 4 寸屏上做配置；配置进电脑上 **PhoneBox 管理页**（常见 `http://127.0.0.1:8765/settings`）。设置项为两个下拉（维度 A 对话模式 / 维度 B 唤醒来源）。
> - **端口**：本仓预览服务现网常用 `http://192.168.31.161:8875`；**不得抢 PhoneBox 的 8765**。
> - **集成方式**：**不反编译、不 fork、不 vendor PhoneBox APK**；[ersinkoc/phonebox](https://github.com/ersinkoc/phonebox) 仅作公开接口参考。用官方 Pages + Custom HTML（或 Android 7+ 网页地址组件）承载表情球；唤醒时 `phonebox.goto` / webhook / rules / `PUT /api/settings` 切页；播完走 PhoneBox 自带空闲回主页。
> - **职责**：唤醒截流、设备侧 mute、TTS、保活仍由本仓服务/桥接；页面只负责显示与点按。三种对话链路不变；模式 3 最后做。
> - **红线**：不设默认 HOME、不装 Nabu、不改 app-op；不把伴随屏能力塞进基础终端。详见 [`architecture.md`](architecture.md)、[`roadmap.md`](roadmap.md)、[`overnight-goal-2026-12-05.md`](overnight-goal-2026-12-05.md)、[Issue #3](https://github.com/gundamff/lx04-onebot/issues/3)。

要把社区开源的 [PhoneBox](https://github.com/ersinkoc/phonebox)（MIT）和 [DroidDeck-LX04](https://github.com/EtherealX2/DroidDeck-LX04)（MIT）都吸收进来：前者界面、版式和交互完成度更好，后者对这台机器的功能更全面。落地**不是把两个 App 缝成一个，也不整仓合并任何一方**。

## 表情球页面化与管理页配置（2026-12-05 新增，今晚落地）

### 为什么改

用户明确：精灵球应作为 PhoneBox 的一个页面；配置也集成到 PhoneBox；音箱小屏不再做配置，要从电脑管理页做。判定：**可行**，且正好对齐「播完不回待机 / 表情球死滞」——用 PhoneBox 自带空闲回主页，而不是我们自己盖一层 Activity 再猜何时退场。

### 怎么做

1. **页面**：在 PhoneBox 增加表情球页（Custom HTML 指向本仓托管的 orb UI，或网页地址组件）。本仓 orb 资源仍可由 `lx04-onebot` Web 服务提供，端口用 **8875**（或其它非 8765 端口）。
2. **切页**：唤醒时由桥接/规则调用 PhoneBox 公开 API 切到表情球页；TTS 结束后触发空闲回主页（对齐会话收尾）。
3. **配置**：在电脑打开 PhoneBox 管理页完成两个下拉与连接项。不能往 PhoneBox 原生设置列表硬塞一级菜单（插件系统仍在路线图）；用 add-on / 自定义页面 / `PUT /api/settings` 把配置做进管理侧。
4. **废弃路径**：老爱桌面壳里「`startPhoneBoxStandby` + `returnToOrb` 覆盖层切回」可暂留兼容，但文档标明为过渡；长期以 PhoneBox 页面为准。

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
