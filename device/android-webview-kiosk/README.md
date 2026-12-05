# android-webview-kiosk — LX04 薄 WebView / Kiosk 壳 + 跨 UID 看护模块（待 SP5.5 实机复核）

> [!WARNING]
> **状态：可在装有 Android SDK 的机器上构建双 APK，保活 / 跨 UID 看护 / 旁路行为仍需在真实 LX04 / 社区官改 SP5.5 上实机核验。**
> 本目录**不包含**预编译 APK 或 `gradle-wrapper.jar`（仓库禁止提交 `*.apk` 与 wrapper jar）。

## 模块组成（双包 / 独立 UID）

| Gradle 模块 | `applicationId` | 桌面入口 | 职责 |
| :--- | :--- | :--- | :--- |
| `:app` | `io.github.gundamff.lx04onebot` | `LX04-OneBot`（`MAIN+LAUNCHER`）<br>`LX04-OneBot 桌面`（`HOME+DEFAULT` 别名，可在系统桌面选择器中选用） | 横屏超薄 WebView 壳（总顶栏约 `49dp`，在 LX04 1.5x hdpi 下约 `74px`，把约 `406px` 留给 `/orb` `/settings` `/status`）、`stopWithTask=false` 前台保活通知、`onTaskRemoved` 尽力重拉、切后台时可选悬浮重开胶囊（`SYSTEM_ALERT_WINDOW`）、定时向 `:reopen` 发心跳。**不在 Java 内重做 OneBot / TTS / 唤醒 / ASR。** |
| `:reopen` | `io.github.gundamff.lx04onebot.reopen` | `打开 LX04-OneBot`（`MAIN+LAUNCHER`） | **独立 UID 看护与桌面快捷重开入口**：开机自启（`BOOT_COMPLETED`）+ 周期检测主包 `ApplicationInfo.FLAG_STOPPED` 与心跳超时；主包被桌面强停或进程死亡时尝试拉起主包 `MainActivity`，并在授予悬浮窗权限时提供存活于独立 UID 的「重开 LX04」胶囊。 |

## 关于 `micolauncher` 强停与保活的诚实边界

- **客观事实**：当 `com.xiaomi.micolauncher` 对主包 `io.github.gundamff.lx04onebot` 执行 **Force stop** 时，Android 会终止该 UID 的全部进程、前台 Service（`START_STICKY` 无法自救）、同 UID 悬浮窗以及同 UID 闹钟，并将该包标记为 `FLAG_STOPPED`。**本项目不宣称能在同包内阻止系统强停。**
- **分层缓解措施**：
  1. **仅切后台 / 清任务未强停**：主包不 `finish()` onPause，`KioskKeepAliveService`（`stopWithTask=false`）保持前台通知并显示「返回 LX04」悬浮胶囊（需 `SYSTEM_ALERT_WINDOW`），`onTaskRemoved` 尽力拉起。
  2. **仅主包被 `micolauncher` 强停**：独立 UID 的 `:reopen` 包（`io.github.gundamff.lx04onebot.reopen`）不受主包强停波及，检测到 `FLAG_STOPPED` 或心跳中断后会按冷却间隔尝试拉起主包 `MainActivity`。
  3. **仍无法自动恢复的边界**：如果 `micolauncher` 或系统清理策略**同时强停了 `:reopen` 包**，或 ROM 拦截了三方 `BOOT_COMPLETED` / 后台 `startActivity`，则两包均无法自动拉起，需由用户点击桌面 **「打开 LX04-OneBot」** / **「LX04-OneBot」** 图标，或在 Home 选择器中将 **「LX04-OneBot 桌面」** 设为桌面入口重新进入。

## 构建（需本机 Android SDK）

前置：Android SDK（API 27+ / compileSdk 34）、JDK 17、网络拉取 Gradle 8.2。

```bash
cd device/android-webview-kiosk

# 若尚未生成 wrapper jar，可先用本机已装的 Gradle：
gradle wrapper --gradle-version 8.2

# 同时构建主壳与跨 UID 看护 Debug APK
./gradlew :app:assembleDebug :reopen:assembleDebug

# 产物（被仓库 .gitignore 忽略，勿提交）：
#   app/build/outputs/apk/debug/app-debug.apk
#   reopen/build/outputs/apk/debug/reopen-debug.apk
```

