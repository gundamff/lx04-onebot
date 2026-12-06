# android-webview-kiosk — 老爱桌面薄 WebView / Kiosk 壳 + 跨 UID 看护模块（待 SP5.5 实机复核）

> [!WARNING]
> **状态：可在装有 Android SDK 的机器上构建双 APK，保活 / 跨 UID 看护 / 旁路行为仍需在真实 LX04 / 社区官改 SP5.5 上实机核验。**
> 本目录**不包含**预编译 APK 或 `gradle-wrapper.jar`（仓库禁止提交 `*.apk` 与 wrapper jar）。

## 模块组成（双包 / 独立 UID）

| Gradle 模块 | `applicationId` | 应用图标名称 | 职责 |
| :--- | :--- | :--- | :--- |
| `:app` | `io.github.gundamff.lx04onebot` | **老爱桌面**（`MAIN+LAUNCHER`）<br>（`.HomeLauncherAlias` 默认 `enabled="false"`，不抢默认桌面） | 后台服务与对外主动播报入口：`KioskKeepAliveService` 内置纯 Java 轻量局域网 HTTP 服务（默认端口 **`8876`**，不占用 PhoneBox `:8765` 与主机 `:8875`），供 AstrBot / DSH 酒馆等任意后端直接调用主动播报并拉起 `laoai-orb`；保留 `ACTION_PLAY_TTS` / `ACTION_RETURN_TO_ORB` 作为内部/兼容路径，后台 `STREAM_ALARM` 播报 TTS 并配合 `LocalAudioGate`（不屏蔽官方闹钟/提醒）；4 寸屏侧已隐藏左下角设置按钮，正式配置统一在电脑端 `http://<电脑IP>:8875/phonebox/settings` 完成；`stopWithTask=false` 前台保活通知并向 `:reopen` 发送含 `focused` 状态的心跳。**不设默认 HOME、不装 Nabu、不改 app-op，不在 Java 内重做 OneBot / TTS / 唤醒 / ASR。** |
| `:reopen` | `io.github.gundamff.lx04onebot.reopen` | **老爱桌面·看护**（`MAIN+LAUNCHER`） | **独立 UID 看护与稳定返回入口**：开机自启（`BOOT_COMPLETED`）+ 周期检测主包 `ApplicationInfo.FLAG_STOPPED`、心跳超时与前后台焦点状态；主包切回 MicoLauncher 或被遮挡时持续保留并每 4 秒校验重绘跨 UID 悬浮胶囊 **「打开老爱桌面」**（仅在主包前台获焦时隐藏）；主包被强停时按冷却间隔尝试拉起主包 `MainActivity`。 |

> 关于 MicoLauncher 第二页精选网格白名单风险、SP5.5 第三方应用落位（英语绘本 / 开发工具→第三方应用）以及 X1 ADB 排查命令，请详见 **[MICOLAUNCHER-ENTRY.md](MICOLAUNCHER-ENTRY.md)**。

## 对外主动播报 HTTP 接口（主契约 · 端口 `8876`）

> **架构原则**：对外主动播报与拉起老爱页面（`laoai-orb`）的**公开协议定义在音箱 APK**（`io.github.gundamff.lx04onebot` / **老爱桌面**）上。AstrBot、DSH 酒馆及任何局域网后端**直接调用音箱 APK**；主机 `lx04-onebot`（`:8875`）仅在幕后提供内部协助（TTS 合成、PhoneBox 切页/推送），对调用方透明。

### 地址与端口

- **监听地址**：`http://<音箱局域网IP>:8876`（例如 `http://192.168.31.80:8876`），绑定 `0.0.0.0`，随 `KioskKeepAliveService` 前台服务常驻、开机自启（`BootReceiver`）。
- **端口护栏**：默认 **`8876`**，强制拒绝占用 PhoneBox 端口 `8765` 与本仓主机端口 `8875`；需要自定义端口或预设主机协助地址时，可通过 ADB 内部 Intent 配置：

```powershell
# 可选：自定义 APK 监听端口（避开 8765 / 8875）与主机协助地址
adb shell am start-foreground-service `
  -a io.github.gundamff.lx04onebot.ACTION_CONFIGURE_API `
  -n io.github.gundamff.lx04onebot/.KioskKeepAliveService `
  --ei api_http_port 8876 `
  --es start_url "http://192.168.31.161:8875/orb"
```

### 端点契约

