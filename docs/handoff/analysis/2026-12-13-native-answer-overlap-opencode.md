# 第二轮原生先答 + 叠音 + 整机重启 —— 对照分析结论（OpenCode 对照员）

日期：2026-12-13 ｜ 仓库：D:\gits\lx04-onebot-src ｜ HEAD：079e992 ｜ 本文件只做分析，未改任何代码、未提交、未部署。

对照对象：`_analysis-brief-native-opt.md`（A–E）+ 三个额外确认。所有判断都落到 `scripts/device_wake_bridge.py`（5451 行）、`device/android-webview-kiosk/.../DoubaoSeeduplexNativeSession.java`（1426 行）与 `tests/test_realtime_*.py` 的具体行号上，便于 agy 直接对照实现。

---

## 0. 结论速览（TL;DR）

1. **实时期对"原生本地播报"几乎没有任何真正生效的压制手段。** `PLAY_AUDIO=ignore` 绑定的是 `com.xiaomi.micolauncher` 这个包，而日志证明这次播报（PromptSoundPlayer / MediaPlayer，4.74s）并没有被它挡住；唯一带 `cmd media_session dispatch pause` 的 `_suppress_competing_playback()` 在实时期被推迟到 **wake+3s 之后的后台线程**里跑，而且只在 `SpeechSynthesizer.Speak` / `ScrollTextActivity` 日志命中时才触发 —— PromptSoundPlayer **不在正则覆盖内**。
2. **我们介入晚是结构性的，不是偶发。** wake→duplex 就绪 ≈3s（host `duplex-bootstrap` 同步等待 + WS `session.created`），duplex 就绪→我们出声 ≈5–6s，而原生简答 2–3s 就讲完了。
3. **设备侧 EXCLUSIVE AudioFocus 是唯一可能"卡在原生起播之前"的杠杆**，但它现在申请得太晚（duplex worker 启动之后），而且需要改 APK（要装音箱）。
4. **结论：桥侧"把 pause 提前"（P0）和设备侧"早要焦点"（P1）必须都做，缺一不可**；只做 P0 可能仍然晚，只做 P1 不改时序也晚。
5. **明确不做**：realtime 下不引入 master_mute、不改 HOME、不卸 Nabu、不动 aivs 127.0.0.1 回环、不回退 079e992 停止修复、不恢复不透明蓝色遮罩、不把 `_block_realtime_call_route_for_native` 重新接回实时分支。
6. 19:03:05 的整机重启**无法由现有日志归因到叠音**（无 shutdown、Last boot reason usb 更像外部复位），但"原生播放对象与我们刚起的 24k STREAM_VOICE_CALL 音轨处在同一音频窗口"是必须收敛的风险面，改进方向本身就是降风险。

---

## A. 根因判断

### A1. 为什么 `PLAY_AUDIO=ignore` + `aivs=127.0.0.1` 挡不住原生简答

**(a) appops 语义与实测不符。**
`_ignore_mico_play_audio()`（L1272-1277）→ `_set_mico_play_audio()`（L1246-1277）只做一件事：

```
adb shell cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore
```

它是**按包名**限权的，作用域是 `com.xiaomi.micolauncher` 这一个 app 的播放 appop。而 19:03:00 那段 4.74s 音频是 **PromptSoundPlayer 通过 MediaPlayer 写出**的 —— 实测事实是：19:02:55 桥已确认 `PLAY_AUDIO=ignore`（`_configure_realtime_native_suppression(use_adb=True, reason="bridge_startup_realtime")`，L5380 在**桥启动**时就打了，所以 ignore 远早于 wake 就位），19:03:00 原生照样播了 4.74s。**结论以实测为准：这条 appops 对本次播报路径无效。** 两种可能机制，二者都指向同一个结论（不能靠这条命令压原生）：

- 播报实际由小爱语音服务 / `com.miui.player` 等**别的进程或包**播放，不受 micolauncher 的 appop 约束；
- 或走的是 system/特权音频通路，绕过了框架层 appop。

**(b) aivs 回环只挡"云端下发"，不挡"本地播报"。**
`persist.mi.aivs.ip = 127.0.0.1`（L938-964 `_configure_realtime_native_suppression` 读取并确认）把**云端 TTS 下发**通道指向本机，理论上云端侧 Speak 走不通。但日志里原生这段音频 **没有回复文字**、时长远超唤醒提示音 —— 这是**本地/离线兜底播报**（本地知识库或固定兜底音），根本不经过 aivs 下发通道，所以回环对它完全无效。

> 结论：**"ignore + 回环"这套组合压的是"云端 Speak"，压不住"本地短答"。** 简答类问题（「明天星期几」）恰好走的是本地路径，所以第二轮必然被原生抢先。

### A2. 实时期我们的时间线（唤醒 → 我们出声）

