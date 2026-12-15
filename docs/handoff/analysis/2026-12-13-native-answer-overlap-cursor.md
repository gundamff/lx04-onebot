# 原生先答 / 叠音 / 重启：Cursor 对照分析

仓库：`D:\gits\lx04-onebot-src`，HEAD `079e992`。分析员：Cursor。日期：2026-12-13。

---

## A. 根因判断

### A1. 为何 `PLAY_AUDIO=ignore` + `persist.mi.aivs.ip=127.0.0.1` 仍可能播原生简答？

1. **通路不一致（主因）**  
   epoch 47 时间线中的 **PromptSoundPlayer + MediaPlayer ~4.74s** 属于**本地/离线简答**（brief：无 `SpeechSynthesizer` 回复文字）。这条路径**不一定**走云端 AIVS TTS；`aivs=127.0.0.1` 主要挡**云端**能力请求，**挡不住**已在设备上决定的离线播报。

2. **`PLAY_AUDIO=ignore` 的边界**  
   `_ignore_mico_play_audio` 仅对 `com.xiaomi.micolauncher` 设 appop（见 ```1272:1277:scripts/device_wake_bridge.py```）。brief 已证实该轮仍播出，合理推断包括：
   - **时序**：简答可能在 ignore **生效前**已 start（唤醒→播报链极快）；
   - **语义**：部分 OEM 实现对**已开始的 MediaPlayer** 或 **PromptSound 专用路径**对 appop 不敏感；
   - **仅靠 ignore 无法停已在播的会话**——需要 **`cmd media_session dispatch pause`**（在 `_suppress_competing_playback` 里，见 ```1866:1877:scripts/device_wake_bridge.py```）。

3. **反应式 logcat 漏检**  
   `NATIVE_SPEAK_RE` 只匹配 `SpeechSynthesizer.Speak` / MICO.cap（```231:234:scripts/device_wake_bridge.py```）。**PromptSoundPlayer / MediaPlayer 完成回调**不会命中，故**不会**走 ```5042:5063:scripts/device_wake_bridge.py``` 的 realtime 压制分支。

### A2. 我们为何介入晚？

| 阶段 | 典型耗时（epoch 47） | 代码行为 |
|------|---------------------|----------|
| 唤醒 → arb_won | ~1s | 实时分支只做 `_ignore_mico_play_audio` + `_suppress_phonebox_audio`，**无** `_suppress_competing_playback`（```3710:3714:scripts/device_wake_bridge.py```） |
| arb_won → duplex 就绪 | ~3s | `show_orb` 后再 `start_realtime_handoff_session`；impl 内先 **HTTP duplex-bootstrap**，再 `arm_device_realtime_native_duplex`（```3149:3156:scripts/device_wake_bridge.py```） |
| duplex → 我们出声 | ~5s+ | `DoubaoSeeduplexNativeSession`：**AudioFocus → WS `session.created` → min_settle(350ms@aivs) → setMode(3) → AudioTrack**（```421:534:device/.../DoubaoSeeduplexNativeSession.java```）；`_realtime_session_active=True` 要等 **host `session/start` 返回**（```3264:3267:scripts/device_wake_bridge.py```），晚于 on-device arm |
| 原生简答 | **2–3s** | 在 ignore 已设、duplex 未独占、我们下行未 flush 前结束 |

简答类「明天星期几」在**本地 PromptSound** 下可在 **~6s 内**答完；我们首包下行约在唤醒后 **8–9s**，**结构性晚于**原生结论音。

### A3. 叠音 → 重启因果链

- **叠音（用户事实）**：brief 不排除；机制上完全可能——原生 PromptSound **~19:03:00–01** 结束，我们 **24k VOICE_CALL** **19:03:02** flush/start（```3082:3088:_analysis-brief-native-opt.md```），窗口重叠。
- **重启**：`Last boot reason: usb` **不能**直接证明音频 HAL 崩溃；更像供电/USB/看门狗。可记为**关联假设**：双路播放 + 随后 `MODE_IN_COMMUNICATION` + EXCLUSIVE AudioFocus 叠在原生尾音上，**可能**加剧音频栈压力，但**无日志铁证**。修复叠音应优先于归因重启。

---

## B. 最小流程改动（按优先级）

### P0 — 桥侧，同步、无 master_mute

1. **`handoff_will_start` 的 `on_arbitration_won`**：在现有 ignore 旁**同步**调用 `_suppress_competing_playback()`（+ 可选同步 `_dismiss_official_speech_ui`，闹钟时仍 `is_official_alarm_active` 跳过）。
2. **`_start_realtime_handoff_session_impl` 开头**（```3112:3121```）：除 ignore 外**立刻** `_suppress_competing_playback()`，与 P0-1 重复调用可接受（幂等）。
3. **`_release_official_capture_for_realtime`**：后台线程**在 duplex-bootstrap / arm 之前启动**（现放在 ```3211:3218```，与 bootstrap 并行但偏后；建议移到 **pre-suppress 之后、bootstrap 之前**），缩短「仅 ignore、无 pause/dismiss」窗口。

