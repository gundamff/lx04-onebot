# `device/` — 安装到 LX04 音箱中的主体应用（板端目录，尚未实机验证）

> [!WARNING]
> **当前状态：尚未在 LX04 实机验证。**
> 本目录承载安装到 **小米小爱触屏音箱 LX04** 的主体应用板端脚手架、Goldloli 旁路适配边界与板端集成清单。
>
> **三仓边界与指向（避免混放）**：
> - **刷机、备份、Kiosk APK 安装授权与 SP5.5 `logcat` 采样脚本** 已独立拆分至 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** —— **请勿把刷机或安装脚本放回本目录或 `src/lx04_onebot/`**，更绝对禁止将 LX04 固件用于家里现有的 **X08E**。
> - **AstrBot 伴随插件** 已独立拆分至 **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)**；额度采集器与暂留原型的 DSH 酒馆 / Hermes 适配器位于顶层 [`plugins/`](../plugins/README.md)。

---

## 1. 音箱主体应用的职责边界（与电脑端预览入口的关系）

音箱主体应用（板端落位 [`device/`](README.md) + 核心逻辑与电脑端运行时 [`src/lx04_onebot/`](../src/lx04_onebot/) + 配置模板 [`config/`](../config/)）**只负责音箱基本核心能力**：

1. **自定义表情角色（Powered by Aora Bot）**：在 4 寸屏（`800×480`）展示空闲/聆听/思考/说话动画、字幕、时钟或息屏，支持切换与导入预设；
2. **基础配置**：在音箱本机可调，同时允许电脑浏览器访问同一套设置页（避免在 4 寸屏上输入长令牌；密钥只留在设备或本机忽略文件，不进仓库）；
3. **三种并列对话模式**：
   - **模式 1 · 官方原版小爱（`stock_xiaoai`）**：不接管问答，唤醒后走原厂小爱，**绝不停用米家**；
   - **模式 2 · OneBot 协议后端（`onebot`）**：获选后把原厂 ASR 文本经标准 OneBot v11 发给电脑上的机器人（如 AstrBot），再经可配置 TTS 播报；
   - **模式 3 · 双向实时语音 / 双向 TTS 后端（`realtime_voice`）**：小爱唤醒交接后将麦和喇叭交给 OpenAI Realtime / Gemini Live / 豆包 Seeduplex / Hermes 等实时会话（**不走 OneBot**，PC 端已提供 `local_loopback`）；
4. **唤醒 / 听写旁路与播报**：沿用原厂「小爱同学」唤醒、多设备就近仲裁与原厂 ASR，接入本机 TTS 或电脑下发音频播报。

---

## 2. 板端 WebView / Kiosk 脚手架（可构建 · 未实机验证）

| 路径 | 说明 |
| :--- | :--- |
| [`android-webview-kiosk/`](android-webview-kiosk/README.md) | 薄 Android WebView 壳（`:app`）+ 跨 UID 看护/快捷入口（`:reopen`）：横屏全屏超薄顶栏、加载局域网 `/orb` `/settings` `/status`、前台保活与悬浮重开胶囊、`HOME` 桌面别名；**不重做 OneBot/TTS/唤醒** |
| 包名 | 主壳 `io.github.gundamff.lx04onebot`；独立看护 `io.github.gundamff.lx04onebot.reopen`（双 APK 均需安装以缓解 `micolauncher` 单包强停） |
| 刷机与安装脚本 | **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** 中的 `scripts/04-install-app-and-grant.ps1`（需 `-ApkPath`；**尚未实机验证**） |
| 老 WebView 降级 | 页面侧见 [`docs/webview-compat.md`](../docs/webview-compat.md)；Aora Bot 能跑就跑，否则 CSS 表情球/看板降级 |

**构建**（需本机 Android SDK；本仓库不提交 APK 或 `gradle-wrapper.jar`）：

