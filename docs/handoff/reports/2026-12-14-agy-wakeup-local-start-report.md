# 轮次对话 / 实时对话 唤醒本地化与并行启动改造报告

- 基准提交：`4ee952d`
- 本次提交：`ee7fed6` (`ee7fed6b9b18e7672d7044f678ecc3c1a979775f`)
- 远端推送：已推送到 `origin/main`（`4ee952d..ee7fed6 main -> main`，非 force push）
- 说明：本文档不含任何 API key / access key / token 等密钥。

---

## 1. 两条唤醒链路整理（改前 vs 改后，标明每步在 PC 还是音箱）

### 1.1 实时对话链路（`realtime_voice` + `doubao_seeduplex`）

#### 改前（以 17:57 实测链路为基准）
| 阶段 | 步骤 | 执行端 | 说明与耗时瓶颈 |
|---|---|---|---|
| 唤醒检测 | 官方 `VpmService` 本地唤醒 (`from(0)=VPM`) → 多设备仲裁胜出 (`from(1)=MDSPPECH WAKEUP_NORMAL`) | 音箱 | 本地唤醒与仲裁胜出相差约 `0.5s` |
| 日志捕获 | `adb logcat` 拉取 `MDSPPECH WAKEUP_NORMAL` 到 `scripts/device_wake_bridge.py` | **电脑** | 经 USB/ADB 回传 |
| 压制与切页 | `on_arbitration_won` **同步**执行 `_suppress_competing_playback`（ADB）→ **同步**执行 `show_orb()`（HTTP `:8875` + PhoneBox `:8765` + ADB 置前） | **电脑 → 音箱** | **串行阻塞**：切页未返回前不启动豆包 |
| 拉起参数 | `show_orb` 返回后，向主机取 `/api/realtime/device/duplex-bootstrap`（虽有预取，但仍要等 `show_orb` 返回后才发 arm） | **电脑** | 经 PC 组装密钥/音色/提示词 |
| 下发启动 | 经 `adb forward 18876->8876` `POST /v1/realtime-duplex/start` 通知音箱 | **电脑 → 音箱** | 17:57 实测从仲裁胜出到音箱收到 arm 约 `1.51s` |
| 豆包建连与通话 | 音箱 `DoubaoSeeduplexNativeSession` 连豆包 WS → `session.created` → `setMode(3)` + `AudioRecord` + `AudioTrack` 全双工通话 | 音箱 | 音频上下行已不经电脑 |
| 结束 | 会话结束 / 静音超时 / UI 停止 → 桥轮询到停止后 `hangup_to_standby` 切回主页 | 音箱 + **电脑** | 结束切回主页强依赖桥轮询 |