### P1 — logcat 补洞（仅实时/唤醒窗）

4. 在 `process_logcat_line` 增加 **PromptSoundPlayer / micolauncher 侧 MediaPlayer 长播** 正则（参考 `_extract5.py` 模式），条件与 Speak 类似：
   - `in_wake_window` 且 (`is_realtime_session_active()` **或** `is_realtime_handoff_pending()`)；
   - `is_official_alarm_active()` → 跳过；
   - 命中 → 与 realtime Speak 相同：`_ignore_mico_play_audio` + `_suppress_competing_playback` + `_suppress_phonebox_audio`；ScrollText 才 dismiss UI；**不** `_block_realtime_call_route_for_native`、**不** master_mute。
5. **3s 限流**可复用 `_last_scroll_suppress_at` 或单独 cooldown，避免 log 洪水刷 adb。

### P2 — 略提前接住（不砍 Nabu 序）

6. **保持** APK 内 `AudioFocus → WS → settle → setMode(3) → …`（`test_realtime_nabu_alignment.py` 已锁序）；**不要**为抢 350ms 乱砍 settle。
7. **可考虑**：`on_arbitration_won` 里 **`start_realtime_handoff_session` 与 `show_orb` 并行**（线程），仅减少 orb API 串行延迟（数百 ms 级）。
8. **bootstrap**：已对 `session/start` 异步；确认 bootstrap HTTP 无多余阻塞即可。

### P3 — 设备侧（仅桥不够时）

9. **轻量 preempt**：经已有 speaker HTTP，在 handoff 最早 **只** `requestAudioFocus(GAIN_TRANSIENT_EXCLUSIVE)`，**不进** `MODE_IN_COMMUNICATION`、不建 AudioRecord。需 APK + 桥；**优先 P0–P1 场测**。

---

## C. 明确不要做的事

- 实时路径 **master_mute** / Path B `_device_local_mute`（会静 **STREAM_VOICE_CALL** 下行）。
- **回退** 079e992 停止修复（native duplex teardown、`stop_turn`、single-flight 等）。
- `KEYCODE_BACK`、**停 MiVpm**、`RECORD_AUDIO ignore`、force-stop Nabu。
- 改 HOME、卸 Nabu、不透明蓝遮罩、新产品化。
- 无差别 **force-stop micolauncher**（破坏 capture / 仲裁）。
- 在未区分闹钟的情况下对 **USAGE_ALARM** log 做 PromptSound 压制（保持 `OFFICIAL_ALARM_*` 优先）。
- 为压原生在 realtime 中 **恢复** `post_wake_ack` master_mute 定时器。

---

## D. 建议改动的文件 / 函数与测试