| 时刻 | 事件 | 代码位置 |
|---|---|---|
| 19:02:54 | 唤醒（ARB_WON 原始日志） | `process_logcat_line` → `on_arbitration_won`（异步线程，`_arb_won_in_flight` 保护）L4960+ |
| ~19:02:54 | 实时分支只做 `_ignore_mico_play_audio("realtime_arb_won")` + `_suppress_phonebox_audio()` | L3710-3721 —— **没有** `_suppress_competing_playback()`，没有 media_session pause |
| 同刻 | `_start_realtime_handoff_session_impl` 启动：`_ignore_mico_play_audio("realtime_handoff_start")` + `_suppress_phonebox_audio()` + `ensure_unmuted(settle=0)` | L3113-3121 —— 同样**没有** suppress_competing |
| +0~8s | **同步** POST host `/api/realtime/device/duplex-bootstrap`（timeout 8.0s） | L3138-3147 |
| 之后 | `arm_device_realtime_native_duplex()` → 设备 `/v1/realtime-duplex/start` → `DoubaoSeeduplexNativeSession.start()` 起 worker → **worker 里才 requestAudioFocus(EXCLUSIVE)** | L3153-3156 / Java L218-294, L390-460 |
| 19:02:57 | duplex 就绪（≈ wake+3s） | Java L452-460「audio focus granted」 |
| **19:02:57 之后** | `_release_official_capture_for_realtime()` 在 **daemon 后台线程**里跑 → 这才是实时路径里唯一一次 `media_session dispatch pause` | L3212-3218（线程名 `lx04-rt-release-{epoch}`）→ L2090-2106 |
| 19:03:00–19:03:01 | 原生 MediaPlayer 写出 ~4.74s 音频（**此时 pause 才刚发生，且 PromptSoundPlayer 是否注册 MediaSession 未知**） | 日志 |
| 19:03:02.310 | 我们的 24k 音轨 flush/start | 日志 |
| 19:03:03.459 | underrun 后恢复 | 日志 |
| ~19:03:05 | 整机重启（无 shutdown，Last boot reason usb）→ 桥退出，仍停着 | 日志 |

**关键因果**：
- 原生在 19:03:00 起播，19:03:01 结束；我们 19:03:02.3 才起播 —— 严格说是"紧挨着"而不是同时。但**用户听到的是同时**：原生 4.74s 的播放器停止 + 尾音/回声，加上设备回声与我们的 24k track，叠在一起听感就是"原生回复和我们的回复同时响起"。设备是同一个喇叭、两个音频对象先后占用同一 STREAM，且原生段结束时我们刚好起播，听感必然是叠的。
- 我们 8–9s 才出声 vs 原生 2–3s 就讲完 —— **原生永远赢**。这不是偶发调参问题，是链路结构问题。

### A3. 叠音 → 重启的因果链（谨慎表述）

- 代码里**没有任何 reboot/重启调用**；`Last boot reason usb` 更像**外部复位/供电/USB 链路抖动**（也可能是 watchdog 或 audio HAL panic，被归类为 usb 复位）。
- 软件侧最可疑的诱因仍是**音频对象交叠**：我们持有 `MODE_IN_COMMUNICATION` + `VOICE_COMMUNICATION` AudioRecord + AEC + 24k `STREAM_VOICE_CALL` AudioTrack（Java L520-621），而原生 MediaPlayer 在同一窗口内还在写 4.74s 音频 —— 两个播放/录音对象在小米的 HAL 上抢占同一语音通路（VoiceCommunication source + 通话模式 + 24k track 与原生播放混叠）确实是已知类型的 HAL 争用。
- **诚实结论**：不能证明"叠音导致重启"，但"让原生在实时期绝对不出声"同时也是**降低音频并发度**的最直接手段 —— 两条目标同向。这也意味着：**早压原生不只是体验优化，是稳定性收敛。**

---

## B. 最小流程改动（按优先级）

> 标记：**[桥]** = 只改 `scripts/device_wake_bridge.py`/主机侧，部署到 X1 Path B + 拉起桥即可；**[APK]** = 改设备 Java，需要重装音箱。

### P0 —— 桥侧立刻可做（不发版、不装 APK，直接决定本轮是否还叠音）

**P0-1｜在 `on_arbitration_won` 的实时分支立刻 `_suppress_competing_playback()`。**
现状（L3710-3721）只写 appops，等于什么都没压。改成在同一个 `if use_adb and not is_official_alarm_active():` 块里追加一次 `_suppress_competing_playback()`（它自带 alarm 早退 + `_suppress_phonebox_audio` + `media_session dispatch pause`，L1866-1879）。
效果：pause 指令从 wake+3s 提前到 wake+~0.5s（一次 adb shell 往返）。
注意：这条 adb 是同步的（`adb shell` 约 0.3–1s），会略微拉长 `on_arbitration_won` 主流程；建议放**后台线程**但要求在 `arm_device_realtime_native_duplex` 之前 join/等待完成（或者直接同步 —— 我们要的就是"早"）。二选一，但**必须在 arm duplex 之前完成**。