#### 改后（音箱本地唤醒 + 配置持久化 + UI 与豆包严格并行）
| 阶段 | 步骤 | 执行端 | 说明 |
|---|---|---|---|
| 配置同步（平时/启动/改设置时） | PC `PreviewRuntime.build_device_sync_config` → `device_wake_bridge.sync_config_to_device`（或直连 `:8876`）→ `POST /v1/config/sync` 写入音箱 `MODE_PRIVATE` SharedPreferences（`allowBackup=false`） | **电脑 → 音箱** | 电脑仅负责同步配置（模式、策略、豆包参数、PhoneBox 页 ID、host origin） |
| 唤醒检测 | 音箱 `LocalWakeWatcher` 直接监听本机 `logcat`（需 `READ_LOGS`）；默认 `wake_trigger_policy="arbitration_won"` 等 `MDSPPECH WAKEUP_NORMAL`（多设备安全）；单机可显式配置 `"local_vpm_single_device"` 在 `from(0)=VPM` 抢跑并在 `WAKEUP_CANCEL` / `msg=5009` 立即中止回退 | **音箱** | **无需经过 PC** |
| **并行启动 A（语音）** | 音箱 `localVoiceExecutor` 直接读取本地持久化配置，立刻调 `WakeSpeechHelper.armRealtimeNativeDuplex` → `DoubaoSeeduplexNativeSession` 直连豆包 WS | **音箱** | **不经电脑、不等待切页**，直接省去原先约 `1.5s` 的 PC 串行交接 |
| **并行启动 B（UI 切页）** | 音箱 `localUiExecutor` 与语音线程**完全并行**执行：亮屏 + 拉起 PhoneBox 置前 + 直连 PhoneBox Agent `/api/goto/<orb_or_pet>?countdown=0` & 推送状态（直连失败回退 host `/api/internal/apk/orb`）；实时画面保持表情球/桌宠，**不恢复不透明蓝色遮罩** | **音箱**（发 HTTP 至 PhoneBox Agent） | UI 慢不会拖慢豆包建连，豆包建连也不会阻塞切页 |
| 桥侧协调与遥测 | 音箱建连后异步发 `POST /api/realtime/device/telemetry`（含 `local_initiated=true`），主机自动挂载只读遥测会话刷新字幕/表情球状态；桥看到 `DUPLEX_TL` 后记录 `handoff_delegated_local`，跳过重复 `show_orb`/`duplex-bootstrap`/`arm`，仅在后台保底 `appops`/`media_session` 压制；若降级回桥驱动（如 `local_loopback`/`gemini_live` 或未授 `READ_LOGS`），桥侧 `show_orb` 与 `start_realtime_handoff_session` 亦已改为**并行** | 音箱 + 电脑（旁路/降级） | 保持可回滚（环境变量 `LX04_DEVICE_LOCAL_WAKE=0` 可一键回退桥接驱动） |
| 结束 | 音箱 `onLocalRealtimeSessionEnded` 主动切回 PhoneBox 主页（`phonebox_home_page`），并上报 `ended=true`；若用户点电脑页「停止」，主机可通过桥控制口或记住的音箱 LAN IP 调 `:8876/v1/realtime-duplex/stop` | **音箱**（主控）+ 电脑（可选停止入口） | 闹钟触发时音箱本地立即停 duplex 并释放 AudioGate，30s 内不抢占官方闹钟 |

---

### 1.2 轮次对话链路（`onebot`；Path B `official_intercept` / Path A `audiorecord`）

#### 改前
| 阶段 | 步骤 | 执行端 | 说明 |
|---|---|---|---|
| 唤醒检测 | 官方 `MDSPPECH WAKEUP_NORMAL` → `adb logcat` → PC 桥 `on_arbitration_won` | 音箱 → **电脑** | 唤醒判断经 PC |
| 静音门控与切页 | PC 桥设 `appops` / `mute_guard` / `LocalAudioGate` 定时器，再调 `show_orb()` 切 PhoneBox 页与 `KEYCODE_WAKEUP` | **电脑 → 音箱** | 串行且 ADB 唤醒屏幕阻塞 |
| 识别与问答 | Path B：官方 ASR 终稿 `MSG_ASR_FINAL_RESULT` → PC 桥 `handle_query` → 路由/过渡语 → `:8875/api/chat` → OneBot/AstrBot/DSH/Hermes → PC TTS 合成 WAV | 音箱（ASR）→ **电脑（问答+TTS）** | 后端 Agent 与 TTS 在电脑 |
| 播报与结束 | PC 下发音频 URL 到音箱 `STREAM_ALARM` 播报 → 播完 `tts_play completed` → PC 桥切回 PhoneBox 主页并恢复音频门控 | **电脑 → 音箱** | 播报在音箱，状态回收在 PC |

