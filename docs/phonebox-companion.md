# 可选伴随屏 PhoneBox 的融合口径

> **状态**：这是口径记录，**尚未在 LX04 实机验证 PhoneBox**。本次只记录方案，不实装脚本、不升级 WebView、不安装 App、不改业务代码。

社区开源 [PhoneBox](https://github.com/ersinkoc/phonebox)（MIT；最近一次调研时最新版本为 **v0.10.11**）把旧安卓设备当电脑桌面副屏使用。Android 客户端是 Kotlin + 系统 WebView（包名 `net.oxog.phonebox.deskpanel`，minSdk 21），PC 端是 .NET 10 Agent。官方文档不提 LX04，项目本身也不要求 Root；Root 只在替换系统 WebView 时才需要。面板要求 **Chromium 83+**，缩放在 **105+** 才完整。官方安装说明见 [SETUP.md](https://github.com/ersinkoc/phonebox/blob/main/docs/SETUP.md)。

本仓库继续把 `lx04-onebot` 当作 AI 交互终端；PhoneBox 只作为可选伴随屏参考进来，**不整仓合并，也不做进基础终端**。

---

## 已确认的融合方式（三层）

### 1. 设备准备共用

刷机与 WebView 是共用地基：这一步同时服务于 PhoneBox 和本仓库自己的 Kiosk 壳（同样是 WebView 容器）。

- 先刷机、开启 ADB（原厂不能装三方 APK）。刷机教程此前已单独说明，此处不重复刷机步骤；具体流程见独立仓库 [lx04-flash](https://github.com/gundamff/lx04-flash)。
- **刷前必须核对机身底标是 `LX04`**。不要把 LX04 固件刷到现有 X08E 或其他非 LX04 设备上。
- **WebView**：刷完先查实际版本。够 Chromium 83 就先不动系统；不够再升级，并作为 `lx04-flash` 的可选准备步骤，**不要写进 App**。改系统分区前先备份原包。
- 社区流传的「改包名、用 testkey 重签、再补一个系统缺的类」等做法，等实机核对后再考虑收进脚本，**现在不要写成标准步骤**。公开材料里最接近的是「小爱老师」文档（[docs.midrai.cn](https://docs.midrai.cn/)），但那是另一台设备，不要直接套用；该文档要求保持包名 `com.android.webview`、替换系统 apk。PhoneBox 官方并不要求必须升到 WebView 138。

### 2. 应用并存

- `lx04-onebot` 继续当 AI 交互终端（薄 WebView Kiosk 壳）。
- PhoneBox 当**可选伴随屏**，负责硬件监控、宏、额度看板等能力。这些能力不塞进基础终端。
- 代码仓库保持独立，不把 PhoneBox 整仓合并进 `lx04-onebot`。
- 小爱和米家是否保留，取决于刷机包，不是 PhoneBox 或本仓库 App 能够保证的。

### 3. 操作融合（工具链预留，尚未实现）

以下只是预留说明，当前不实装脚本：

- 用现有 ADB 环境一键安装 PhoneBox APK。
- **优先走官方 USB 配对**（不需要摄像头）：在 Agent 里打开 Wi-Fi 后，插一次线即可完成配对，之后可以无线使用。
- 需要时可用 deep link 把配对链接塞进 App：

  ```text
  adb shell am start -a android.intent.action.VIEW -d "phonebox://pair?..."
  ```

  该用法仅见于 [issue #175](https://github.com/ersinkoc/phonebox/issues/175)，官方 [SETUP.md](https://github.com/ersinkoc/phonebox/blob/main/docs/SETUP.md) 并未写明。打开后音箱上还要确认校验码。
- 电脑侧 PhoneBox Agent 与本仓库的 host 可以一起跑。

---

## 明确不做的事

- 不把 PhoneBox 并进基础的 AI 交互终端，也不以实现其全部 widget 或面板能力为目标。
- 不反编译闭源 Nabu APK。
- 不把未经实机核对的 WebView 改包、重签、补类步骤写成标准流程。
- 不把 LX04 固件或本项目刷机脚本用于 X08E 及其他非 LX04 机型。

---

## 参考链接

- PhoneBox 仓库：<https://github.com/ersinkoc/phonebox>
- 官方 SETUP：<https://github.com/ersinkoc/phonebox/blob/main/docs/SETUP.md>
- 无摄像头配对相关讨论：<https://github.com/ersinkoc/phonebox/issues/175>
- 「小爱老师」WebView 相关公开文档（设备不同，勿直接套用）：<https://docs.midrai.cn/>
- 本项目刷机与安装脚本仓库：[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)
- 本仓库老 WebView 降级说明：[webview-compat.md](webview-compat.md)
