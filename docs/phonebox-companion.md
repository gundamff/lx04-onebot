# 官方 PhoneBox 集成与伴随屏口径（老爱桌面）

> **最新口径（WebView 138 升级后）**：
> - 产品名 **「老爱桌面」**；**WebView 升至 138 后，默认待机目标 = 官方 PhoneBox 卡片（最终额度卡走 PhoneBox）**，**语音唤醒 = Aora / 黑白表情球**，**三种对话链路不变**。
> - **可维护集成方式**：**不整仓合并 PhoneBox 源码、不提交 APK**；按 **阶段 A（WebView → 138）→ 阶段 B（用户态安装官方 PhoneBox APK，默认实机包名 `net.oxog.phonebox.deskpanel`，亦支持配置为 `com.ersinkoc.phonebox` 等其他构建包名）→ 阶段 C（老爱桌面壳待机态 `startPhoneBoxStandby` Intent 拉起 PhoneBox，唤醒态 `returnToOrb` 切回表情球）** 协同工作。
> - **降级与红线**：WebView 未达标或未装 PhoneBox 时自动降级为本仓自带卡片待机（`#standbyHome`）；全程**不设默认 HOME、不装 Nabu、不改 app-op**。详见 [`architecture.md`](architecture.md)、[`roadmap.md`](roadmap.md) 与 [`device/README.md`](../device/README.md)。