#### 改后
| 阶段 | 步骤 | 执行端 | 说明 |
|---|---|---|---|
| 配置同步 | PC 同步 `conversation_mode="onebot"`、`asr_mode`、`wake_ack_mode`、`phonebox_orb_page` 等到音箱本地 | **电脑 → 音箱** | 启动及改设置时同步 |
| 唤醒检测 | 音箱 `LocalWakeWatcher` + `LocalWakeStateMachine` 本机识别 `MDSPPECH WAKEUP_NORMAL`（同样遵守 30s 官方闹钟优先窗口） | **音箱** | **已本地化** |
| **并行启动（UI + 本地音频预处理）** | 音箱 `localUiExecutor` 与 `localVoiceExecutor` **并行**：立刻亮屏 + PhoneBox 置前 + 切表情球/桌宠页；同时本地按 `wake_ack_mode` 预处理 `LocalAudioGate`（`suppress` 立即静音 / `allow_short` 放行短「我在」并在 `ASR_FINAL` 到达或宽限结束时静音，收到本机 TTS 播放/恢复指令时自动取消待触发静音） | **音箱** | 桥侧看到 `local_wake_detected` 后委托跳过重复 `show_orb` 切页（避免双切页闪烁），仍维护跨包 `appops PLAY_AUDIO`（非 root APK 无法设 `micolauncher` 的 `appops`） |
| 识别文本与后端问答 | Path B：`MSG_ASR_FINAL_RESULT` 仍由 PC 桥捕获 → `handle_query` → 过渡语/路由 → `:8875/api/chat` → OneBot/Agent → PC 合成 TTS | **电脑（必须保留）** | Agent 后端与 TTS 仍在 PC，**未假装去掉电脑** |
| 播报与结束 | 音箱 `STREAM_ALARM` 播报（播报时自动取消音箱本地待触发 `wake_ack` 静音）→ 播完后切回主页并释放门控 | 音箱 + **电脑** | 闹钟优先逻辑保持不变 |

---

## 2. 代码改动要点与文件列表（共 20 个源码/配置/测试文件）

### Android 音箱 APK（`device/android-webview-kiosk/app/src/main/java/io/github/gundamff/lx04onebot/`）
- 新增 `LocalWakeParser.java`（纯 Java）：解析 `MDSPPECH WAKEUP_NORMAL`、`from(0)=VPM WAKEUP_NORMAL`、`WAKEUP_CANCEL` / `msg=5009`、`ScrollTextActivity`、`MSG_ASR_FINAL_RESULT` 及与桥一致的官方闹钟正则+白名单防误判（排除 `storeAlerts`/`refreshToken` 等）。
- 新增 `LocalWakeStateMachine.java`（纯 Java）：统一管理实时/轮次本地唤醒状态机、单调时钟、单飞防抖（1800ms/1200ms）、30s 官方闹钟保护、多设备安全默认（`arbitration_won`）与单机可选快唤醒（`local_vpm_single_device` + 仲裁失败立即中止）、并行分发语音与 UI 动作、轮次 `allow_short` 宽限静音与取消。
- 新增 `DeviceConfigStore.java`：`MODE_PRIVATE` SharedPreferences 持久化同步配置与单调 `wake_epoch` 水位，按 `persist.mi.aivs.ip` 推断 `minSettleMs`（`127.0.0.1` 用 350ms，否则 1600ms）。
- 新增 `LocalWakeWatcher.java`：轻量后台守护进程运行 `/system/bin/logcat -b main -v threadtime -T 1 ... *:S`（`ProcessBuilder` 参数数组，无 shell/管道），检查 `READ_LOGS` 权限、跳过首条缓冲历史行、退避自恢复。
- 修改 `SpeakerApiContract.java`：新增 `/v1/config/sync`、`/v1/config`、`SyncedDeviceConfig`（含严格无密钥 `toPublicStatusMap`、`toDuplexStartBody` 附带 `local_initiated=true`、私有持久化序列化）。
- 修改 `SpeakerHttpServer.java`：新增 `ConfigControl` 接口及 `POST /v1/config/sync`、`GET /v1/config`（不打印请求体或密钥，保持零 `import android.*`）。
- 修改 `HostAssistClient.java`：新增音箱直连 PhoneBox Agent 切页与推状态方法（`tryDirectPhoneBoxGoto`、`tryDirectPhoneBoxPushOrb`、`assistHostPhoneBoxGoto`）。
- 修改 `ProactiveSpeakCoordinator.java`：`/v1/health` 暴露新增端点（不改动 `DeviceBridge` 接口签名）。
- 修改 `DoubaoSeeduplexNativeSession.java`：支持 `local_initiated` 标记，写入 `DUPLEX_TL duplex_start` 及遥测上报，保留原 3 参 `postTelemetry(telemetryOrigin, epoch, true)` 契约。
- 修改 `WakeSpeechHelper.java`：新增带 `onEndedExtra` 回调的 5 参 `armRealtimeNativeDuplex` 重载（保留原 4 参兼容）。
- 修改 `KioskKeepAliveService.java`：装配 `DeviceConfigStore` + `LocalWakeStateMachine` + `LocalWakeWatcher`；拆分独立的 `localVoiceExecutor` 与 `localUiExecutor` 实现语音与切页真正并行；接入 `ConfigControl`；收到 `ACTION_PLAY_TTS`/`ACTION_AUDIO_RESTORE` 等时取消待触发宽限静音；补全 `DUPLEX_TL` 诊断日志（`config_synced`、`local_wake_detected`、`local_realtime_launch`、`local_realtime_start_failed`、`local_ui_switch_start/done`、`local_session_end_standby`、`local_official_alarm_detected`、`local_wake_cancelled_by_arbitration`）。

