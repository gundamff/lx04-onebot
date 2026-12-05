# android-webview-kiosk — 老爱桌面薄 WebView / Kiosk 壳 + 跨 UID 看护模块（待 SP5.5 实机复核）

> [!WARNING]
> **状态：可在装有 Android SDK 的机器上构建双 APK，保活 / 跨 UID 看护 / 旁路行为仍需在真实 LX04 / 社区官改 SP5.5 上实机核验。**
> 本目录**不包含**预编译 APK 或 `gradle-wrapper.jar`（仓库禁止提交 `*.apk` 与 wrapper jar）。

## 模块组成（双包 / 独立 UID）

| Gradle 模块 | `applicationId` | 应用图标名称 | 职责 |
| :--- | :--- | :--- | :--- |
| `:app` | `io.github.gundamff.lx04onebot` | **老爱桌面**（`MAIN+LAUNCHER`）<br>（`.HomeLauncherAlias` 默认 `enabled="false"`，不抢默认桌面） | 800×480 横屏**全屏**薄 WebView 壳（隐藏常驻顶栏与地址栏，左下角微缩按钮切换 `/settings`；通过 `window.Lx04KioskShell` 桥接支持在 Web `/settings` 中配置电脑服务地址、显示名以及官方 PhoneBox `package`/`activity` 与待机开关）；WebView 138 + 已装官方 PhoneBox APK 时，待机态经 `startPhoneBoxStandby` 以用户态 `Intent` 拉起 PhoneBox（未装或 WV 未达标自动降级自家卡片待机），语音唤醒/返回入口经 `returnToOrb`（或 `ACTION_RETURN_TO_ORB`）回 Aora/黑白表情球；`stopWithTask=false` 前台保活通知与辅助悬浮入口 **「老爱桌面」**；向 `:reopen` 发送含 `focused` 状态的心跳。**不设默认 HOME、不装 Nabu、不改 app-op，不在 Java 内重做 OneBot / TTS / 唤醒 / ASR。** |
| `:reopen` | `io.github.gundamff.lx04onebot.reopen` | **老爱桌面·看护**（`MAIN+LAUNCHER`） | **独立 UID 看护与稳定返回入口**：开机自启（`BOOT_COMPLETED`）+ 周期检测主包 `ApplicationInfo.FLAG_STOPPED`、心跳超时与前后台焦点状态；主包切回 MicoLauncher 或被遮挡时持续保留并每 4 秒校验重绘跨 UID 悬浮胶囊 **「打开老爱桌面」**（仅在主包前台获焦时隐藏）；主包被强停时按冷却间隔尝试拉起主包 `MainActivity`。 |

> 关于 MicoLauncher 第二页精选网格白名单风险、SP5.5 第三方应用落位（英语绘本 / 开发工具→第三方应用）以及 X1 ADB 排查命令，请详见 **[MICOLAUNCHER-ENTRY.md](MICOLAUNCHER-ENTRY.md)**。

## 关于 `micolauncher` 强停与切后台重进的诚实边界

- **客观事实**：当 `com.xiaomi.micolauncher` 对主包 `io.github.gundamff.lx04onebot` 执行 **Force stop** 时，Android 会终止该 UID 的全部进程、前台 Service（`START_STICKY` 无法自救）、同 UID 悬浮窗以及同 UID 闹钟，并将该包标记为 `FLAG_STOPPED`。**本项目不宣称能在同包内阻止系统强停。**
- **分层缓解措施**：
  1. **日常切回 MicoLauncher / 喊完小爱后回到桌面（未强停）**：主包不 `finish()`，并立即汇报 `focused=false`；`:reopen` 保持跨 UID **「打开老爱桌面」** 悬浮胶囊，`:app` 保持辅助 **「老爱桌面」** 气泡，二者均每 4 秒校验 `WindowManager` 附着并在被撕掉时自动重建。
  2. **仅主包被 `micolauncher` 强停**：独立 UID 的 `:reopen` 包（`io.github.gundamff.lx04onebot.reopen`）不受主包强停波及，保留 **「打开老爱桌面」** 悬浮胶囊并按冷却间隔尝试自动拉起主包 `MainActivity`。
  3. **仍无法自动恢复的边界**：如果 `micolauncher` 或系统清理策略**同时强停了 `:reopen` 包**，或 ROM 拦截了三方 `BOOT_COMPLETED` / 后台 `startActivity`，则两包均无法自动拉起，需由用户从应用列表（如 SP5.5「英语绘本 / 第三方应用」）重新点击 **「老爱桌面」**（或 **「老爱桌面·看护」**）。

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
# 在 lx04-flash 仓库目录下执行：安装主包 io.github.gundamff.lx04onebot（老爱桌面）
powershell -ExecutionPolicy Bypass -File .\scripts\04-install-app-and-grant.ps1 `
  -ApkPath ..\lx04-onebot\device\android-webview-kiosk\app\build\outputs\apk\debug\app-debug.apk
```