**P0-2｜把 `_release_official_capture_for_realtime` 从 daemon 线程提到 duplex arm 之前同步执行。**
现状（L3212-3218）在后台线程里，且排在 duplex-bootstrap（L3138）之后 → 天然晚。
它只做 `_dismiss_official_speech_ui()` + `_suppress_competing_playback()`，**不碰 MiVpm / arbitration / RECORD_AUDIO / KEYCODE_BACK**（L2090-2106），提前执行没有语义风险。
改法：在 L3113-3121 的 pre-suppress 段之后、duplex-bootstrap 之前**同步**调用一次；后台线程那份可保留为兜底（幂等）。

**P0-3｜补齐"原生播报"的日志识别 —— 当前实时路径是静默漏压。**
`NATIVE_SPEAK_RE`（L232 附近）只认两种形态：`MICO.cap ... SpeechSynthesizer.Speak` 与 JSON `"namespace":"SpeechSynthesizer","name":"Speak"`。PromptSoundPlayer / MediaPlayer / `com.miui.player` / 小爱语音服务的播报日志**一条都匹配不上**。
后果比"少压一次"更严重：`process_logcat_line` 的 native 处理块（L5000-5083）整段被跳过，里面包含实时期唯一的兜底动作（`if our TTS playing → dismiss + suppress_competing`，L5024-5029）。
改法：新增 `_NATIVE_PLAYER_RE`（覆盖 `PromptSoundPlayer`、MediaPlayer 写入回调、`com.miui.player`/小爱相关 tag），在 native 处理块加一个分支：
- 实时中（`is_realtime_session_active()` 或 pending）→ `_ignore_mico_play_audio(f"realtime_native_{kind}")` + `_suppress_competing_playback()` + `_suppress_phonebox_audio()`（scroll 场景再 dismiss）；
- **不要**调 `_block_realtime_call_route_for_native()`（那会 park call route 并 2.5s 后放行，与现有测试 `test_native_speak_during_realtime_suppresses_via_appops_without_parking_call_route` 的既定决策冲突）；
- 沿用现有 3s 限频（`_last_scroll_suppress_at` 模式），避免刷日志反复 adb；
- 正则必须按 tag 精确匹配，避免误命中我们自己的 `AudioTrack`/`MediaPlayer` 日志（我们设备侧用 `AudioTrack` 不用 MediaPlayer，但仍需限定来源 tag）。

**P0-4｜加一次"复压"（re-suppress）。**
原生可能在我们的 pause 之后才起播（它起播在 wake+1~2s）。建议在 `on_arbitration_won` 里追加一个**可取消**的 timer：+1.5~2.0s 再跑一次 `_suppress_competing_playback()`，用来兜住"晚起播"。
实现范式照抄 `_schedule_realtime_call_route_allow`（L2255-2285）：带 epoch 校验、session 结束/官方闹钟/二次唤醒时取消。

**P0-5｜不要动 master_mute。** 保持 realtime 不使用 master_mute（`_realtime_suppresses_master_mute()` L881-900），我们的 `STREAM_VOICE_CALL` / `STREAM_ALARM` 不受影响。注意 `LocalAudioGate`（Java L86-166）走 `audio service 6/7` 的整机 master_mute，会连 `STREAM_ALARM` 一起静掉 —— 这也是官方约束"realtime 不得用 master_mute"的技术原因。

### P1 —— 设备侧（改 APK，要装音箱；决定"能不能抢在原生 2–3s 简答之前"）

**P1-1｜早要 EXCLUSIVE AudioFocus（最关键的一条）。**
现状（Java `runSession` L390-460）：`AudioManager` → **`requestAudioFocus(GAIN_TRANSIENT_EXCLUSIVE, USAGE_VOICE_COMMUNICATION, CONTENT_TYPE_SPEECH)`** → `showRealtimeCallShield()` → WS connect → settle → `setMode(MODE_IN_COMMUNICATION)` → 录音/播放。
顺序本身（Nabu 对齐）是正确的，`tests/test_realtime_nabu_alignment.py::test_android_native_duplex_follows_nabu_lifecycle_order` 也锁死了这个源码顺序 —— **不要打乱它**。
问题在于**触发时刻**：focus 要等 bridge POST `/v1/realtime-duplex/start` 之后才申请，而那次 POST 又排在 host `duplex-bootstrap`（8s timeout 级）之后 → focus 落在 wake+3s，原生早已讲完。
落地方式（择一，建议 (a)）：
- **(a) 新增设备动词 `/v1/realtime-duplex/prepare`**：`SpeakerHttpServer` + `SpeakerApiContract` + `KioskKeepAliveService.MicControl` 增一个 `prepareNativeDuplex(epoch)`，设备端**立刻** `requestAudioFocus(EXCLUSIVE)` + `showRealtimeCallShield()`（非不透明遮罩），随后真正的 `/v1/realtime-duplex/start` **复用同一 focus 请求**（幂等，第二次 request 视为 no-op），`finally` 里仍统一 `abandonAudioFocusRequest`。
  效果：wake+~0.3s 就握住焦点 → 原生若遵守 AudioFocus 协议（多半会 stop/duck），它的播报在起播瞬间就被压住。