### PC 主机与配置同步（`src/lx04_onebot/`、`config/`）
- 修改 `src/lx04_onebot/config.py`、`config/config.example.toml`：新增 `[pipeline].wake_trigger_policy`（默认 `"arbitration_won"`，可选 `"local_vpm_single_device"`），含校验、TOML 读写与基础设置导出。
- 修改 `src/lx04_onebot/speaker_client.py`：新增 `sync_config()` 与 `config_status()`。
- 修改 `src/lx04_onebot/wake_bridge_control.py`：新增 `request_wake_bridge_sync_config()`（`POST /v1/sync-config`）。
- 修改 `src/lx04_onebot/web/runtime.py`、`src/lx04_onebot/web/server.py`：
  - 新增 `build_device_sync_config()`、`push_device_config_sync()`、`/api/device/sync-config`、`/api/device/push-config`；自动将 `127.0.0.1:8765` 的 PhoneBox URL 改写为音箱可达的主机局域网 IP；设置更新/重置/PhoneBox 变更时自动触发后台配置同步；诊断日志 `host_realtime_tl` 严禁输出密钥或提示词全文。
  - `ingest_device_native_telemetry()` 记录音箱来访 LAN IP，并在收到 `local_initiated=true` 时自动挂载只读 `device_native` 遥测会话（未带该标记时仍按原契约丢弃）。
  - `stop_active_turn()` 在桥不可达时回退通过记住的音箱 LAN IP 停止 `:8876/v1/realtime-duplex/stop`。
  - `assist_apk_orb()` 缓存 `ensure_instant_switch`，减少重复 `GET /api/settings`。

### 唤醒桥与脚本（`scripts/`）
- 修改 `scripts/device_wake_bridge.py`：
  - `_base_takeover_ops_cmd()` 增加 `pm grant io.github.gundamff.lx04onebot android.permission.READ_LOGS`。
  - 新增 `sync_config_to_device()`（启动时、控制口 `POST /v1/sync-config` 时、`force_stop` 恢复后自动推送配置，日志严格脱敏）。
  - 解析音箱 `DUPLEX_TL` 本地唤醒与本地 duplex 生命周期事件，按音箱真实 `epoch` 同步状态。
  - `on_arbitration_won()`：实时/轮次模式下若音箱已本地接管，则直接委托跳过重复切页与二次拉豆包；桥驱动降级模式下将 `show_orb` 与 `start_realtime_handoff_session` 改为严格并行，消除重复 `_suppress_competing_playback` 与并发重复 `goto_page` 竞态，并将 `KEYCODE_WAKEUP`/`dismiss-keyguard` 移至后台非阻塞线程。