要把社区开源的 [PhoneBox](https://github.com/ersinkoc/phonebox)（MIT；最近一次调研时最新版本为 **v0.10.11**）和 [DroidDeck-LX04](https://github.com/EtherealX2/DroidDeck-LX04)（MIT）都吸收进来：前者界面、版式和交互完成度更好，后者对这台机器的功能更全面。落地**不是把两个 App 缝成一个，也不整仓合并任何一方**，而是做成我们自己的伴随屏。

这里的「更全面」按 LX04 适配来理解，不是跟 PhoneBox 的 widget 数量比宽。

- **观感参考 PhoneBox**：版式、模板和交互完成度向它看齐。Android 客户端是 Kotlin + 系统 WebView（包名 `net.oxog.phonebox.deskpanel`，minSdk 21），PC 端是 .NET 10 Agent。官方文档不提 LX04，项目本身也不要求 Root；Root 只在替换系统 WebView 时才需要。面板要求 **Chromium 83+**，缩放在 **105+** 才完整。官方安装说明见 [SETUP.md](https://github.com/ersinkoc/phonebox/blob/main/docs/SETUP.md)。
- **能力与设备适配对齐 DroidDeck-LX04** 里对 LX04 更实用的部分：800×480、512MB、零 WebView、一键 ADB 安装、scrcpy 投屏、按 LX04 比例预览，以及硬件监控、宏、媒体/歌词、AI 用量等已按这台机器做的能力。

本仓库继续把 `lx04-onebot` 当作 AI 交互终端；伴随能力不塞进基础终端，继续用插件。音箱负责显示和点按，取数和执行在电脑或 bot 侧。

---

## 已确认的融合方式（三层）

### 1. 设备准备共用

刷机与 WebView 是共用地基：这一步同时服务于 PhoneBox 和本仓库自己的 Kiosk 壳（同样是 WebView 容器）。DroidDeck-LX04 不依赖 WebView，但刷机与 ADB 仍然共用。

- 先刷机、开启 ADB（原厂不能装三方 APK）。刷机教程此前已单独说明，此处不重复刷机步骤；具体流程见独立仓库 [lx04-flash](https://github.com/gundamff/lx04-flash)。
- **刷前必须核对机身底标是 `LX04`**。不要把 LX04 固件刷到现有 X08E 或其他非 LX04 设备上。
- **WebView**：刷完先查实际版本。够 Chromium 83 就先不动系统；不够再升级，并作为 `lx04-flash` 的可选准备步骤，**不要写进 App**。改系统分区前先备份原包。
- 社区流传的「改包名、用 testkey 重签、再补一个系统缺的类」等做法：**已有升级成功经验可参考**（常见是从 WebView 61 升到 138；官方下限仍是 83+，不必教条非 138）。已在 [`lx04-flash`](https://github.com/gundamff/lx04-flash) 增加**可选准备**文档/脚本 `docs/06-webview-upgrade-prep.md` + `scripts/06-webview-upgrade-prep.ps1`（默认只探测+备份，**不自动改分区**）。公开材料里最接近的是「小爱老师」文档（[docs.midrai.cn](https://docs.midrai.cn/)），但设备不同，**不要直接套用当保证成功**；必须先备份原包，只在底标为 LX04 的机器上由实机操作验证。PhoneBox 官方并不要求必须升到 WebView 138。

### 2. 应用并存与壳内切换（老爱桌面 × 官方 PhoneBox）

- **老爱桌面（`lx04-onebot`）** 继续作为 AI 语音交互终端与薄 WebView 壳：
  - **默认待机（WebView ≥ 138 且已装官方 PhoneBox APK）**：调用 `startPhoneBoxStandby()` 通过用户态 `Intent` 拉起官方 PhoneBox 卡片（**最终额度卡走 PhoneBox**）；
  - **语音唤醒 / 返回入口**：调用 `returnToOrb()`（或 `ACTION_RETURN_TO_ORB`）切回 **老爱桌面** 的 Aora / 黑白表情球，三种对话链路不变；
  - **降级兜底**：WebView 未达标或尚未安装 PhoneBox APK 时，自动降级为本仓自带卡片待机（`#standbyHome`）。
- **包名可配置**：官方 PhoneBox APK 用户态安装后默认实机包名为 `net.oxog.phonebox.deskpanel`（部分构建可能为 `com.ersinkoc.phonebox`），均可在老爱桌面设置页或壳 Intent Extra 中配置 `phonebox_package` / `phonebox_activity`。
- 代码仓库保持独立，**绝不把 PhoneBox 或 DroidDeck-LX04 整仓合并进 `lx04-onebot`，也不提交任何 APK**；DroidDeck-LX04 仍可作为按需参考。
- **不设默认 HOME、不装 Nabu、不改 app-op**；小爱和米家是否保留取决于刷机包与系统基线。

### 3. 操作融合（工具链预留，尚未实现）

以下只是预留说明，当前不实装脚本：

- 用现有 ADB 环境一键安装可选第三方 APK（PhoneBox；以及 DroidDeck-LX04 已强调的一键 ADB 安装）。
- **PhoneBox 优先走官方 USB 配对**（不需要摄像头）：在 Agent 里打开 Wi-Fi 后，插一次线即可完成配对，之后可以无线使用。
- 需要时可用 deep link 把配对链接塞进 PhoneBox：

  ```text
  adb shell am start -a android.intent.action.VIEW -d "phonebox://pair?..."
  ```

  该用法仅见于 [issue #175](https://github.com/ersinkoc/phonebox/issues/175)，官方 [SETUP.md](https://github.com/ersinkoc/phonebox/blob/main/docs/SETUP.md) 并未写明。打开后音箱上还要确认校验码。
- 电脑侧 PhoneBox Agent 与本仓库的 host 可以一起跑。DroidDeck-LX04 的 scrcpy 投屏与按 LX04 比例预览，只作为我们自己伴随屏要对齐的能力，当前不实装。

---

## 明确不做的事

- 不把 PhoneBox 与 DroidDeck-LX04 缝成一个 App，也不整仓合并任何一方。
- 不把伴随能力并进基础的 AI 交互终端；现阶段也不实现完整伴随屏。
- 不反编译闭源 Nabu APK。
- 不把未经实机核对的 WebView 改包、重签、补类步骤写成标准流程。
- 不把 LX04 固件或本项目刷机脚本用于 X08E 及其他非 LX04 机型。

---

## 参考链接

- PhoneBox 仓库：<https://github.com/ersinkoc/phonebox>
- PhoneBox 官方 SETUP：<https://github.com/ersinkoc/phonebox/blob/main/docs/SETUP.md>
- 无摄像头配对相关讨论：<https://github.com/ersinkoc/phonebox/issues/175>
- DroidDeck-LX04 仓库：<https://github.com/EtherealX2/DroidDeck-LX04>
- 「小爱老师」WebView 相关公开文档（设备不同，勿直接套用）：<https://docs.midrai.cn/>
- 本项目刷机与安装脚本仓库：[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)
- 本仓库老 WebView 降级说明：[webview-compat.md](webview-compat.md)
