# `device/` — 安装到 LX04 音箱中的主体应用（板端目录，尚未实机验证）

> [!WARNING]
> **当前状态：尚未实机验证，机器 2026-12-04 才到手。**  
> 本目录属于仓库三块中的 **第 1 块：音箱主体应用（板端落位）**，承载安装到 **小米小爱触屏音箱 LX04** 的主体应用结构说明、Goldloli 旁路适配边界与板端集成清单。
>
> **边界与目录指向（避免混放）**：
> - **刷机、备份、安装与授权脚本** 已独立放在顶层 **[`flash/`](../flash/README.md)** 目录——**请勿把刷机或安装脚本塞回本目录或 `src/lx04_onebot/` 应用代码里**，更绝对禁止将 LX04 固件用于家里现有的 **X08E**。
> - **各 Agent 适配插件本体**（AstrBot、DSH 酒馆、Hermes 等）已独立放在顶层 **[`plugins/`](../plugins/README.md)** 目录，**请勿把各平台插件实现揉进音箱主体应用**。

---

## 1. 音箱主体应用的职责边界（与电脑端预览入口的关系）

音箱主体应用（板端落位 [`device/`](README.md) + 核心逻辑与今晚电脑试跑入口 [`src/lx04_onebot/`](../src/lx04_onebot/) + 配置模板 [`config/`](../config/)）**只负责音箱基本核心能力**：

1. **自定义表情球**：在 4 寸屏（`800×480`）展示空闲/聆听/思考/说话动画、字幕、时钟或息屏，支持切换与导入表情包；
2. **基础配置**：在音箱本机可调，同时允许电脑浏览器访问同一套设置页（避免在 4 寸屏上输入长令牌，也方便实机到手前先行联调，**绝不是**把功能从音箱上拿掉；密钥只留在设备或本机忽略文件，不进仓库）；
3. **三种并列对话模式**：
   - **模式 1 · 官方原版小爱（`stock_xiaoai`）**：不接管问答，唤醒后走原厂小爱，**绝不停用米家**；
   - **模式 2 · OneBot 协议后端（`onebot`）**：获选后把原厂 ASR 文本经标准 OneBot v11 发给电脑上的机器人（如 AstrBot），再经可配置 TTS 播报；
   - **模式 3 · 双向实时语音 / 双向 TTS 后端（`realtime_voice`）**：小爱唤醒交接后将麦和喇叭交给 OpenAI Realtime / Gemini Live / 豆包 Seeduplex / Hermes 等实时会话（**不走 OneBot**，第一版留好配置与中立接口）；
4. **唤醒 / 听写旁路与播报**：沿用原厂「小爱同学」唤醒、多设备就近仲裁与原厂 ASR，接入本机 TTS 或电脑下发音频播报。

> **说明**：电脑上的 Python 服务（`src/lx04_onebot/`）目前既是主体应用核心逻辑参考实现，也是今晚的电脑开发/联调与预览入口；其 [`src/lx04_onebot/plugins/`](../src/lx04_onebot/plugins/) 子模块**仅作为外部顶层 `plugins/` 目录的清单加载注册器与接口定义**，不含任何平台插件本体。

---

## 2. 板端 WebView / Kiosk 脚手架（可构建 · 未实机验证）

| 路径 | 说明 |
| :--- | :--- |
| [`android-webview-kiosk/`](android-webview-kiosk/README.md) | 薄 Android WebView 壳：横屏全屏、加载局域网 `/orb` `/settings` `/status`、轻量保活 Service；**不重做 OneBot/TTS/唤醒** |
| 包名 | `io.github.gundamff.lx04onebot` |
| 默认安装脚本 | [`flash/04-install-app-and-grant.ps1`](../flash/04-install-app-and-grant.ps1)（需 `-ApkPath`；**尚未实机验证**） |
| 老 WebView 降级 | 页面侧见 [`docs/webview-compat.md`](../docs/webview-compat.md)；Aora Bot 能跑就跑，否则 CSS 表情球/看板降级 |

**构建**（需本机 Android SDK；本仓库不提交 APK，也不假装云端已打出二进制）：

```bash
cd device/android-webview-kiosk
gradle wrapper --gradle-version 8.2   # 如尚无 gradlew
./gradlew :app:assembleDebug
# 产物：app/build/outputs/apk/debug/app-debug.apk（被 .gitignore 忽略）
```

```powershell
powershell -ExecutionPolicy Bypass -File .\flash\04-install-app-and-grant.ps1 `
  -ApkPath .\device\android-webview-kiosk\app\build\outputs\apk\debug\app-debug.apk