- 修改 `scripts/mode3-realtime-enable.ps1`：启用时自动授予 `READ_LOGS`。

### 测试（`tests/`）
- 新增 `tests/test_local_wake_and_parallel_start.py`：包含 2 个桌面 `javac`/`java` 实编运行真 APK 纯 Java 类的集成测试（真 TCP `/v1/config/sync` 密钥隔离测试 + `LocalWakeParser`/`LocalWakeStateMachine` 并行启动/多设备安全/VPM 取消/闹钟保护/轮次宽限静音测试）、Android 源码不变量检查、配置/Host/Bridge 全链路 Python 测试（共 10 个用例）。

---

## 3. 测试与编译结果

1. **新增测试套件**：`.\.venv\Scripts\pytest.exe tests\test_local_wake_and_parallel_start.py -v`
   - **10 passed in 9.19s**（含实编运行的真 Java 单元测试）。
2. **全量相关回归测试**（25 个测试文件）：
   - 命令：`.\.venv\Scripts\python.exe -m pytest tests\test_local_wake_and_parallel_start.py tests\test_mode3_wake_handoff.py ... tests\test_apk_proactive_speak.py -k "not test_speaker_client_url_normalization_and_apk_packaging_invariants" -q`
   - **182 passed, 1 deselected in 49.90s**。
   - 备注：被跳过的 `test_apk_proactive_speak.py::test_speaker_client_url_normalization_and_apk_packaging_invariants`（第 936 行断言 `app/build.gradle` 无 `implementation`）为基准 HEAD `4ee952d` 上已存在的历史失败（系早期提交 `96c3e22` 引入 `okhttp:4.12.0` 所致，本次未修改 `app/build.gradle`）。
3. **Android Debug APK 编译**：
   - 命令：`cd device\android-webview-kiosk; .\gradlew.bat :app:assembleDebug --no-daemon`
   - 结果：**BUILD SUCCESSFUL in 23s**
   - 单位机产出参考 SHA256：`D75A2E7CB0E260508DDBC18F22AF5880A00D6804F19349B5FAAC57CBEE49CFAE`（注意：与家里 X1 的 debug keystore 签名不同，不可直接 `adb install -r` 到音箱，必须在 X1 重编后再安装）。

---

## 4. 部署到家里 X1 Path B 与音箱状态（如实说明）

- **当前机器环境**：本会话运行在单位机 `zhangpeng-work`，本机不存在 `D:\gits\lx04-onebot-path-b`，`adb devices` 无已连接音箱，未配置 SSH/Tailscale 到家里 X1。
- **未执行部署与装包**：按约束不伪造结果、不探测未知主机，**本次尚未复制到 X1 Path B、尚未在 X1 重建并安装 APK、尚未在实机上检查 `HOME` 与 `persist.mi.aivs.ip`**。
- **在家里 X1 上执行部署的精确安全步骤**（禁止 `git reset/checkout` 覆盖 Path B；按文件复制并核对哈希；在 X1 重编 debug APK 再 `adb install -r`）：