```bash
cd device/android-webview-kiosk
gradle wrapper --gradle-version 8.2   # 如尚无 gradlew
./gradlew :app:assembleDebug :reopen:assembleDebug
# 产物：
#   app/build/outputs/apk/debug/app-debug.apk
#   reopen/build/outputs/apk/debug/reopen-debug.apk（均被 .gitignore 忽略）
```

构建完成后，在 [`lx04-flash`](https://github.com/gundamff/lx04-flash) 仓库执行安装与授权（先跑 `-DryRun` 演练）：

```powershell
# 在 lx04-flash 仓库目录下执行
powershell -ExecutionPolicy Bypass -File .\scripts\04-install-app-and-grant.ps1 `
  -ApkPath ..\lx04-onebot\device\android-webview-kiosk\app\build\outputs\apk\debug\app-debug.apk
```

> 脚手架存在 ≠ 已在 LX04/SP5.5 验证安装、保活、开机自启或音频焦点。

---

## 3. 推荐运行底座：社区官改 SP5.5（完整刷机步骤见 `lx04-flash`）

本项目以**最佳体验**为目标，音箱端推荐底座为 **社区官改 SP5.5**（刷 SP5.5 **不等于**安装或复用闭源 Nabu APK）：

- 固件出处：[xiaoai.qgmzmy.me/lx04/rom](https://xiaoai.qgmzmy.me/lx04/rom)（站点文件日期停留在约 `2024-03-22`）；
- SP5.5 刷完多显示为 **「2.99.99 开发版」**，通过桌面上的 **「英语绘本」** 入口进入完整 Android 桌面；
- 具体的底标核对、刷前备份、SP5.5 刷机指南、APK 安装授权与 ROM 避坑详表统一维护在独立仓库 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)**（本仓简要整合说明见 [`docs/hardware-notes.md`](../docs/hardware-notes.md)）。

---

## 4. 设备侧唤醒/识别主路径：复用并适配 Goldloli（Apache 2.0）

设备侧不从零手写唤醒和拾音采集，主路径复用并适配开源项目 [**Goldloli/xiaoai-deepseek-lx04**](https://github.com/Goldloli/xiaoai-deepseek-lx04)（Apache 2.0 协议，公开完整源码与实机报告）：

1. **复用的部分**：继续沿用原厂「小爱同学」唤醒与原厂 ASR（必要时可沿用原厂 TTS 或切到可配置 TTS 引擎），通过 `logcat` 旁路读取识别结果，不抢麦重造唤醒词。
2. **改造出口**：将 Goldloli 原项目中写死调用 DeepSeek 的出口替换为 **对话模式路由器**（`stock_xiaoai` / `onebot` / `realtime_voice`）。
3. **许可与署名遵守**：
   - 若后续将 Goldloli 的源码片段或改编模块收录至本目录，必须严格保留其原版权声明与 Apache 2.0 `NOTICE` 要求；
   - **不得**因此在本仓库根目录擅自新增 `LICENSE` 文件（本项目整体许可仍为「待定」）。

> [!CAUTION]
> **SP5.5 实机必须核对 logcat 路径！**
> `Goldloli/xiaoai-deepseek-lx04` 的 logcat 旁路**只在原厂 `2.42.118` 固件上验证过**。
> 刷完 SP5.5 后，请使用 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** 中的 `scripts/05-capture-logcat-sp55.ps1` 抓取真实 `logcat` 样本逐项核对，**绝不可假定原厂 `2.42.118` 的正则与路径原样可用**！
> 本仓库可保留旁路适配器**结构**，但**不会**编造「已在 SP5.5 工作」的正则，也不把唤醒/ASR 标成已完成。

---

## 5. 额外能力与插件的协作方式（均不混入本目录）

- **AstrBot 伴随插件**：独立维护于 **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)**；
- **仓内保留插件**：`quota-status-board` 额度采集器与暂留原型的 DSH 酒馆 / Hermes 适配器位于顶层 [`plugins/`](../plugins/README.md)（DSH / Hermes 后续可各自独立成仓）；
- 以上板端 WebView、APK 安装与后台保活形态均**尚未在 LX04 实机验证**；当前仅具备**可构建脚手架 + 文档化安装路径**。