| 方法与路径 | 说明 |
| :--- | :--- |
| `GET /v1/health` | 健康检查与当前状态（`app`、`package`、`port`、`host_origin`、`speaking`、`orb_state`、`keep_orb`、`audio_muted`）。 |
| `POST /v1/show-orb` | 立刻拉起并保持 PhoneBox `laoai-orb`（custom-html-only，`idleSec>=120`，`minDwellSec=0`，`switchCountdownSec=0`，`home=home`），取消过早回主页。 |
| `POST /v1/speak` | 主动播报语音并拉起/保持 `laoai-orb`：支持纯文本 `text`（自动回呼主机现有 MiMo/茉莉 TTS 合成，不改默认音色）或已合成 `audio_url`，播前执行 `LocalAudioGate.restore` 确保 `STREAM_ALARM` 可听，播完恢复空闲策略（不屏蔽官方闹钟/提醒）。 |
| `POST /v1/stop` | 停止当前主动播报，释放 `keep_orb` 并通知 `tts-done`。 |

#### 1) `GET /v1/health`

```bash
curl -s http://192.168.31.80:8876/v1/health
```

响应示例：

```json
{
  "ok": true,
  "app": "老爱桌面",
  "package": "io.github.gundamff.lx04onebot",
  "version": "0.1.0-unverified",
  "api_version": "v1",
  "port": 8876,
  "host_origin": "http://192.168.31.161:8875",
  "speaking": false,
  "orb_state": "idle",
  "keep_orb": false,
  "audio_muted": false,
  "phonebox_installed": true,
  "endpoints": [
    "GET /v1/health",
    "POST /v1/show-orb",
    "POST /v1/speak",
    "POST /v1/stop"
  ]
}
```

#### 2) `POST /v1/show-orb`

请求体字段（全部可选，`{}` 即生效）：

- `state`: `"thinking"`（默认）\| `"speaking"` \| `"listening"` \| `"idle"` \| `"error"`
- `subtitle` / `reply_text`: 表情球下方提示文案
- `user_text`: 顶部来源/标签行（可选）
- `thinking_detail`: 思考态副标题（可选）
- `keep_orb`: 布尔，默认 `true`（取消 `returnTimer`，防止过早跳回 `home`）
- `source`: 来源标识，默认 `"proactive"`

```bash
curl -s -X POST http://192.168.31.80:8876/v1/show-orb \
  -H "Content-Type: application/json" \
  -d '{"state":"thinking","user_text":"定时提醒","subtitle":"正在准备下午三点提醒…","keep_orb":true}'
```

#### 3) `POST /v1/speak`

请求体字段（`text` 与 `audio_url` 至少提供其一）：

- `text`: 要朗读的文本（若未传 `audio_url`，APK 自动回呼主机现有 MiMo/默认 TTS 合成，不改默认音色）
- `audio_url`: 可选，已合成音频的 HTTP URL（`http(s)://...` 或主机相对路径 `/api/audio/...`），APK 直接走现有 `STREAM_ALARM` 路径播报
- `reply_text` / `subtitle`: 可选，推到表情球下方字幕（默认回退为 `text`）
- `user_text`: 可选，推到表情球上方来源/提示行
- `keep_orb`: 布尔，默认 `true`（立刻拉起并保持 `laoai-orb` 至播报结束；设为 `false` 时仅后台播音不切页）
- `state`: 可选，`"thinking"` \| `"speaking"`（合成期间默认保持 `thinking/synthesizing`，音频就绪切 `speaking`，避免提前触发回主页）
- `source`: 可选，来源标识（如 `"astrbot"`、`"dsh"`、`"reminder"`，默认 `"proactive"`）

**AstrBot / 定时提醒调用示例（纯文本，走主机现有 MiMo 茉莉 TTS）：**

```bash
curl -s -X POST http://192.168.31.80:8876/v1/speak \
  -H "Content-Type: application/json" \
  -d '{
    "text": "下午三点了，记得起身喝口水休息一下。",
    "user_text": "AstrBot 提醒",
    "reply_text": "下午三点了，记得起身喝口水休息一下。",
    "keep_orb": true,
    "source": "astrbot"
  }'
```

**DSH 酒馆 / 外部后端调用示例（直接传已合成 `audio_url`）：**

```bash
curl -s -X POST http://192.168.31.80:8876/v1/speak \
  -H "Content-Type: application/json" \
  -d '{
    "audio_url": "http://192.168.31.161:8875/api/audio/dsh_welcome.wav",
    "reply_text": "欢迎回到酒馆，今晚想聊点什么？",
    "user_text": "DSH 酒馆",
    "keep_orb": true,
    "state": "speaking",
    "source": "dsh"
  }'
```