```

> 脚手架存在 ≠ 已在 LX04/SP5.5 验证安装、保活、开机自启或音频焦点。

---

## 3. 推荐运行底座：社区官改 SP5.5（刷机步骤见 `flash/`）

本项目以**最佳体验**为目标，音箱端推荐底座为 **社区官改 SP5.5**（并非“尽量保留原厂系统”，也**不等于**去安装闭源 Nabu）：

- 固件出处：[xiaoai.qgmzmy.me/lx04/rom](https://xiaoai.qgmzmy.me/lx04/rom)（站点文件日期停留在约 `2024-03-22`）；
- SP5.5 刷完多显示为 **「2.99.99 开发版」**，通过桌面上的 **「英语绘本」** 入口进入完整 Android 桌面（Nabu 与 `xiaoai-lx04-agent-screen` 均按此环境编写）；
- **不要把 SP6 当首选**（入口改为「更多桌面」，验证少且有锁屏相册、米家及个别重启反馈）；
- **不要把官改目录里的 `mi_AS04-rom-user-2.6.8.rar` 当成官改刷**（那是官方包，且 2020 年后换屏机刷 2.6.8 会花屏，2021 年后有变砖报告）；
- **不要刷工程 ROM**（部分机型花屏且暂无解，通常保不住原厂唤醒）。

具体的底标核对、刷前备份、SP5.5 刷机指南、APK 安装与授权脚本已统一收口到顶层 **[`flash/`](../flash/README.md)**（配套详表见 [docs/hardware-notes.md](../docs/hardware-notes.md)）。

---

## 4. 设备侧唤醒/识别主路径：复用并适配 Goldloli（Apache 2.0）

设备侧不从零手写唤醒和拾音采集，主路径复用并适配开源项目 [**Goldloli/xiaoai-deepseek-lx04**](https://github.com/Goldloli/xiaoai-deepseek-lx04)（Apache 2.0 协议，公开完整源码与实机报告）：

1. **复用的部分**：继续沿用原厂「小爱同学」唤醒与原厂 ASR（必要时可沿用原厂 TTS 或切到可配置 TTS 引擎），通过 `logcat` 旁路读取识别结果，不抢麦重造唤醒词。
2. **改造出口**：将 Goldloli 原项目中写死调用 DeepSeek 的出口替换为 **对话模式路由器**：
   - `stock_xiaoai` → 放行给原厂小爱（保留米家）；
   - `onebot` → 走标准 OneBot v11 客户端（正向/反向 WebSocket）与电脑端机器人交互；
   - `realtime_voice` → 移交至双向实时语音后端抽象接口（不走 OneBot）。
3. **许可与署名遵守**：
   - 若后续将 Goldloli 的源码片段或改编模块收录至本目录，必须严格保留其原版权声明与 Apache 2.0 `NOTICE` 要求（置于对应改编子目录内）；
   - **不得**因此在本仓库根目录擅自新增 `LICENSE` 文件来声明 `lx04-onebot` 整体许可（本项目整体许可仍为「待定」）。

> [!CAUTION]
> **SP5.5 实机必须核对 logcat 路径！**  
> `Goldloli/xiaoai-deepseek-lx04` 的 logcat 旁路**只在原厂 `2.42.118` 固件上验证过**。  
> 刷到社区官改 **SP5.5（2.99.99 开发版）** 后，小爱语音服务包名、日志 Tag、唤醒获选事件字段、ASR 最终文本格式以及原厂播报拦截方式都可能存在差异。  
> **明日实机刷完 SP5.5 后，请使用 [`flash/05-capture-logcat-sp55.ps1`](../flash/05-capture-logcat-sp55.ps1) 抓取真实 `logcat` 样本逐项核对，绝不可假定原厂 `2.42.118` 的正则与路径原样可用！**  
> 本仓库可保留旁路适配器**结构**，但**不会**编造「已在 SP5.5 工作」的正则，也不把唤醒/ASR 标成已完成。

---

## 5. 额外能力与插件的协作方式（均不混入本目录）

- **各 Agent 适配插件（AstrBot / DSH 酒馆 / Hermes 等）**：统一位于顶层 [`plugins/`](../plugins/README.md)，安装时可按需选择装到 **音箱（`speaker`）** 或运行在 **电脑（`pc`）**；第一版仅保留接口、目录与清单。
- **状态/额度看板（非基础配置）**：刷完 SP5.5 从「英语绘本」进入安卓桌面后，可通过本目录 WebView 壳或全屏浏览器加载电脑/局域网桥接服务提供的 `/status` 轮播页，或与 `/orb` 表情球页面共用本地 WebView 容器切换。
- 以上板端 WebView、APK 安装与后台保活形态均**尚未在 LX04 实机验证**；当前仅具备**可构建脚手架 + 文档化安装路径**。
