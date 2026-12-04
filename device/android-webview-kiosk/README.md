# android-webview-kiosk — LX04 薄 WebView / Kiosk 壳（可构建脚手架 · 尚未实机验证）

> [!WARNING]
> **状态：脚手架可在装有 Android SDK 的机器上构建，但尚未在真实 LX04 / 社区官改 SP5.5 上验证。**
> 本目录**不包含**预编译 APK 或 `gradle-wrapper.jar`（仓库禁止提交 `*.apk` 与 wrapper jar）。不要把本壳当成已完成的板端主体应用闭环。

## 职责（刻意做薄）

- 全屏横屏 WebView，面向 LX04 4 寸 `800×480` 面板。
- 加载**同一套**电脑/局域网 Python UI：`/orb`、`/settings`、`/status`。
- 仅保留保活用的轻量前台 Service + 可选开机启动；**不在 Java 内重做 OneBot / TTS / 唤醒 / ASR**。
- 包名：`io.github.gundamff.lx04onebot`（与独立仓库 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** 的 `scripts/04-install-app-and-grant.ps1` 默认一致）。

## 构建（需本机 Android SDK）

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

## 用 GitHub Actions 下载调试 APK

本机没有 Android SDK、或本地打包不方便时，可从 GitHub Actions 取同一份 `assembleDebug` 产物（仓库仍不提交 `*.apk`）。

1. 打开 [Build kiosk debug APK](https://github.com/gundamff/lx04-onebot/actions/workflows/build-kiosk-apk.yml)。
2. 在 `main` 分支上点击 **Run workflow** 手动触发；也可在向 `main` 的 push / pull request 变更了本目录或该工作流文件时自动构建。
3. 运行成功后，在该次 run 的 Artifacts 里下载 `app-debug`（默认保留 7 天），解压得到 `app-debug.apk`。
4. 再按下面的 `lx04-flash` 步骤安装。正式签名发版尚未启用，见工作流内注释。

## 安装到 LX04（仍标记为未验证 · 刷机与安装脚本位于 `lx04-flash`）

1. 电脑端启动 `python -m lx04_onebot --serve --host 0.0.0.0 --port 8765`，记下电脑局域网 IP，例如 `http://192.168.x.x:8765/orb`。
2. 在 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** 仓库中按顺序完成 `-DryRun` 演练、底标 **LX04** 确认（拒绝 `X08E`）、刷前备份与社区官改 **SP5.5** 刷机。
3. 使用 `lx04-flash` 安装并授权（建议先加 `-DryRun` 演练）：

```powershell
# 在 lx04-flash 仓库目录下执行
powershell -ExecutionPolicy Bypass -File .\scripts\04-install-app-and-grant.ps1 `
  -ApkPath ..\lx04-onebot\device\android-webview-kiosk\app\build\outputs\apk\debug\app-debug.apk
```

4. 在音箱上打开 **LX04-OneBot**，把顶部地址栏改成电脑局域网 UI（如 `http://<电脑局域网IP>:8765/orb`）；用顶栏按钮在 `/orb`、`/settings`、`/status` 间切换。
5. 老 WebView 下表情角色/看板会自动走页面内 CSS 降级（见 `src/lx04_onebot/web/static/webview-compat.js`），**不代表**唤醒旁路已在 SP5.5 跑通。

## 诚实边界

| 项目 | 状态 |
| :--- | :--- |
| Gradle 工程与清单 | 已提供 |
| 实机安装 / 保活 / 开机自启 | **未验证** |
| Goldloli logcat 旁路 | **未验证**（且原项目仅测过原厂 2.42.118） |
| 刷机与安装脚本 | 已拆至独立仓库 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** |
| AstrBot 伴随插件 | 已拆至独立仓库 **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)** |