4. 同时通过 ADB 安装 **跨 UID 看护 APK**（`io.github.gundamff.lx04onebot.reopen`，**老爱桌面·看护**），并授予双包悬浮窗权限（启用稳定返回悬浮胶囊）：

```powershell
adb install -r device\android-webview-kiosk\reopen\build\outputs\apk\debug\reopen-debug.apk
adb shell appops set io.github.gundamff.lx04onebot SYSTEM_ALERT_WINDOW allow
adb shell appops set io.github.gundamff.lx04onebot.reopen SYSTEM_ALERT_WINDOW allow
```

5. 首次打开 **「老爱桌面·看护」** 一次以激活看护服务（会自动拉起 **「老爱桌面」**），或直接打开 **「老爱桌面」**。
   - 若首次连接失败，点击错误页 **「更改服务地址」**填写电脑局域网地址（如 `http://<电脑局域网IP>:8765/orb`）；
   - 连上后，可在 **设置 (`/settings`)** 中修改并保存 **电脑服务地址**、**显示名**（默认 **老爱桌面**）以及 **官方 PhoneBox 包名/Activity 与待机开关**（默认实机包名 `net.oxog.phonebox.deskpanel`，支持改为 `com.ersinkoc.phonebox` 等其他构建包名，写入 APK `SharedPreferences`）。
6. 待机与降级路径（阶段 A WebView 138 → 阶段 B 用户态装官方 PhoneBox APK → 阶段 C 壳切换）：
   - **WebView 138 + 已装官方 PhoneBox APK**：待机态通过 `startPhoneBoxStandby` 以用户态 `Intent` 拉起官方 PhoneBox 卡片（**最终额度卡走 PhoneBox**），语音唤醒或点按悬浮入口通过 `returnToOrb`（`ACTION_RETURN_TO_ORB`）回到 Aora / 黑白表情球；
   - **WebView 未达标（如 Chromium 61）或未装 PhoneBox APK**：自动降级为本机卡片待机（`#standbyHome`）与 CSS 降级表情球，**不代表**唤醒旁路已在 SP5.5 跑通。
   - 严守红线：**不设默认 HOME**、**不装 Nabu**、**不改 app-op**、**不整仓合并 PhoneBox 源码或提交 APK**。

## 诚实边界

| 项目 | 状态 |
| :--- | :--- |
| 双模块 Gradle 工程与清单（`:app` + `:reopen`） | 已提供（待本地/CI 构建出包） |
| 实机全屏壳 / WebView 61 渲染 / 悬浮自愈 / 跨 UID 看护 / 开机自启 | **待 LX04 实机复核** |
| MicoLauncher 第二页精选网格是否自动显示三方图标 | **不可保证**（见 [MICOLAUNCHER-ENTRY.md](MICOLAUNCHER-ENTRY.md)） |
| `micolauncher` 同时强停两包或拦截广播 | **无法在应用层绕过**，需从应用列表手动重进 |
| Goldloli logcat 旁路 | **未验证**（且原项目仅测过原厂 2.42.118） |
| 刷机与安装脚本 | 已拆至独立仓库 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** |
| AstrBot 伴随插件 | 已拆至独立仓库 **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)** |