响应示例：

```json
{
  "ok": true,
  "action": "speak",
  "seq": 1,
  "orb_state": "speaking",
  "keep_orb": true,
  "phonebox_goto": true,
  "phonebox_push": true,
  "fallback_activity": false,
  "audio_url": "http://192.168.31.161:8875/api/audio/tts_mimo_1796525963640_dd9924dc27.wav",
  "audio_duration_ms": 3400,
  "tts_provider": "mimo_tts",
  "tts_synthesized": true,
  "stream": "STREAM_ALARM",
  "playback_started": true,
  "reply_text": "下午三点了，记得起身喝口水休息一下。",
  "user_text": "AstrBot 提醒",
  "host_origin": "http://192.168.31.161:8875"
}
```

仓库同时提供了一个极薄的 Python 客户端（仍直接请求音箱 APK `:8876`）：

```bash
python -m lx04_onebot.speaker_client --speaker http://192.168.31.80:8876 health
python -m lx04_onebot.speaker_client --speaker http://192.168.31.80:8876 show-orb --state thinking --subtitle "准备播报"
python -m lx04_onebot.speaker_client --speaker http://192.168.31.80:8876 speak "下午三点了，记得喝水。" --user-text "定时提醒"
```

### 与主机协助（`:8875`）及音频策略的关系

- **透明回呼**：APK 收到 `/v1/show-orb` 或 `/v1/speak` 后，按已保存的 `ui_url`（若仍为 `127.0.0.1` 且不可达，则自动回退到请求来源 PC 的局域网 IP `:8875`）回呼主机内部端点 `POST /api/internal/apk/orb`（PhoneBox `goto` + `push` + 校验 `minDwellSec=0 / switchCountdownSec=0 / idleSec>=120` 且保持 custom-html-only）与 `POST /api/internal/apk/tts`（复用主机 MiMo/茉莉等默认 TTS，不修改默认音色）。这两个内部端点**仅供 APK 回呼，不是对外主契约**。
- **PhoneBox 不可达降级**：若 PhoneBox Agent 离线或未安装，APK 在 `keep_orb=true` 时自动降级拉起 `MainActivity` 表情球页并走 `STREAM_ALARM` 播报，不影响调用方契约。
- **官方闹钟/提醒兼容（保留 `aeed8ba` 策略）**：主动播报前强制 `LocalAudioGate.restore` 解除静音、绝不将 `com.xiaomi.micolauncher PLAY_AUDIO` 置为 `ignore`，播报结束后恢复空闲策略；与入站 Path B 共享同一套 `Lx04WakeSpeech` 守卫，避免提前回主页或屏蔽官方闹钟。
- **保留兼容 Intent**：原有内部 `ACTION_PLAY_TTS` / `ACTION_RETURN_TO_ORB` 完整保留。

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

1. 电脑端启动 `python -m lx04_onebot --serve --host 0.0.0.0 --port 8875`（避开 PhoneBox 电脑管理页占用的 `:8765`），记下电脑局域网 IP，例如 `http://192.168.x.x:8875/phonebox/orb`。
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
   - 若首次连接失败，点击错误页 **「更改服务地址」**填写电脑局域网地址（如 `http://<电脑局域网IP>:8875/orb`）；
   - 音箱 4 寸屏不再提供正式配置录入；正式配置（两个正交下拉：对话模式 × 唤醒来源、PhoneBox 页面一键注册）请统一在电脑浏览器打开 `http://127.0.0.1:8875/phonebox/settings` 完成。
6. 待机与降级路径（阶段 A WebView 138 → 阶段 B 用户态装官方 PhoneBox APK → 阶段 C PhoneBox 页面化）：
   - **主路线（PhoneBox 页面）**：在电脑管理页或 `python scripts/phonebox_sync.py --install` 将表情球注册为官方 PhoneBox 的 `laoai-orb` 页面；唤醒切页、后台 `KioskKeepAliveService` 播报 TTS、播完走 PhoneBox 空闲/公开 API 自动回主页；
   - **过渡兼容路径（覆盖层壳）**：`startPhoneBoxStandby` + `returnToOrb`（`ACTION_RETURN_TO_ORB`）仅保留用于 PhoneBox Agent 不可达时的降级兼容，不再作为长期覆盖层方案；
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
