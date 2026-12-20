# LX04 原生回退修复报告（Cursor，复查版）

## 分支与提交

| 项 | 值 |
|----|-----|
| 分支 | `fix/native-fallback-after-wake-backend-down` |
| 首版提交 | `7ea28d8`（PLAY_AUDIO / 探活修正，未解决实机主因） |
| **复查后提交** | `1ef597b`（`fix-apk-restore-aivs-cloud-on-host-offline-native-handoff`） |
| PR | https://github.com/gundamff/lx04-onebot/pull/7 |

## 现象（实机复查，只读）

PC 未启动 lx04-onebot 后端时：原生唤醒成功，唤醒后原生小爱无法完成云端 ASR/NLP/TTS 回复。

复查事实（2025-12-20 09:57 HKT 左右）：

- `persist.mi.aivs.ip = 127.0.0.1`（Mode 3 回环仍在）
- `cmd appops get com.xiaomi.micolauncher PLAY_AUDIO` → **No operations**（并非 `ignore`）
- logcat：`LiteCryptInterceptor` / `ChannelManager` 对 `http://127.0.0.1:80` 反复 `ConnectException`
- `io.github.gundamff.lx04onebot` 到 PC `:8875` 处于 `SYN_SENT`

## 根因（复查结论）

1. **主因**：`persist.mi.aivs.ip=127.0.0.1` 把原厂 AIVS/云端通道指到本机回环。原生唤醒与仲裁仍走本地，但**唤醒后的云端会话连不上**，与 2026-12-15 报告「连接网络超时」为同一类问题。PR #7 首版只恢复 `LocalAudioGate` 与 **PLAY_AUDIO**，在实机上 PLAY_AUDIO 本就不是 `ignore`，**无法解释 logcat 里的 127.0.0.1 连接失败**。
2. **次因（仍保留）**：`LocalAudioGate` / 桥侧 `PLAY_AUDIO=ignore` 在部分部署下仍会挡住 TTS；APK 侧 best-effort 恢复仍有价值，但**不能替代 aivs 恢复**。
3. **探活与本地唤醒截胡**（首版已修）：无效 HTTP 响应误判在线、离线 handoff 竞态——逻辑保留。

## 改动（复查后）

| 文件 | 原因 |
|------|------|
| `NativeXiaoaiHandoff.java` | 判定并 **clear/restore `persist.mi.aivs.ip`**；对齐 `mode3-realtime-enable.ps1` / `probe_sp55` 的 **MicoLauncher force-stop + 重启**；保留 PLAY_AUDIO best-effort |
| `KioskKeepAliveService.java` | 主机不可达时阻塞执行 handoff 策略（含 aivs + 重启）；周期 reinforce；主机恢复且 `conversation_mode=realtime_voice` 时 **恢复 `127.0.0.1` 回环** |
| `DeviceConfigStore.java` | aivs 变更后 `invalidateAivsIpCache()` |
| `tests/test_native_xiaoai_handoff.py` | JVM 回归：aivs 策略与 setprop 命令构造 |
| `tests/test_apk_no_legacy_fallback.py` | 源码级回归断言 |

### 行为摘要

- **PC 后端不可达**：若 aivs 为 `127.0.0.1` → `setprop persist.mi.aivs.ip ''` + 重启 MicoLauncher（best-effort）+ `LocalAudioGate.restore` + 停止本地 duplex/playback。
- **PC 后端恢复**（且配置为 `realtime_voice`）：若本次离线期间清过 aivs → 写回 `127.0.0.1` + 重启 MicoLauncher；随后恢复本地唤醒与 PhoneBox。桥在线时仍由 `device_wake_bridge._configure_realtime_native_suppression` 维护 PLAY_AUDIO ignore。
- **Path B / onebot**：离线只清 aivs；主机恢复时**不**自动写回 `127.0.0.1`（与 Path B 需清空 aivs 做官方 ASR 一致）。

## APK 权限结论（诚实）

| 操作 | 预期 |
|------|------|
| `getprop persist.mi.aivs.ip` | APK 已在 `DeviceConfigStore` 使用，实机可读 |
| `setprop persist.mi.aivs.ip` | **无保证**：普通三方 UID 在 Android 上常无写 `persist.*` 权限；需在装新 APK 后看 `Lx04SpeakerApi` 日志里 `aivsCleared=true/false` 与 `getprop`。失败时只能依赖 **ADB/桥**（`mode2-path-b-enable` / 桥 `LX04_REALTIME_MANAGE_AIVS`）手工或 PC 在线恢复 |
| `cmd appops set com.xiaomi.micolauncher PLAY_AUDIO` | **实机复查为 No operations**，与 `agy-wakeup-local-start-report` 一致：非 root APK **通常无法**改 micolauncher 的 appops；命令 exit 0 也不代表策略生效 |
| `am force-stop com.xiaomi.micolauncher` | **无保证**；失败则仅依赖 `startActivity` 回 HOME，aivs 变更可能需用户手动重启桌面或下次脚本/桥重启 |

若 setprop 在实机失败：**根因修复在代码路径上已覆盖，但需 PC 桥或 `mode3` 反向脚本配合**，直至验证 APK 具备写 persist 能力。

## 测试命令与结果

```text
uv run pytest tests/test_apk_no_legacy_fallback.py tests/test_native_xiaoai_handoff.py tests/test_local_wake_and_parallel_start.py::test_java_local_wake_state_machine_parallel_realtime_and_multidevice_safety -q
# 5 passed

cd device/android-webview-kiosk && gradlew.bat :app:compileDebugJavaWithJavac --no-daemon
# BUILD SUCCESSFUL

gradlew.bat :app:assembleDebug --no-daemon
# BUILD SUCCESSFUL
```

## 实机验证清单（装包后，未在本次执行）

1. PC 关后端 → logcat `Lx04SpeakerApi`：`native handoff policy` 且 `aivsCleared=true`；`getprop persist.mi.aivs.ip` 应为空；原生唤醒后无 `127.0.0.1:80` ConnectException。
2. PC 启后端 + 同步 `realtime_voice` → `host_online_restore_aivs_loopback`；`getprop` 回到 `127.0.0.1`；实时唤醒无原厂云端 TTS 抢播（与改前 Mode 3 一致）。