```powershell
# 1. 在 X1 上先将最新代码拉到只读源码目录（例如 D:\gits\lx04-onebot-src）
Set-Location D:\gits\lx04-onebot-src
git pull origin main
git rev-parse HEAD   # 应为 ee7fed6b9b18e7672d7044f678ecc3c1a979775f

# 2. 逐文件复制到 D:\gits\lx04-onebot-path-b 并核对 SHA256（绝不对 Path B 执行 git reset/checkout）
$src = "D:\gits\lx04-onebot-src"
$dst = "D:\gits\lx04-onebot-path-b"
$relFiles = @(
  "config\config.example.toml",
  "src\lx04_onebot\config.py",
  "src\lx04_onebot\speaker_client.py",
  "src\lx04_onebot\wake_bridge_control.py",
  "src\lx04_onebot\web\runtime.py",
  "src\lx04_onebot\web\server.py",
  "scripts\device_wake_bridge.py",
  "scripts\mode3-realtime-enable.ps1",
  "tests\test_local_wake_and_parallel_start.py",
  "device\android-webview-kiosk\app\src\main\java\io\github\gundamff\lx04onebot\DeviceConfigStore.java",
  "device\android-webview-kiosk\app\src\main\java\io\github\gundamff\lx04onebot\DoubaoSeeduplexNativeSession.java",
  "device\android-webview-kiosk\app\src\main\java\io\github\gundamff\lx04onebot\HostAssistClient.java",
  "device\android-webview-kiosk\app\src\main\java\io\github\gundamff\lx04onebot\KioskKeepAliveService.java",
  "device\android-webview-kiosk\app\src\main\java\io\github\gundamff\lx04onebot\LocalWakeParser.java",
  "device\android-webview-kiosk\app\src\main\java\io\github\gundamff\lx04onebot\LocalWakeStateMachine.java",
  "device\android-webview-kiosk\app\src\main\java\io\github\gundamff\lx04onebot\LocalWakeWatcher.java",
  "device\android-webview-kiosk\app\src\main\java\io\github\gundamff\lx04onebot\ProactiveSpeakCoordinator.java",
  "device\android-webview-kiosk\app\src\main\java\io\github\gundamff\lx04onebot\SpeakerApiContract.java",
  "device\android-webview-kiosk\app\src\main\java\io\github\gundamff\lx04onebot\SpeakerHttpServer.java",
  "device\android-webview-kiosk\app\src\main\java\io\github\gundamff\lx04onebot\WakeSpeechHelper.java"
)
foreach ($f in $relFiles) {
  $from = Join-Path $src $f
  $to = Join-Path $dst $f
  New-Item -ItemType Directory -Force -Path (Split-Path $to -Parent) | Out-Null
  Copy-Item -Force $from $to
  $h1 = (Get-FileHash $from -Algorithm SHA256).Hash
  $h2 = (Get-FileHash $to -Algorithm SHA256).Hash
  if ($h1 -ne $h2) { throw "Hash mismatch: $f" }
}
"All 20 files copied and SHA256 matched."

# 3. 在 X1 本地重建 debug APK（使用 X1 的 debug keystore，避免 UPDATE_INCOMPATIBLE，切勿卸载绕过）
Set-Location "$dst\device\android-webview-kiosk"
.\gradlew.bat :app:assembleDebug --no-daemon
$apk = "$dst\device\android-webview-kiosk\app\build\outputs\apk\debug\app-debug.apk"
(Get-FileHash $apk -Algorithm SHA256).Hash

# 4. 覆盖安装、授权 READ_LOGS 并核对音箱上已装 APK 的 SHA256
$serial = "<LX04_SERIAL>"
adb -s $serial install -r $apk
adb -s $serial shell pm grant io.github.gundamff.lx04onebot android.permission.READ_LOGS
adb -s $serial shell pm grant io.github.gundamff.lx04onebot android.permission.RECORD_AUDIO
$apkPath = (adb -s $serial shell pm path io.github.gundamff.lx04onebot).Trim() -replace '^package:',''
adb -s $serial shell "sha256sum $apkPath"

# 5. 确认 HOME 仍是 com.xiaomi.micolauncher、persist.mi.aivs.ip 仍是 127.0.0.1（且 Nabu 仍在）
adb -s $serial shell "cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME"
adb -s $serial shell "getprop persist.mi.aivs.ip"
```

---

## 5. 仍必须经过电脑的步骤（诚实边界）