- **(b) 把 focus 申请从 worker 线程上移到 `start()` 的同步段**（`DoubaoSeeduplexNativeSession.start()` 里、spawn worker 之前申请），使 arm 的 HTTP 响应返回前焦点已持有。改动更小，但要小心 `start()` 的 single-flight/debounce（L218-294）与失败回滚。

**P1-2｜可选：设备侧原生播报事件（比 logcat 正则更快更准）。**
`AudioManager.registerAudioPlaybackCallback`（Android 11+）可以拿到"当前正在播放的 uid/package"。若判定为系统/小爱包，可向 host 上报 `native_playing` 事件，host 收到即 `media_session dispatch pause` + 复核 appops。这条路比 P0-3 的正则更早（正则要等 logcat 行落盘）。
现状：设备 Java 包里 **没有** MediaSession / MediaController / MediaPlayer 相关引用（grep 无命中），需要新增。

**P1-3｜可选：精准 pause（避免误伤用户音乐）。**
`cmd media_session dispatch pause` 是"暂停当前活跃 MediaSession"，如果用户正在音箱上放歌会被一起停 —— 这触碰"不要抑制用户未同意的东西"的边界。
精准做法：先 `cmd media_session list` / `dumpsys media_session` 取当前 session 的包名，**只有属于 micolauncher/小爱时才 pause**。代价是多一次 adb 往返（~100–300ms），与 P0-1 的"早"存在取舍。
建议：P0 先用无条件 pause（只有一次，窗口很短），P1-3 作为精化。

### P2 —— 时延优化（让"我们接住简答"更快；桥/主机侧）

**P2-1｜砍掉 arm 设备 duplex 之前那次 host 同步往返（最大的一块可压缩时延）。**
现状：bridge 必须先 `POST /api/realtime/device/duplex-bootstrap`（L3138-3147，timeout 8.0s）拿到 duplex body，才能 `arm_device_realtime_native_duplex`（L3153-3156）→ 设备才开始申请焦点。
而 duplex body 的内容（`Config.fromJson` Java L123-151：endpoint/model/voice/api_key + `min_settle_ms`/`idle_timeout_ms`/`max_duration_ms`）是**高度重复、可缓存**的。
改法：设备端缓存最近一次 `Config`（按 endpoint/model/voice 维度），bridge 走"warm config"路径**先 arm 再异步向 host 刷新 config**，把这一次 round-trip 从关键路径上摘掉。
收益：wake→焦点从 ≈3s 降到 ≈0.5s 量级。**这条是"抢答"成立与否的最大杠杆之一。**

**P2-2｜不要再降 `min_settle_ms`。**
`_compute_realtime_min_settle_ms()`（L919-935）在 aivs=127.0.0.1 时已经给到 350ms（默认 1600ms，env `LX04_REALTIME_MIN_SETTLE_MS` 可覆盖）。回环意味着我们的下行会从 127.0.0.1 回来 → 回声会污染上行 16k 采集，settle 是防回声的，**再降会直接毁掉识别质量**。保持 350ms。

**P2-3｜WS `session.created` 等待是第二个固定开销（上限 20s，典型 1–2s）。**
`connectWebSocket` + `sessionSignalLock.wait(250)` 轮询（Java L470-505）。这部分是协议必需的，不动；能压缩的只有 P2-1。

**P2-4｜（可选，需用户拍板）realtime 下是否接受"本地短确认"占位。**
在 wake+0.5s 由设备侧播一句很短的本地说法（例如「我在」/「稍等」），在声场上占位、明确"是我们接住了"。
价值：听感上大幅改善"谁先说话"；而且如果它由设备本地 MediaPlayer 播放，还能顺带把 AudioFocus 握在手里（副作用是好的）。
风险：每次唤醒多一次本地播报 = 用户可感知的行为变更；且本地播报本身不解决"原生抢答"（原生仍可能同时讲）。
→ **列为需张鹏确认的可选项，不作为默认项。**

**P2-5｜小结"更快接住"的可实现幅度。**
即使把 P2-1/P2-3 都做到最好，我们**开口**也只能到 wake+~1.5s（而模型算一句话要 3–8s）。所以真正的解法是**让原生在 wake+0.5s 内就闭嘴**（P0-1/2/4 + P1-1），而不是"我们跑得更快"。这一条要写进实现说明，避免 agy 走"优化时延"方向。

---

## C. 明确不要做的事

