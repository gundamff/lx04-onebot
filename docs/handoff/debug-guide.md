# 调试方法（家里台式 + 音箱）

不要在日志、文档或提交里输出密钥、token。下面命令都在家里台式 PowerShell 中执行，除非另有说明。

## 1. adb

- 家里台式 adb：`C:\Users\zhang\AppData\Local\Microsoft\WinGet\Packages\Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe\platform-tools\adb.exe`（不在 PATH 里）。
- 家里 X1 adb：`C:\Users\zhang\AppData\Local\Android\Sdk\platform-tools\adb.exe`。
- 音箱序列号：`21065/A9NJ92919`。

```powershell
$adb = 'C:\Users\zhang\AppData\Local\Microsoft\WinGet\Packages\Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe\platform-tools\adb.exe'
& $adb devices -l
& $adb shell "cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME"   # 应为 com.xiaomi.micolauncher/.Launcher
& $adb shell getprop persist.mi.aivs.ip                                                                   # 应为 127.0.0.1
& $adb shell "dumpsys package io.github.gundamff.lx04onebot | grep -e versionName -e lastUpdateTime"
& $adb forward --list
& $adb reverse --list
```

PowerShell 会吃掉传给 adb 的双引号里的部分字符，复杂命令尽量用简单的 `grep -e`，或者分步执行。

## 2. 日志位置

| 日志 | 位置 | 内容 |
|---|---|---|
| 音箱实时时间线 | 音箱 `/sdcard/Android/data/io.github.gundamff.lx04onebot/files/duplex-timeline.log` | `DUPLEX_TL` 行，毫秒级：本地唤醒、duplex 启停、WS、会话、上下行统计、打断、工具调用、停止原因 |
| 主机实时时间线 | 台式 `D:\gits\lx04-onebot\_runtime-logs\host-realtime-timeline.log` | `host_realtime_tl` 行：配置同步、主机遥测会话、表情球状态变化、遥测事件种类 |
| 桥实时时间线 | `_runtime-logs\bridge-realtime-timeline.log` | 唤醒桥写；当前台式没跑桥，所以可能没有 |
| logcat | `& $adb logcat -d -v threadtime` | 官方唤醒行 `MDSPPECH WAKEUP_NORMAL`、`VpmService`、`Lx04DoubaoNative` 等 |
| DSH 网页日志 | `D:\bots\logs\out\dsh-web.out.log` / `.err.log` | 含带 token 的网页地址，**不要复制进仓库** |
| PhoneBox Agent 日志 | `%LOCALAPPDATA%\PhoneBox\agent.log` | PhoneBox 侧 |

拉取音箱时间线：

```powershell
& $adb pull /sdcard/Android/data/io.github.gundamff.lx04onebot/files/duplex-timeline.log $env:TEMP\duplex-timeline.log
```

时间线里可能带用户说的话和模型回复文字（`text=`、`delta=`），对外整理时注意省略。

## 3. 看一次唤醒后的链路

按 `epoch=` 把音箱和主机时间线对起来看。音箱本地唤醒的实时链路大致顺序：

1. `local_vpm_seen` → `local_wake_detected trigger=local_vpm_single_device`
2. `local_realtime_launch ... parallelUi=true` 与 `local_ui_switch_start targetPage=laoai-dsh-pet`（并行）
3. `duplex_start ... localInitiated=true` → `ws_open` → `session_create_sent` → `session_created` → `settle_done`
4. `call_route_entered newMode=3` → `audiorecord_start` → `first_uplink_sent`
5. `local_ui_switch_done ... directPbOk=true|false hostAssistOk=...`
6. `user_speech_start` → `asr_final` → `first_model_text_delta` → `play_start` → `response_done` → `play_end`；用户插话时有 `barge_in`
7. 结束：`duplex_stop_req` / `stop_requested reason=...` → `audiorecord_stop` → `call_route_restored` → `stop_completed`；或 `monitor_stop reason=idle_timeout|max_duration`
8. 会话进行中再次唤醒会记 `local_wake_ignored reason=duplex_active`