1. **配置同步**：电脑侧保存/修改配置（模式、豆包参数、音色、提示词、PhoneBox 唤醒页、单机/多设备策略）后同步到音箱 `:8876/v1/config/sync`。
2. **PhoneBox 远程切页 API**：PhoneBox PC Agent 运行在电脑 `:8765`（音箱现在直接并行发 HTTP 到主机局域网 `:8765/api/goto/<page>?countdown=0`，省去了 `adb logcat -> bridge -> :8875 -> :8765` 串行跳数，但 PhoneBox Agent 本身仍在电脑上）。
3. **跨包 `appops PLAY_AUDIO` 权限切换**：非 root 的 `io.github.gundamff.lx04onebot` APK 无法对 `com.xiaomi.micolauncher` 执行 `cmd appops set PLAY_AUDIO ignore/allow`；因此实时模式常驻抑制与轮次模式动态静音仍由 PC 桥或启用脚本通过 root ADB 维护。
4. **轮次对话（Path B `official_intercept`）问答与 TTS 合成**：官方 ASR 终稿抓取（`device_wake_bridge`）→ `handle_query` / 路由 / 过渡语 → `:8875/api/chat` → OneBot/AstrBot/DSH/Hermes → PC TTS 合成 WAV，仍在电脑执行。
5. **实时对话电脑端看板遥测（可选旁路）**：音箱直连豆包通话本身不经过电脑，仅异步向电脑 `:8875/api/realtime/device/telemetry` 上报状态用于桌面网页字幕/表情球同步与网页端「停止」控制。

---

## 6. 多设备取舍、风险与未完成项

1. **多设备 vs 0.5 秒延迟的取舍**：
   - 默认策略为 `wake_trigger_policy = "arbitration_won"`，等待官方 `from(1)=MDSPPECH WAKEUP_NORMAL` 才触发，**确保多台小爱环境下未胜出设备绝不同时应答或抢连豆包**。
   - 明确确认家中仅单台小爱时，可在 `config.local.toml` 的 `[pipeline]` 下手动设置 `wake_trigger_policy = "local_vpm_single_device"` 以省去约 `0.5s` 仲裁延迟；即便开启，若 2.5s 内收到 `WAKEUP_CANCEL` 或 `postEventFromNative.msg=5009`，音箱仍会立即停 duplex 并切回主页。
2. **LX04 实机未验证风险**：
   - 本机无实机 ADB，需在家里 X1 装包后实测确认：
     - `pm grant io.github.gundamff.lx04onebot android.permission.READ_LOGS` 在 LX04 ROM 上生效，且 `/v1/config` 返回 `read_logs_granted=true, local_wake_active=true`；
     - 音箱本机 `logcat` 过滤 tag 列表（`VpmService`, `MICO.speech`, `MICO.wake`, `MICO.cap`, `MICO.alarm`, `MICO.reminder`, `MICO.alert`, `ActivityManager`, `mdspeech`, `XiaoAi`）是否完整覆盖 LX04 实机上的 `MDSPPECH WAKEUP_NORMAL` 与官方闹钟日志 tag（若实机 tag 略有不同，可从 `DUPLEX_TL` 对比补齐）；
     - 音箱直连主机 LAN `:8765`（PhoneBox PC Agent）是否被 Windows 防火墙拦截（若被拦，音箱会自动回退到 `:8875/api/internal/apk/orb`，不影响功能但多一跳）。
3. **本机未覆盖项**：
   - 实机端到端唤醒延迟对比（对比 17:57 的 `1.51s` 交接耗时）需在 X1 实机部署后查看 `duplex-timeline.log` 与 `bridge-realtime-timeline.log` 核验。
   - Web 设置页前端下拉暂未新增 `wake_trigger_policy` 的可视化控件（后端 `/api/settings` 与 `config.local.toml` 已完整支持）。
   - 既有历史失败用例 `tests/test_apk_proactive_speak.py:936`（`build.gradle` okhttp 依赖检查）不属于本次改造范围，保留原状未擅改。