1. **不要在 realtime 引入 master_mute。** 会静掉我们的 `STREAM_VOICE_CALL` / `STREAM_ALARM`；`LocalAudioGate` 的 master_mute 走 `audio service 7`，整机静音连官方闹钟一起静。保持 `_realtime_suppresses_master_mute()`（L881-900）与 L434-448 watchdog 的现有行为。
2. **不要回退 079e992 的停止修复。** 停止语义与 duplex 的对称 stop（`stop_device_realtime_native_duplex`）保持不变。
3. **不要改 HOME、不要卸载 Nabu、不要动 aivs 127.0.0.1 回环**（张鹏 17:24「做」授权）。
4. **不要恢复不透明蓝色遮罩。** `ConversationOverlayHelper` 保持 orb 可见、无 overlay（Java L10-42）。
5. **不要把 `_block_realtime_call_route_for_native`（L2288-2323）重新接回实时分支。** 它会 park call route 并在 2.5s 后再放行，与既有决策/测试冲突（`test_native_speak_during_realtime_suppresses_via_appops_without_parking_call_route`）。
6. **不要用 KEYCODE_BACK 退原生界面。** 会打断官方仲裁/唤醒状态；只用 `_dismiss_official_speech_ui()`（L1847-1863，把 PhoneBox orb 页置前）。
7. **不要在官方闹钟优先窗口内做任何压制。** `_ignore_mico_play_audio`（L1272-1277）与 `_suppress_competing_playback`（L1866-1879）已有 `is_official_alarm_active()` 早退，保留并补测试。
8. **不要新增"检测到原生播放就 kill micolauncher"这类粗暴动作。**
9. **不要动 `_realtime_keeps_mico_play_audio_ignored()`（L881-900）这条"实时期间 micolauncher 一直是 ignore"的策略**（含 watchdog L434-448 不允许恢复 allow）—— 这是防止 HAL 重叠的核心不变量。
10. **不要为了"抢答"提前我们自己的下行播放**（如抢在原生前播）。我们 24k track 与原生播放器交叠正是 HAL 风险面；正确方向是"让原生闭嘴"，而不是"我们抢着喊"。

---

## D. 建议改哪些文件 / 函数，测试怎么补

### D1. 桥侧：`scripts/device_wake_bridge.py` [桥，可直接部署 X1 Path B]

| 位置 | 改动 | 备注 |
|---|---|---|
| `on_arbitration_won` 实时分支（L3710-3721） | 追加 `_suppress_competing_playback()`（P0-1）；注册复压 timer（P0-4） | 保持 `is_official_alarm_active()` 守卫 |
| `_start_realtime_handoff_session_impl`（L3113-3218） | `_release_official_capture_for_realtime` 从 daemon 线程改为 **arm duplex 之前同步调用**（P0-2） | 该函数只 dismiss + suppress_competing，不动 MiVpm/RECORD_AUDIO |
| 新增 `_NATIVE_PLAYER_RE` + `process_logcat_line` native 处理块（L5000-5083） | 新增"原生播报"分支：ignore + suppress_competing + suppress_phonebox（scroll 再 dismiss），**不 park call route**，3s 限频（P0-3） | 与现有 `NATIVE_SPEAK_RE` 分支并列，复用其骨架 |
| 新增 `_schedule_realtime_native_resuppress(epoch, delay)` / `_cancel_realtime_native_resuppress()` | P0-4 复压 timer | 照抄 `_schedule_realtime_call_route_allow`（L2255-2285）的 epoch 校验 + 取消范式 |
| `_configure_realtime_native_suppression`（L938-964） | 保持"桥启动就 ignore"不变；可增加一条"启动时记一次 ignore 生效状态"日志，便于现场确认 appops 是否真生效 | 只加日志 |

### D2. 设备侧（APK，需装音箱）[APK]

| 文件 | 改动 |
|---|---|
| `SpeakerApiContract.java`（L33-35 附近） | 新增 `ROUTE_REALTIME_DUPLEX_PREPARE = "/v1/realtime-duplex/prepare"` |
| `SpeakerHttpServer.java`（L306-371 `dispatchRealtimeDuplex`） | 路由 prepare → `micControl.prepareNativeDuplex(epoch)` |
| `KioskKeepAliveService.java`（L197-228 `MicControl` 实现） | 实现 `prepareNativeDuplex` → `WakeSpeechHelper.prepareRealtimeNativeDuplex(...)` |
| `WakeSpeechHelper.java`（L264-318 `armRealtimeNativeDuplex` 附近） | prepare 实现：抢焦点 + `showRealtimeCallShield()`；`armRealtimeNativeDuplex` 复用同一 focus（幂等） |
| `DoubaoSeeduplexNativeSession.java`（L218-294 `start`、L390-460 `runSession` 开头、L780 `abandonAudioFocusRequest`） | 焦点生命周期与 `start()` 对齐：`start()` 同步段申请 focus（方案 b）或接受外部预持有的 focus（方案 a）；`finally` 仍统一 abandon。**保持 Nabu 顺序不变**（焦点 → WS → settle → setMode → …），否则会打破 `test_android_native_duplex_follows_nabu_lifecycle_order` |