| 文件 | 函数/区域 | 改动要点 |
|------|-----------|----------|
| `scripts/device_wake_bridge.py` | `on_arbitration_won`（`handoff_will_start`） | +`_suppress_competing_playback`；可选提前 dismiss |
| 同上 | `_start_realtime_handoff_session_impl` | 开头 +`_suppress_competing_playback`；**提前** `Thread(_release_official_capture_for_realtime)` |
| 同上 | `process_logcat_line` | +`PROMPTSOUND_RE` / MediaPlayer 长播；realtime/pending 分支同 Speak |
| 同上 | 常量区 | 新 regex + 可选 env cooldown |
| `device/.../DoubaoSeeduplexNativeSession.java` | （可选 P3） | preempt focus HTTP handler |
| `tests/test_mode3_wake_handoff.py` | arb_won / handoff | 断言 adb 含 `media_session dispatch pause`；`**not**` KEYCODE_BACK` / stop mivpm |
| `tests/test_realtime_native_call_route_gate.py` | 新用例 | PromptSound 行 + `handoff_pending` → suppress，**无** call_route block |
| `tests/test_realtime_nabu_alignment.py` | 回归 | 停止/teardown、watchdog 不把 PLAY_AUDIO 设 allow；**不改** Java 序断言除非 P3 |

**停止修复**：改动后跑现有 `test_realtime_nabu_alignment`、`test_realtime_native_call_route_gate`、`test_mode3_wake_handoff` 全量；加「arb_won 立即 pause」「PromptSound realtime 压制」两条即可。

---

## E. 风险

| 风险 | 评估 | 缓解 |
|------|------|------|
| 误伤闹钟 | `is_official_alarm_active` 时 suppress 整段跳过（```1869:1871```、```2102:2104```） | PromptSound 正则避开 `OFFICIAL_ALARM_RE` 已覆盖形态；新 regex 加负向/包名约束 |
| `media_session pause` 误停我们 | 实时下行多为 **AudioTrack**，非 MediaSession | 若 Path B STREAM_ALARM TTS 并行，已有 `_device_speech_active` 保护 Speak 分支；pause 仍可能伤 **MediaPlayer** TTS，realtime duplex 主路径应无影响 |
| 更频繁 adb | arb_won 每次多 1–2 条 shell | 可接受；PromptSound 限流 |
| HAL 更糟 | 理论：pause + 立刻 EXCLUSIVE focus 与 native 尾音抢焦点 | 目标正是缩短重叠；若场测 underrun 增多，再评估 P3 preempt 时机 |
| 破坏 Path B | 改动限制在 `handoff_will_start` / `_start_realtime_*` / realtime 分支 logcat | Path B 仍走 master_mute Speak 分支（```5064:5083```） |

---

## 追加确认（brief 外三点）

### 1) PromptSound / MediaPlayer 能否被 `NATIVE_SPEAK_RE` 打到？打不到会漏压吗？

- **打不到**。正则仅 `SpeechSynthesizer.Speak` / MICO.cap（```231:234:scripts/device_wake_bridge.py```）。
- **会漏压**：实时在 `handoff_pending` 时，Speak 分支已认 `is_realtime_handoff_pending()`（```5042:5043```），但 **PromptSound 无匹配 → 无反应式压制**；proactive 又只有 ignore、**无 pause**（arb_won ```3713:3714```，handoff ```3115:3116```）。**结论：当前必漏；靠 P0+P1 补。**

### 2) arb_won 立刻 `_suppress_competing_playback` + 更早 release，是否够？还要更早设备 AudioFocus 吗？

- **桥侧大概率够第一刀**：`pause` 针对**已在播** MediaPlayer；更早 `_release_official_capture_for_realtime`（dismiss + pause）缩小卡片/会话 UI 触播窗口。
- **设备 AudioFocus**：仍在 `arm_device_realtime_native_duplex` → HTTP start → `runSession` 第一步（```421:456:DoubaoSeeduplexNativeSession.java```），通常 **arb_won 后 1–3s+**。原生简答若在 **duplex arm 前**已开始，**仅桥 pause 更关键**；若 pause 后仍漏，再加 **P3 仅 Focus preempt**。
- **不必**为抢时间把完整 duplex 的 focus 挪到 WS 之前之外破坏序；**可选**独立 preempt 与 Nabu 序正交。

### 3) 在不 master_mute、不改 HOME、不卸 Nabu、不回退停止修复前提下，如何更早接住简答？

1. **P0**：唤醒即 **ignore + media_session pause**（arb_won + handoff_start）。  
2. **P1**：logcat **PromptSound/MediaPlayer** → 同 realtime Speak 压制。  
3. **流程**：release 线程 **早于 bootstrap**；可选 arb_won 与 show_orb **并行** handoff。  
4. **保持**：`aivs=127.0.0.1`、`min_settle_ms=350`（aivs blocked）、MiVpm 不停、无 master_mute。  
5. **不接住的本质下限**：简答若 **完全本地、零 Speak 日志**，只能靠 **proactive pause**；我们 TTFB 仍受 **WS + session/start** 约束，要 **8s→5s** 需 host/模型侧，桥/APK 只能消叠音与略压缩常数。  
6. **场测仍叠音** 再 **P3 preempt focus**。

---

## 品味评分 / 致命问题 / 改法（Linus 式）

- **品味评分**：6/10 — 实时与 Path B 共用 logcat 反应层，但 **proactive 实时路径缺 `media_session pause`**，与 Path B dismiss 线程不对称，属于**遗漏而非设计**。
- **致命问题**：把「aivs 阻断 = 不会出声」当成不变量；**离线 PromptSound 击穿**。
- **改法**：用 **数据驱动阶段**（arb_won → handoff → pending → active）统一调用同一套 `_realtime_suppress_native_playback()`（ignore + pause + phonebox），logcat 作补强；**一个函数、多处早调**，少复制 if。

---

## A–Q 摘要（若 brief 仅 A–E，此处含三点 Q）

| 项 | 一句话 |
|----|--------|
| **A** | 离线 PromptSound 绕过 aivs/Speak 检测；ignore 不停在播；我们 duplex+host 晚于 2–3s 简答；叠音可信，重启与 usb 因果弱。 |
| **B** | P0 arb_won/handoff 同步 pause + 提前 release；P1 PromptSound logcat；P2 并行 handoff；P3 可选 APK preempt focus。 |
| **C** | 无 realtime master_mute、无 MiVpm/RECORD 动刀、无回退停止修复、无 HOME/Nabu/强杀。 |
| **D** | 主改 `device_wake_bridge.py` 三处；测 `test_mode3_wake_handoff` + `test_realtime_native_call_route_gate` + nabu 回归。 |
| **E** | 闹钟靠现有 gate；pause 对 AudioTrack 下行影响小；adb 频率可接受。 |
| **Q1** | NATIVE_SPEAK_RE **打不到** PromptSound；**会漏压**，需 pause + 新 regex。 |
| **Q2** | 桥侧 pause+早 release **应先做**；设备 focus 仍晚，**不足时**再加轻量 preempt，非一上来改 duplex 序。 |
| **Q3** | proactive pause + PromptSound 检测 + 提前 release/并行 handoff；叠音可大幅减，**极致抢先**仍受 WS 限制。 |

---

**文件路径（未写入）**：`D:\gits\lx04-onebot-src\_analysis-cursor.md`  

在 **Agent 模式**下可要求把上文原样写入该路径。