主机侧对应：`device_local_session_attached clientIp=192.168.31.80`、`telemetry_orb_changed`、`telemetry_events_fed kinds=user_transcript|tool_call|turn_complete`、`host_session_stop`、`telemetry_ended`。

如果是桥驱动（`localInitiated=false`），开头会看到 `duplex_arm_received`，settle 为 1600ms；本地启动时 settle 为 350ms（aivs 回环下）。

## 4. 只读状态检查

```powershell
# 音箱已同步的配置（不含密钥明文）
curl.exe -s http://127.0.0.1:18876/v1/config

# 配置入口路由
foreach ($u in '/','/settings','/phonebox/settings','/orb','/status') { "$u " + (curl.exe -s -o NUL -w '%{http_code} %{redirect_url}' ("http://192.168.31.232:8875" + $u)) }
```

仓库里也放了一个只读检查脚本：[`scripts/handoff/check-home-desktop-status.ps1`](../../scripts/handoff/check-home-desktop-status.ps1)。它不重启、不修改任何东西，也不打印密钥。

PhoneBox 页面里保存的 HTML（检查桌宠 `BASE` 指向）：在台式上 `GET http://127.0.0.1:8765/api/settings`，看 `pages` 里 `laoai-dsh-pet` 的内容中的 `var BASE = "..."`。该接口返回的是 PhoneBox 全部设置，里面可能有其他集成配置，不要整份保存进仓库。

## 5. 服务与进程

```powershell
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'lx04_onebot|onebot_dsh_bridge|dsh\\lib\\bin.js|PhoneBoxAgent|device_wake_bridge' } | ForEach-Object { '{0} {1}' -f $_.ProcessId, $_.CommandLine }
```

- 主机：在 `D:\gits\lx04-onebot` 下 `.venv\Scripts\python.exe -m lx04_onebot --serve --host 0.0.0.0 --port 8875`。
- OneBot-DSH 桥：`D:\gits\lx04-dsh-plugin\python\onebot_dsh_bridge.py --host 127.0.0.1 --port 6203 --reply-port 6204`。
- DSH 网页：`D:\bots\scripts\start-dsh-web.ps1` / `stop-dsh-web.ps1`。
- 本次交接整理没有重启任何服务。

## 6. 更新代码与装 APK

- 台式运行仓当前是 detached HEAD。取新代码：`git fetch origin`，然后 `git checkout --detach origin/main`（或按需要切到 `main` 再快进）。本地未跟踪的 `config/config.local.toml`、`config/secrets.local.json` 不要删、不要覆盖。不要 force push。
- 改了 APK 才需要装音箱。音箱上的 debug 签名来自家里 X1 的 `%USERPROFILE%\.android\debug.keystore`；单位机签名不同，台式没有 debug.keystore。应在 X1 的 Path B 重编后 `adb install -r`，**签名不一致时不要卸载绕过**。
- 装完核对：音箱 `pm path io.github.gundamff.lx04onebot` 后 `sha256sum`，与编出的 APK 比较；再确认 HOME 仍是 `com.xiaomi.micolauncher`。
- X1 Path B `D:\gits\lx04-onebot-path-b` 有本地改动，不要 `git reset` / `git checkout` 覆盖；需要同步代码时逐文件复制并核对哈希。

## 7. 调用 Cursor CLI（单位机）

单位机 Cursor CLI：`C:\Users\zhangpeng\AppData\Local\cursor-agent\cursor-agent.ps1`。之前的做法是把任务写成提示词文件，再用脚本非交互调用，日志写到本地文件。可复用脚本见 [`scripts/handoff/run-cursor-agent.ps1`](../../scripts/handoff/run-cursor-agent.ps1)。历史提示词见 [`prompts/`](prompts/)。