### D3. 主机侧

`/api/realtime/device/duplex-bootstrap` 的响应体若要支持"warm config"，需要给 host 端加一个"返回最近一次 config / 允许陈旧 config"的字段（具体字段名由 agy 定）。**优先做桥/设备侧缓存，host 端尽量少动。**

### D4. 测试怎么补（全部沿用现有"monkeypatch `bridge.adb` 收集 cmd 字符串、断言指令序列/顺序"的模式）

**`tests/test_realtime_native_call_route_gate.py`（新增）**
1. `test_arb_won_realtime_branch_suppresses_competing_playback_immediately`：arb_won 之后、handoff 之前，adb 指令里出现 `cmd media_session dispatch pause`（现在**没有**这条断言）。
2. `test_release_official_capture_runs_before_duplex_arm`：扩展现有 `test_handoff_arms_duplex_before_session_start_completes` 的 order list，断言 `_release_official_capture_for_realtime` 在 `arm_duplex` **之前**。
3. `test_native_prompt_sound_player_line_triggers_realtime_suppress`：喂一行 `PromptSoundPlayer ... MediaPlayer ... onCompletion` 风格的日志 → 断言进入 `realtime_native_*` 分支、出现 suppress_competing、且 **call route 未被 park**（`blocks == []`）。
4. `test_realtime_native_resuppress_fires_once_and_is_cancelled_on_hangup`：复压 timer 只触发一次；hangup/闹钟后不再触发。

**`tests/test_realtime_nabu_alignment.py`（新增）**
5. 设备侧焦点时序：断言 focus 申请仍早于 `connectWebSocket`、早于 `setMode(MODE_IN_COMMUNICATION)`（保持 Nabu 顺序）；若走 prepare 路径，额外断言 prepare 请求在 duplex start 之前、且 `finally` 仍 `abandonAudioFocusRequest`。
6. `test_native_prompt_sound_player_not_matched_by_native_speak_re`：断言 `NATIVE_SPEAK_RE` **不匹配** PromptSoundPlayer 行（把"当前漏压"固化成可回归的事实），同时断言新的 `_NATIVE_PLAYER_RE` 匹配。

**`tests/test_mode3_wake_handoff.py`（新增）**
7. `test_official_alarm_blocks_realtime_suppress_on_arb_won`：闹钟激活时，实时分支不得执行 suppress_competing / 不得把 PLAY_AUDIO 设成 ignore（防误伤闹钟）。
8. 扩展既有 realtime 断言：整条 realtime 指令流里**不得出现** master_mute 相关指令（现有 `test_realtime_official_mute_does_not_master_mute_alarm` 可作模板）。
9. `test_stop_symmetry_preserved_after_suppress_changes`：新增压制动作后，`stop` 仍对称停 duplex/mic（守护 079e992 语义不被改坏）。

**判定标准**：以上新增用例必须在**改代码之前**先写成红，再实现到绿（先固化"当前漏压"的事实，例如第 6 条；再固化"改后行为"）。

---

## E. 风险

| 风险 | 评估 | 缓解 |
|---|---|---|
| **误伤官方闹钟/提醒** | 中。`cmd media_session dispatch pause` 暂停的是"当前活跃 media session"，若小米把闹钟也挂在 MediaSession 上会一起暂停 | 复用现有 `is_official_alarm_active()` 早退（L1869-1871）；补测试 7；闹钟路径不变（`_on_official_alarm_detected` 仍强制 `PLAY_AUDIO=allow`） |
| **误伤用户自己的音乐** | 中。speaker 若在放歌，dispatch pause 会停掉 | P0 只在实时唤醒窗口内做一次；P1-3 精准到包名（`dumpsys media_session` 解析）作为精化 |
| **HAL 冲突更糟** | 中偏高。提前抢 EXCLUSIVE focus 会让原生 TTS 在焦点丢失时 stop/duck → 可能"话说半句被掐断"；也可能在双方反复 request/abandon 时形成抢焦点循环 | focus 只抢一次且幂等，session 结束统一 abandon；**不要**在 suppress 逻辑里反复 request focus；先用 P0 观察一轮再上 APK |
| **原生被掐断的爆音/咔哒** | 低中。在原生 MediaPlayer 播放中途 pause，stop 可能产生咔哒 | pause 后留极短 settle（~80–150ms）再让我们的 track 写首帧；我们的首帧本来就在 wake+8s，天然不重叠 |
| **"我们更早开口"反而增加交叠** | 中 | 采纳 C-10：不抢着播，优先"让原生闭嘴"；若采纳 P2-4 的本地短确认，必须由设备本地播放器播（顺带持有焦点），且必须张鹏确认 |
| **重启风险** | 未知。19:03:05 的重启更像外部复位（Last boot reason usb），无法证明与叠音相关 | 灰度：P0 单独上线观察一轮；先取 `dumpsys media_session` / dmesg 证据再决定是否上 APK |
| **新正则误命中** | 中。`MediaPlayer` 字样可能出现在我们自己的日志里 | 正则限定来源 tag（如 `PromptSoundPlayer`、`com.miui.player`），并沿用 3s 限频 |
| **新增 adb 调用拖慢 arb_won / 停止路径** | 低中。每次 `adb shell` ~0.3–1s | 复压放 timer；arb_won 的第一次 suppress 建议同步（我们要的就是早），但要监控 arb_won 总耗时 |
| **与 079e992 停止修复的交互** | 低 | 停止路径不新增压制动作；复压 timer 在 hangup 时取消（测试 4、9） |