Android Studio：Open `device/android-webview-kiosk` → Sync → Build `:app` 与 `:reopen`。

## 用 GitHub Actions 下载调试 APK

本机没有 Android SDK、或本地打包不方便时，可从 GitHub Actions 取同一份 `assembleDebug` 产物（仓库仍不提交 `*.apk`）。

1. 打开 [Build kiosk debug APK](https://github.com/gundamff/lx04-onebot/actions/workflows/build-kiosk-apk.yml)。
2. 在 `main` 分支上点击 **Run workflow** 手动触发；也可在向 `main` 的 push / pull request 变更了本目录或该工作流文件时自动构建。
3. 运行成功后，在 Artifacts 中下载 **`app-debug`**（主壳 `app-debug.apk`）与 **`reopen-debug`**（独立看护 `reopen-debug.apk`，默认保留 7 天）。
4. 再按下面步骤安装两个 APK。

## 安装到 LX04（请同时安装主包 + 看护包 · 刷机与安装脚本位于 `lx04-flash`）

1. 电脑端启动 `python -m lx04_onebot --serve --host 0.0.0.0 --port 8765`，记下电脑局域网 IP，例如 `http://192.168.x.x:8765/orb`。
2. 在 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** 仓库中按顺序完成 `-DryRun` 演练、底标 **LX04** 确认（拒绝 `X08E`）、刷前备份与社区官改 **SP5.5** 刷机。
3. 安装 **主壳 APK** 并授权（建议先加 `-DryRun` 演练）：

```powershell
# 在 lx04-flash 仓库目录下执行：安装主包 io.github.gundamff.lx04onebot
powershell -ExecutionPolicy Bypass -File .\scripts\04-install-app-and-grant.ps1 `
  -ApkPath ..\lx04-onebot\device\android-webview-kiosk\app\build\outputs\apk\debug\app-debug.apk
```

4. 同时通过 ADB 安装 **跨 UID 看护 APK**（`io.github.gundamff.lx04onebot.reopen`），并按需授予悬浮窗权限（便于切后台或主包被强停后一键重开）：

```powershell
adb install -r device\android-webview-kiosk\reopen\build\outputs\apk\debug\reopen-debug.apk
# 可选：为主包与看护包授予悬浮窗（SYSTEM_ALERT_WINDOW）以启用重开胶囊
adb shell appops set io.github.gundamff.lx04onebot SYSTEM_ALERT_WINDOW allow
adb shell appops set io.github.gundamff.lx04onebot.reopen SYSTEM_ALERT_WINDOW allow
```

5. 首次在音箱上点击 **「打开 LX04-OneBot」**（会自动启动看护服务并打开主包），将顶栏地址改为电脑局域网 UI（如 `http://<电脑局域网IP>:8765/orb`）；顶栏按钮可在 `/orb`、`/settings`、`/status` 间切换。
6. 如希望在按 Home 时可选进入本终端，可在系统 Home 选择器中选择 **「LX04-OneBot 桌面」**（保持横屏）。
7. 老 WebView（Chromium 61）下表情角色与额度看板自动走 CSS-only 降级路径（见 `src/lx04_onebot/web/static/webview-compat.js` 与 `aora-fallback.css`），**不代表**唤醒旁路已在 SP5.5 跑通。

## 诚实边界

| 项目 | 状态 |
| :--- | :--- |
| 双模块 Gradle 工程与清单（`:app` + `:reopen`） | 已提供（待本地/CI 构建出包） |
| 实机超薄顶栏 / WebView 61 渲染 / 跨 UID 看护 / 开机自启 | **待 LX04 实机复核** |
| `micolauncher` 同时强停两包或拦截广播 | **无法在应用层绕过**，需桌面图标 / Home 入口手动重进 |
| Goldloli logcat 旁路 | **未验证**（且原项目仅测过原厂 2.42.118） |
| 刷机与安装脚本 | 已拆至独立仓库 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** |
| AstrBot 伴随插件 | 已拆至独立仓库 **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)** |
