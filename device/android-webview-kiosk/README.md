# android-webview-kiosk — LX04 薄 WebView / Kiosk 壳（可构建脚手架 · 尚未实机验证）

> [!WARNING]
> **状态：脚手架可在装有 Android SDK 的机器上构建，但尚未在真实 LX04 / 社区官改 SP5.5 上验证。**  
> 本目录**不包含**预编译 APK（仓库禁止提交 `*.apk`）。不要把本壳当成已完成的板端主体应用闭环。

## 职责（刻意做薄）

- 全屏横屏 WebView，面向 LX04 4 寸 `800×480` 面板。
- 加载**同一套**电脑/局域网 Python UI：`/orb`、`/settings`、`/status`。
- 仅保留保活用的轻量前台 Service + 可选开机启动；**不在 Java 内重做 OneBot / TTS / 唤醒 / ASR**。
- 包名：`io.github.gundamff.lx04onebot`（与 [`flash/04-install-app-and-grant.ps1`](../../flash/04-install-app-and-grant.ps1) 默认一致）。

## 构建（需本机 Android SDK；本云端环境可能无法产出 APK）

前置：Android SDK（API 27+ / compileSdk 34）、JDK 17、网络拉取 Gradle 8.2。

```bash
cd device/android-webview-kiosk

# 若尚未生成 wrapper jar，可先用本机已装的 Gradle：
gradle wrapper --gradle-version 8.2

# Debug APK
./gradlew :app:assembleDebug

# 产物（被仓库 .gitignore 忽略，勿提交）
# app/build/outputs/apk/debug/app-debug.apk
```

Android Studio：Open `device/android-webview-kiosk` → Sync → Build APK。

## 安装到 LX04（仍标记为未验证）

1. 电脑端启动 `python -m lx04_onebot --web`（或项目文档中的 Web 预览命令），记下局域网 IP，例如 `http://192.168.x.x:8765/orb`。
2. 确认机身底标为 **LX04**，完成 `flash/01` / `02` / `03`（SP5.5）后再安装。
3. 安装并授权（DryRun 可先演练）：

```powershell
powershell -ExecutionPolicy Bypass -File .\flash\04-install-app-and-grant.ps1 `
  -ApkPath .\device\android-webview-kiosk\app\build\outputs\apk\debug\app-debug.apk
```

4. 在音箱上打开 **LX04-OneBot**，把地址改成电脑局域网 UI；用顶栏在 `/orb`、`/settings`、`/status` 间切换。
5. 老 WebView 下表情球/看板会自动走页面内 CSS 降级（见 `src/lx04_onebot/web/static/webview-compat.js`），**不代表**唤醒旁路已在 SP5.5 跑通。

## 诚实边界

| 项目 | 状态 |
| :--- | :--- |
| Gradle 工程与清单 | 已提供 |
| 实机安装 / 保活 / 开机自启 | **未验证** |
| Goldloli logcat 旁路 | **未验证**（且原项目仅测过原厂 2.42.118） |
| 模式 3 / AstrBot 等插件本体 | 不在本壳范围 |

刷机与安装脚本仍只在顶层 [`flash/`](../../flash/README.md)，不会搬进本目录。