---

## F. 三个额外确认（brief 之外）

### 确认 1：PromptSoundPlayer / MediaPlayer 长音频会被现有 `NATIVE_SPEAK_RE` 打到吗？打不到时实时路径会不会漏压？

**答：完全打不到；而且实时期是"静默漏压"，比少压一次更糟。**

- `NATIVE_SPEAK_RE`（L225-268 区域）只有两种形态：`MICO.cap ... SpeechSynthesizer.Speak` 与 JSON `"namespace":"SpeechSynthesizer","name":"Speak"`。它识别的是"**小米语音合成器被请求播报**"，PromptSoundPlayer 走的是 MediaPlayer/AudioTrack 通路，日志里没有 `SpeechSynthesizer.Speak` 字样 → **0 命中**。
- 实时期漏压的连锁后果：
  1. `process_logcat_line` 的 native 处理块整段跳过 → 不执行 `_ignore_mico_play_audio`、不执行 `_suppress_competing_playback`、不 dismiss UI；
  2. 该块里"我们的 TTS 正在播 → dismiss + suppress_competing"（L5024-5029）是**实时期唯一的兜底 pause**，被一起跳过；
  3. 且整个 native 块还有 `in_wake_window` 门槛，就算命中也要落在唤醒窗口内才动作；
  4. 没有任何"我们检测到了但没压"的日志 → 现场完全看不出漏压发生过（这正好解释了"日志没拍到重叠，但用户确实听到叠音"）。
- 结论：**是漏压，必须补正则（P0-3）**；补正则时保持"只 suppress、不 park call route"的既定策略，保持 3s 限频，避免误伤我们的自身日志。

### 确认 2：arb_won 立刻 `_suppress_competing_playback` + 更早 `release_official`，是否足够？还需不需要设备侧更早 AudioFocus？

**答：不够 —— 但两件事互补，必须都做，优先级不同（P0 先、P1 紧跟）。**

- **P0（桥侧）解决"指令发出的时刻"**：把 pause 从 wake+3s（后台线程、晚于 duplex bootstrap）提前到 wake+~0.5s。成本低、只改桥、可立即部署。**但它有两个天花板**：
  - (i) `cmd media_session dispatch pause` **只对注册了 MediaSession 的播放器有效**。若小爱播报是裸 MediaPlayer（PromptSoundPlayer 很可能），这条命令是**空操作**。→ 必须现场用 `dumpsys media_session` 确认播报期间是否存在小爱的 session（见 H-1）。
  - (ii) 即便 pause 有效，仍会撞上"原生在我们的 pause 之后才起播"（原生 wake+1~2s 起播）→ 需要 P0-4 的"复压一次"。
- **P1（设备侧早要 EXCLUSIVE AudioFocus）解决"手段覆盖面"**：焦点是唯一能覆盖**裸 MediaPlayer**的压制手段（前提：厂商播报会请求焦点 —— 需现场确认）。它的价值在于把压制点从 wake+3s 提前到 wake+~0.3s，**正好卡在原生起播之前**，这是"抢答"能不能成立的关键。
- **两者不可互相替代**：只做 P0，若 pause 是空操作则完全无效；只做 P1，若不同时把时序提前，焦点仍要等 host bootstrap 之后才拿得到。**因此 P1 的最优形态是与 P2-1（duplex config 预热）绑定做**，否则 prepare 动词本身也被 host round-trip 卡住。
- 优先级建议：P0-1/2/3/4 → 部署 X1 Path B → 跑一轮实机验证 → 再上 APK（P1-1），两者之间用 H-1/H-2 的现场证据决定要不要做 P1-3 精准 pause。

### 确认 3：怎样在不引入 realtime master_mute、不改 HOME、不卸 Nabu、不回退 079e992 停止修复的前提下，让简答更快被我们接住？

**答：拆成两件事 —— "让原生闭嘴"（决定成败）与 "我们更快"（决定体验），前者靠 P0+P1，后者靠 P2-1。都不触碰你列的四条禁区。**

**(1) 让原生闭嘴（关键路径）**
- P0-1/P0-2：arb_won 即刻 pause + release_official 提前到 arm 之前（wake+0.5s）。
- P0-3/P0-4：识别真实播报 tag 并复压一次（覆盖"晚起播"）。
- P1-1：设备侧 wake+0.3s 抢 EXCLUSIVE AudioFocus（覆盖裸 MediaPlayer）；配合 P2-1 让 wake→焦点从 ≈3s 压到 ≈0.5s。
- 全程不碰 master_mute / HOME / Nabu / aivs 回环 / 079e992 停止语义。

**(2) 我们更快（辅助）**
- P2-1：duplex config 预热/缓存，摘掉关键路径上的 host round-trip（**这是"我们"侧最大的一块可压缩时延**，wake→duplex ready 3s → ~0.5s 量级）。
- P2-2：`min_settle_ms` 保持 350ms，不再降（回环回声保护）。
- 现实预期：即使全部做到，我们**开口**也只能到 wake+~1.5s，而模型说话要 3–8s。**所以"接住简答"最终靠的是"原生在 wake+0.5s 内闭嘴"，不是"我们跑得更快"。**

**(3) 一个需要张鹏拍板的可选项（默认不做）**
- P2-4：realtime 下在 wake+0.5s 由**设备本地**播一句极短确认（例如「我在」）。好处：立刻占住声场、让用户明确知道"是我们接住了"、且本地播放顺带持有焦点；代价：每次唤醒多一次本地播报（可感知的行为变更），且不解决原生抢答本身。
- 建议：**先做 P0/P1/P2-1，实机听一轮，再由张鹏决定要不要加。**

---

## G. 建议实施顺序（给 agy）

1. **步 1 [桥]** P0-1 + P0-2（arb_won 即刻 suppress + release_official 提前到 arm 之前）。→ 部署 X1 Path B，拉起桥，跑一轮。
2. **步 2 [桥]** P0-3（新增 `_NATIVE_PLAYER_RE` 分支）+ P0-4（复压 timer）+ 对应测试（先写红再实现）。
3. **步 3 [桥]** 补证据链：加"appops ignore 是否真生效"的观测日志；现场跑 `dumpsys media_session`（H-1）与焦点观测（H-2）。
4. **步 4 [APK]** P1-1 早要 AudioFocus（prepare 动词或 start 同步段 focus），保持 Nabu 顺序；装音箱验证。
5. **步 5 [主机/桥]** P2-1 duplex config 预热（把 wake→焦点/→duplex ready 的时延压到 ~0.5s）。
6. **步 6 [可选]** P1-3 精准 pause；P2-4 本地短确认（需张鹏确认）。

---

## H. 仍需现场验证的三点（决定方案分支，别跳过）

1. **原生播报期间是否有 MediaSession？** `adb shell dumpsys media_session` 在小爱播报瞬间抓一次。有 → `dispatch pause` 有效，P0 即可见效；无 → 必须靠 P1-1 焦点，P0 只是减少噪声。
2. **micolauncher / PromptSoundPlayer 播报时是否 requestAudioFocus？** 抓 `dumpsys audio` / logcat 的 focus 变化。是 → P1-1 有效；否 → 焦点方案对原生无效（我们仍可用焦点保护自己不被抢），需要另找压制手段（例如 `cmd audio` 层的 stream 音量**定向**压制 STREAM_MUSIC/系统提示音，而不是整机 master_mute —— 但这属于新增抑制面，需用户同意）。
3. **19:03:05 的重启到底是 usb/供电/主机侧，还是音频 HAL？** 看 `dmesg -T | tail` / `last_kmsg` / panic 记录。`Last boot reason usb` 强烈指向外部复位 —— **请先纠正一个认知**：不要默认"叠音导致重启"。即便如此，"让原生闭嘴"仍然是降音频并发度的正确方向。

---

## I. brief 六条缺口 → 本结论对照表

| brief 缺口 | 对应结论 |
|---|---|
| 1. 实时期不立刻 `_suppress_competing_playback()` | **B / P0-1**（+ P0-4 复压） |
| 2. `_release_official_capture_for_realtime` 后台延后 | **B / P0-2** |
| 3. `PLAY_AUDIO=ignore` + aivs 回环挡不住 PromptSoundPlayer | **A1**（appops 语义 + 本地播报不走 aivs）+ **B / P0-3**（补正则） |
| 4. 设备侧 AudioFocus 申请太晚 | **B / P1-1**（+ P2-1 预热让"晚"变成"不晚"） |
| 5. 我们介入晚（3s→8–9s） | **A2**（时间线）+ **B / P2-1**；并指出真正的解法是"让原生闭嘴"而非"我们更快" |
| 6. 实时不用 master_mute | **C-1**（含 `LocalAudioGate` 静掉 STREAM_ALARM 的技术原因）+ **E** 风险表 |
