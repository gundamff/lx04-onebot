# LX04 实时链路一周修改只读审查报告（`6c3f0e3` → `f8bdc39`）

- **审查对象**：`D:\gits\lx04-onebot-src`（`main`，HEAD `f8bdc39`，2026-12-07 ~ 2026-12-12）
- **审查性质**：纯只读审查（未改任何代码、未 commit/push、未触碰设备、未读取任何密钥文件）
- **对照基线**：Nabu 接管版反编译源码（`_runtime-logs/nabu-apk/decompiled-takeover`）与共存版源码（`decompiled-coexist`）、`docs/nabu-audio-chain.md`、`_runtime-logs/nabu-flow-compare-20261210/flow-compare.md`、`_runtime-logs/cursor-native-conflict-reboot-20261210.log`、`_runtime-logs/cursor-mute-race-20261212.log`

---

## 0. 核心结论先行

1. **本周实机整机重启（含 2026-12-12 09:38 与 09:59 两次重启）不是孤立偶发，也不是 `f8bdc39` 后“供电/USB 巧合”，而是本周多次叠加补丁把实时音频链路推入了与原生小爱/MTK Audio HAL 高概率撞车的架构死胡同。**
2. **最致命的 5 个现存代码根因（均已从当前 HEAD `f8bdc39` 源码证实）**：
   - **根因 A（完全缺失音频焦点抢占）**：Nabu 接管版/共存版在收到唤醒后的第一步就是申请 `AudioFocusRequest(AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE, USAGE_VOICE_COMMUNICATION, CONTENT_TYPE_SPEECH)`，且全 APK **零次**调用 `appops PLAY_AUDIO`、`master_mute`、`media_session pause`；而我们的实时链路**从未申请 `AudioFocus`**，把 Path B 轮次对话的 `master_mute` / 90s 看门狗 / `PLAY_AUDIO ignore` 硬嫁接到实时通话上。
   - **根因 B（`757e499` 在 `[TtsCard]: onWakeup` 后 0.35s 抢切通话模式 — 直击 09:59 现场）**：`[TtsCard]: onWakeup` 是原生「我在」**刚开始播**的信号，不是播完信号。`scripts/device_wake_bridge.py:4545-4559` 看到该行后主动把 1.6s 保护窗缩成 **0.35s**，在既无 `AudioFocus` 又无 `master_mute`（`f8bdc39` 已禁用）的情况下，09:59:00 刚收到应答、09:59:01 就直接 `setMode(MODE_IN_COMMUNICATION)` + `AudioRecord(7)` + `AEC`，正面撞上正在播放的原生「我在」HAL 图，同一秒重启。
   - **根因 C（`0a05f2b` 破坏会话停止链路 — 音箱端永不退出通话模式）**：`scripts/device_wake_bridge.py:2885, 2965` 在本机 duplex 启动成功后跳过 `_start_realtime_mic_uplink()`，导致 `_realtime_mic_uplink` 恒为 `None`；随后 `_finish_realtime_handoff_to_standby`（`2410` 行）和 `hangup_to_standby`（`3210` 行）调用 `_stop_realtime_mic_uplink()` 时直接空过，且**全仓 Python 代码对 `/v1/realtime-duplex/stop` 和 `/v1/realtime-mic/stop` 的调用次数为 0**！结果第一轮挂断后，音箱端永远卡在 `MODE_IN_COMMUNICATION` + `AudioRecord(7)` + `DoubaoSeeduplexNativeSession` 存活状态，直接污染下一次唤醒。
   - **根因 D（`96c3e22` 本机 duplex 懒创建 `AudioTrack` 且丢掉 `call_route` 门控 — 直击 09:38 现场）**：`DoubaoSeeduplexNativeSession.java:386-445` 丢弃了 `7cb67bf` 的 `realtimeCallRouteHeld` 门控，不在 `setMode(3)` 后同步预建 `24k STREAM_VOICE_CALL AudioTrack`，而是拖到首包云端音频到达（09:38:50，原生媒体流刚于 09:38:46 播完的敏感窗口）才临时建轨；并且 `call_route` 停车（`leaveRealtimeCallRoute`）时不仅不释放 `track`，反而 `interruptResponse() -> flushTrack()`（`457` 行）重新执行 `t.play()`，跨模式/跨线程无锁操作 `AudioTrack`。
   - **根因 E（`e4a5db9` 引入 `speaking` 死锁 + 双端高频 `am start` 风暴，叠加 `f8bdc39` 未补全的静音/看门狗漏洞）**：`DoubaoSeeduplexNativeSession.java:457, 573-594` 中 `flushTrack()` 末尾调用 `t.play()`，导致首句出声后 `isDownlinkAudible()` 永远为 `true` → `orb_state` 永锁 `"speaking"` → `host_session.py:438-439` 每次遥测都取消 idle timer（60s 空闲永不触发）；同时端侧每 1.8s + 桥端每 3s 两次反复 `startActivity`/`am start` PhoneBox；`scripts/device_wake_bridge.py:416-424` 的 90s 静音看门狗回调（09:38:22 元凶）与 `4601` 行（pending 期间仍 `master_mute`）均未修复；`WakeSpeechHelper.java:875-886` 仍残留 `25365ad` 的 24 倍软增益放大底噪。
3. **结论建议**：**停止在当前“桥端 ADB 定时闸门 + Path B 静音状态机 + 割裂的 `WakeSpeechHelper`/`DoubaoSeeduplexNativeSession`”上继续打局部补丁。** 应以 Nabu 接管版流程为模板做一次**流程级重构**：实时模式彻底剥离 Path B 静音/看门狗体系、把唤醒识别与单飞互斥下沉到音箱端、先抢 `AudioFocus(AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE)` → 再连豆包 WS 等 `session.created` → 再原子化建立 `setMode(3)` + `AudioRecord(7)` + `AEC` + `24k STREAM_VOICE_CALL AudioTrack`（非阻塞队列播放）→ 结束对称逆序释放并归还焦点；UI 侧保留 PhoneBox 表情球/桌宠（绝不加不透明蓝罩），改事件驱动按需拉前台。

---

## 1. 逐个提交审查（`6c3f0e3` → `f8bdc39`）

> 范围覆盖全部 28 个指定提交，并一并纳入同周期内影响音频/实时链路的 `19e3c4d` 与 `91eb828`（其余纯文档/UI 提交 `983529e`、`a1e8396`、`298cfe8`、`b2b105c` 不触及音频/静音/播放，不展开）。
> 风险标注：`🔴 严重引入/放大`、`🟠 中度/埋下隐患`、`🟡 局部/已被覆盖`、`🟢 改善/无负面影响`。

| # | Commit | 日期 | 核心改动摘要 | ①整机重启 | ②静音竞态 | ③原生音频冲突 | 关键证据（文件 / 函数 / 行） | 处置建议 |
|---|---|---|---|---|---|---|---|---|
| 1 | `6c3f0e3` | 12-07 | 建立 Mode 3 唤醒交接骨架：宿主机 `RealtimeHostSession` + `SpeakerAlarm` 下行 + `ACTION_START_REALTIME_MIC` 连续麦 | 🟢 未直接触发（未进通话模式） | 🟠 实时交接直接复用 Path B `on_arbitration_won` 与 1.5s `post_wake_ack` 静音体系，埋下全部后续竞态根源 | 🟠 `ARB_WON` 一赢即抢麦（`MIC`/`VOICE_RECOGNITION`），无 `AudioFocus` | `scripts/device_wake_bridge.py` (`start_realtime_handoff_session`, `on_arbitration_won`); `WakeSpeechHelper.java` (`startRealtimeMicUplink`); `playback.py` | 保留 Mode 3 配置/状态骨架，**剥离** Path B 静音耦合 |
| 2 | `19e3c4d` | 12-07 | *（额外纳入）* 早反馈 thinking 与可取消垫词播报 | 🟢 无 | 🟢 仅作用于 Path B 轮次与 host playback | 🟢 无新增实时冲突 | `src/lx04_onebot/early_feedback.py`; `scripts/device_wake_bridge.py` (`_cancel_early_filler`) | **保留**（服务 Path B 轮次） |
| 3 | `ce07a18` | 12-07 | v0.2.0 版本号与发布说明 | 🟢 无 | 🟢 无 | 🟢 无 | `build.gradle`, `pyproject.toml`, `src/lx04_onebot/__init__.py` | **保留** |
| 4 | `ab9e244` | 12-08 | 统一桌面会话壳、停止 API、`LocalAudioGate.ensureUnmutedForPlayback` + 100ms 播前 settle | 🟢 无 | 🟢 改善 Path B 轮次 TTS 首字吞音；但 `stop_active_turn_on_bridge` 未覆盖实时会话 | 🟢 无新增实时冲突 | `LocalAudioGate.java:71-80`; `WakeSpeechHelper.java:2715-2745`; `scripts/device_wake_bridge.py:615-667` | **保留**（服务 Path B 轮次） |
| 5 | `e8be025` | 12-08 | 允许 `/` 序列号；官方 ASR final 发 `/commit`；去 `speech_started` 误打断；加 12s/25s `_downlink_watch_loop` | 🟢 无 | 🟢 无 | 🟡 空 commit 策略已被 `1599241` 覆盖 | `src/lx04_onebot/realtime/doubao_seeduplex.py`; `host_session.py` (`_downlink_watch_loop`); `runtime.py` (`_SAFE_DEVICE_SERIAL_RE`) | 保留序列号正则与防误打断 |
| 6 | `f7b0094` | 12-08 | 官方 ASR 文本注入 Seeduplex；将 `AudioRecord.stop/release` 移出主线程；新增 `uplink.py` 20ms 切帧 | 🟢 无 | 🟢 无 | 🟡 文本注入在 `1599241` 废弃；主线程解耦有益 | `KioskKeepAliveService.java:503-529`; `WakeSpeechHelper.java`; `src/lx04_onebot/realtime/uplink.py` | 保留异步释放与 `uplink.py` |
| 7 | `1599241` | 12-08 | 废弃官方 ASR 文本注入；实时 handoff 拒绝 `micolauncher RECORD_AUDIO` + 发 `KEYCODE_BACK`；采麦重试 600×100ms | 🟢 未直接触发 | 🟢 无 | 🟡 强杀原厂识别路线（已被 `bb45766` 撤销） | `scripts/device_wake_bridge.py` (`_suppress_official_record_audio`, `_release_official_capture_for_realtime`) | 保留“不注入官方 ASR”原则；清理遗留空壳 |
| 8 | `91eb828` | 12-08 | *（额外纳入）* 将 loopback `127.0.0.1` 重写为宿主机 LAN IPv4，确保音箱 HTTP 可达 | 🟢 无 | 🟢 无 | 🟢 无 | `scripts/device_wake_bridge.py` (`_device_reachable_service_origin`); `KioskKeepAliveService.java:514-524` | **保留** |
| 9 | `189f274` | 12-08 | `KEYCODE_BACK` 挪后台；首帧 PCM 时在 `poll` 中解 `master_mute` | 🟢 无 | 🟠 与 1.5s `post_wake_ack` 定时器形成双线竞态（先解后被静） | 🟠 解静音后若原厂未停则直接叠音 | `scripts/device_wake_bridge.py:2485-2496` (`poll_realtime_session_status`) | **重做/移除**（实时不应碰 `master_mute`） |
| 10 | `60f2cd9` | 12-08 | 引入音箱 HTTP `/v1/realtime-mic/start\|stop`（:8876）+ 常驻采麦线程；实时期 `_engage_official_mute` 不再设 `master_mute`；二次唤醒 `_stop_realtime_mic_uplink(use_adb=False)` | 🟠 二次唤醒不向设备发 stop，且 HTTP + Intent 双通道并存埋雷 | 🔴 仅查 `is_realtime_session_active()` 漏掉 pending 窗口，直接制造 `post_wake_ack` 90s 静音竞态 | 🔴 放弃 `master_mute` 后只靠 `PLAY_AUDIO ignore` 压原厂，无 `AudioFocus` | `SpeakerHttpServer.java`; `WakeSpeechHelper.java:237-249`; `scripts/device_wake_bridge.py:1435-1444, 2797, 3346` | 保留 :8876 HTTP 通道思路；**删除**双通道并存与 Path B 静音耦合 |
| 11 | `5bba296` | 12-08 | `AndroidManifest.xml` 去掉 API 34 的 `microphone` FGS type，仅保留 `dataSync` | 🟢 无 | 🟢 无 | 🟢 无 | `device/android-webview-kiosk/app/src/main/AndroidManifest.xml:85` | **保留** |
| 12 | `04b6e16` | 12-08 | 宿主机 preroll arming；首帧即 unmute Seeduplex；本地 750ms 静默强 commit | 🟢 无 | 🟡 `poll` 里见 `user_speech_seen` 再解一次静音（补丁叠补丁） | 🟢 无新增冲突 | `src/lx04_onebot/realtime/host_session.py`; `runtime.py`; `scripts/device_wake_bridge.py:2484-2485` | host 备用模式可留，device_native 路径不依赖 |
| 13 | `2edd031` | 12-08 | 桥端持久化 `_wake_epoch`；设备端 idle 后允许小 epoch reclaim，STOP 精确匹配 epoch | 🟢 无 | 🟢 无 | 🟢 无 | `WakeSpeechHelper.java:360-371, 1103-1112`; `scripts/device_wake_bridge.py:284-299` | 若下沉状态机到端侧则可大幅简化 |
| 14 | `7569e51` | 12-08 | `SpeakerAlarm` 320ms auto-flush；忽略空 `response.done`；ASR delta 按快照处理；400 缓冲回放 | 🟢 无 | 🟢 无 | 🟢 无 | `WakeSpeechHelper.java:901-927`; `host_session.py`; `playback.py` | host 侧协议修补保留 |
| 15 | `25365ad` | 12-08 | `SIGSTOP MiVpmService`（后撤）；在设备端与宿主机加 **24x 软增益**（peak 40~1200 拉到 9000） | 🟢 无直接重启 | 🟢 无 | 🔴 **至今残留**：`WakeSpeechHelper.java:875-886` 把安静底噪放大 24 倍成 peak=9000 噪音发给豆包，且 `captureRate!=16000` 时数组越界 | `WakeSpeechHelper.java:867-886`; `host_session.py` (`_pcm16_soft_gain`) | **立即回退/删除**设备端 24x 软增益 |
| 16 | `5b8f67e` | 12-08 | 为 `SIGSTOP MiVpm` 加多处恢复兜底、50s `no_speech`、120s/300s `stall_watchdog` | 🟢 无直接重启 | 🟢 无 | 🟡 `REALTIME_STALL_BUSY_SECONDS=300` 配合 `e4a5db9` bug 会挂死 5 分钟；大量 MiVpm 死代码残留 | `scripts/device_wake_bridge.py:139-148, 2533-2594` | 清理 MiVpm 死代码；超时改由端侧 45s/900s 主控 |
| 17 | `21b5c40` | 12-09 | PhoneBox 桌宠/表情球待机布局统一 + 44 种丰富表情通道 | 🟢 无 | 🟢 无 | 🟢 无 | `src/lx04_onebot/web/expressions.py`; `phonebox/dsh_pet.py`; `phonebox/client.py` | **保留** |
| 18 | `9bf1f77` | 12-09 | 改为 `stop mivpm` / `start mivpm` 释放 AudioIn（已于 `bb45766` 撤回） | 🟢 已被撤回 | 🟢 无 | 🟡 破坏唤醒与就近仲裁（已撤回） | `scripts/device_wake_bridge.py` (`_pause_mivpm_for_realtime_mic`) | 已撤回，清理残留恢复钩子 |
| 19 | `bb45766` | 12-09 | **保留 MiVpm**、不再 `RECORD_AUDIO ignore`、不再发 `KEYCODE_BACK`；实时采麦仅用 `VOICE_COMMUNICATION`（源 7） | 🟠 切入与 MiVpm 并存的源 7 路径（方向正确，但缺配套焦点与时序） | 🟢 无 | 🔴 移除 `RECORD_AUDIO ignore` + `BACK` 后，原厂每次唤醒都会完整跑完云端 ASR→TTS→ScrollText，仅靠 `PLAY_AUDIO ignore` 压不住 | `WakeSpeechHelper.java:88-90`; `scripts/device_wake_bridge.py:1825-1865` | **保留**“不杀 MiVpm + 源 7”方向，但必须补齐 `AudioFocus` |
| 20 | `0dae8bb` | 12-09 | 新增 `MODIFY_AUDIO_SETTINGS`、`enterRealtimeCallRoute()`（`MODE_IN_COMMUNICATION` + `speakerphone`）+ `AEC` + `leaveRealtimeCallRoute()` | 🔴 **引入通话模式 HAL 状态**：在无 `AudioFocus`、未等原厂结算、未建下行轨时直接进 `MODE_IN_COMMUNICATION` + `AEC` | 🟢 无 | 🔴 通话模式叠加原厂唤醒音/云端 TTS + MiVpm 采集，触发 MTK HAL/EchoRef 冲突 | `AndroidManifest.xml:20`; `WakeSpeechHelper.java:954-1078` | 保留 `MODE_IN_COMMUNICATION` + `AEC` 原子能力，**重做进入时机与一体化封装** |
| 21 | `aff4d22` | 12-09 | 新增 `speaker_stream`（`GET /api/realtime/speaker`）与设备侧 `lx04-realtime-speaker` 线程的 `24k STREAM_VOICE_CALL AudioTrack` | 🔴 **凑齐整机重启三要素**（`MODE_IN_COMMUNICATION` + 源 7 + `24k STREAM_VOICE_CALL`），且与采麦分处两线程异步开轨、不检初始化状态 | 🟢 无 | 🔴 24k 通话下行与原厂媒体流共用 MTK 输出/EchoRef 图，叠加即 `audio@2.0-service-mediatek` SIGSEGV | `WakeSpeechHelper.java:490-731`; `src/lx04_onebot/realtime/playback.py` (`SpeakerStreamRealtimePlaybackSink`) | 24k `STREAM_VOICE_CALL` 方向保留，**废除**分线程异步建轨 |
| 22 | `7cb67bf` | 12-09 | `runRealtimeSpeakerLoop` 等 `realtimeCallRouteHeld` 再开轨，校验 `STATE_INITIALIZED` 并 try/catch 保护 | 🟡 只防 Java 进程崩，不解决 HAL 整机重启；且在 `96c3e22` 切本机 duplex 后**完全失效** | 🟢 无 | 🟡 无实质缓解 | `WakeSpeechHelper.java:509-635` | 思路吸收到新的一体化引擎中 |
| 23 | `757e499` | 12-10 | 新增 `/v1/realtime-mic/call-route` 闸门：arm 后默认等 1.6s；看到 `[TtsCard] onWakeup` 后压播放并 **0.35s 放行**；原生 Speak/ScrollText 时 park 2.5s 再放行 | 🔴 **短期缓解但埋下 09:59 直接致死点**：① `[TtsCard] onWakeup` 是「我在」刚开始播，缩短到 **0.35s** 直接一头撞死在原生「我在」上；② 原生 Speak 时 `park` 拆模式 2.5s 后不管原生播完没就盲目重进；③ `openAudioRecordWithRetryInternal` 不检 `realtimeCallRouteAllowed` | 🟠 叠加异步 `PLAY_AUDIO ignore` + `media_session pause` | 🔴 跨 ADB 读 logcat 同步阻塞导致 Speak/ScrollText 检测晚 18–30s（`flow-compare.md`），闸门动作永远错拍 | `scripts/device_wake_bridge.py:150-160, 1980-2084, 4545-4635`; `WakeSpeechHelper.java:150, 401-419, 787-816` | **彻底回退/重做**（废除桥端定时闸门与 park/unpark，按 Nabu 走焦点+WS后原子进模式） |
| 24 | `2ad273a` | 12-10 | `session/start` 后台并行；`wake_ack=suppress` 用 0.35s 快放行；失败撤销闸门；采麦改 **20ms（320 sample）**、闸门轮询 50ms | 🟠 `_schedule_realtime_call_route_allow` 先于 `_realtime_session_active=True` 调度，若 0.35s 到达时 session 未就绪则静默丢弃放行；并发化反而更偏离 Nabu 串行时序 | 🟠 拉长了 `session/start` pending 竞态窗 | 🟠 0.35s 快路径未验证原厂是否真正静默 | `scripts/device_wake_bridge.py:1965-2045, 2850-2920`; `WakeSpeechHelper.java:100-104, 842-846` | **保留** 20ms 帧长；**重做**并行交接流程 |
| 25 | `30c7f47` | 12-10 | `armRealtimeMicUplink` 同 epoch 重 arm 时保留 `realtimeCallRouteAllowed` | 🟢 修补双通道延迟 Intent 覆盖闸门导致的 16–19s 停车 | 🟢 无 | 🟢 无 | `WakeSpeechHelper.java:374-387` | 属双通道历史症状补丁，重构后自然消亡 |
| 26 | `96c3e22` | 12-10 | 音箱端新增 `DoubaoSeeduplexNativeSession`（OkHttp 直连豆包 WS + 24k 下行）、`/v1/realtime-duplex/start\|stop`、不透明全屏 2038 蓝罩、宿主机 `DeviceNativeDuplexRealtimeBackend` | 🔴 **大幅放大重启风险**：① `ensureTrack()` **懒创建** `AudioTrack` 且丢掉 `realtimeCallRouteHeld` 门控；② `call_route` park 时不释放 `track` 反调用 `flushTrack() -> play()`；③ HTTP 线程与 OkHttp 线程无锁并发读写 `track` 且回调线程 `WRITE_BLOCKING`；④ 仍未申请 `AudioFocus`；⑤ 桥端未接 `/v1/realtime-duplex/stop` | 🟠 `appendPcm` 无条件设 `userSpeechSeen=true`（`189` 行）；仍同时发旧 Intent 导致冲突 | 🔴 09:38 现场核心推手（原生播完后懒建 24k 通话轨撞车）；不透明蓝罩违背产品约束 | `DoubaoSeeduplexNativeSession.java:189, 210-223, 359-478`; `WakeSpeechHelper.java:262-315, 411-416`; `scripts/device_wake_bridge.py:2086-2116, 2868-2886` | 保留“音箱直连豆包 WS”方向；**重写** `DoubaoSeeduplexNativeSession` 音频生命周期与线程模型 |
| 27 | `208d853` | 12-11 | 修正 `AudioTrack.STREAM_VOICE_CALL` → `AudioManager.STREAM_VOICE_CALL` 编译错误 | 🟢 编译修复 | 🟢 无 | 🟢 无 | `DoubaoSeeduplexNativeSession.java:5, 430` | **保留** |
| 28 | `0a05f2b` | 12-11 | 本机 duplex 启动成功时，桥端跳过 `_start_realtime_mic_uplink`；APK 忽略重复 `armRealtimeMicUplink` | 🔴 **灾难性回归！彻底打断会话停止链路**：跳过 `_start_realtime_mic_uplink` 后 `_realtime_mic_uplink` 恒为 `None`，挂断时 `_stop_realtime_mic_uplink` 空过，且桥端 0 处调用 `/v1/realtime-duplex/stop` → **通话挂断后音箱永不退出 `MODE_IN_COMMUNICATION`、永不释麦/释轨/关 WS**，严重污染二次唤醒！ | 🟠 端侧音频态与桥端状态机彻底脱节 | 🔴 待机与二次唤醒期间通话模式常驻残留，直接与原生唤醒音/TTS 叠撞 | `scripts/device_wake_bridge.py:2327-2356, 2410, 2885, 2965, 3210`; `WakeSpeechHelper.java:334-339` | **立即重做**（彻底删除寄生关系，建立独立对称的 duplex start/stop 生命周期） |
| 29 | `e4a5db9` | 12-11 | 移除不透明蓝罩；端侧每 1.8s + 桥端每 3s 两次循环拉 PhoneBox 到前台；遥测驱动表情球/桌宠并 arm idle timer | 🟠 **① `speaking` 永锁 bug**：`response.output_audio.done` 调 `flushTrack()` 末尾又 `t.play()`，导致 `isDownlinkAudible()` 恒 `true` → `orb_state` 永锁 `speaking` → 60s idle 永不触发；**② 高频 `startActivity`/`am start` 风暴**（每 3s 约 3 次）加重 AMS/WindowManager/ADB 抖动 | 🟢 无直接静音竞态 | 🟠 无法正常 60s 挂断，通话态被迫滞留长达 300s，放大碰撞窗口 | `DoubaoSeeduplexNativeSession.java:370-376, 447-460, 573-594`; `ConversationOverlayHelper.java:14-29`; `scripts/device_wake_bridge.py:2671-2676`; `host_session.py:431-439` | **保留**“无蓝罩 + 遥测驱动 PhoneBox 表情球”；**回退**高频轮询拉前台并**修复** `speaking` 判定 |
| 30 | `f8bdc39` | 12-12 | 新增 `_realtime_handoff_pending_epoch`，阻止 `post_wake_ack` 在 pending 期设 `master_mute` | 🔴 治标未治本：移除了意外静音屏蔽后，暴露了 09:59 现场 `onWakeup -> 0.35s 强切通话模式` 正面撞原生「我在」立即重启 | 🟠 **仍漏 4 处竞态**：① `4601` 行原生 Speak/ScrollText 未查 pending；② `416-424` 行 90s 看门狗无条件恢复 `PLAY_AUDIO allow`；③ `3356` 行首次未缓存时 `handoff_will_start=False`；④ `4545/4676` 行未查 pending | 🔴 实时期既无 `AudioFocus` 又无有效抑制，原厂继续正常发声 | `scripts/device_wake_bridge.py:416-424, 778-800, 1435, 3356-3378, 4545, 4601, 4676` | **重构后废除**（实时模式彻底不走 Path B 静音管线，不再需要 pending 补丁） |

---

## 2. 保留 / 回退 / 重做总清单

| 分类 | 具体项（附 commit / 代码位置） | 理由 |
|---|---|---|
| **明确保留** | `5bba296`（API 27 FGS 仅 `dataSync`）、`91eb828`（LAN IPv4 重写）、`21b5c40`（PhoneBox 桌宠/表情球与 44 表情）、`ab9e244` & `19e3c4d`（Path B 轮次 TTS 防吞音与早反馈）、`bb45766` 的核心原则（保留 MiVpm、`VOICE_COMMUNICATION` 源 7）、`2ad273a` 的 20ms 帧长、`96c3e22`+`208d853` 的“音箱直连豆包 WS”方向、`e4a5db9` 的“不画不透明蓝罩、展示 PhoneBox 表情球/桌宠”方向 | 经实机或逻辑验证正确，且符合全部产品边界（HOME 不变、不卸 Nabu、不破 Path B 轮次、保留桌宠/表情球）。 |
| **立即回退 / 清理** | ① `25365ad` 残留的设备端 24x 软增益（`WakeSpeechHelper.java:875-886`）；<br>② `25365ad`/`5b8f67e`/`9bf1f77` 残留的 MiVpm `SIGSTOP`/`stop mivpm`/`start mivpm` 兼容壳；<br>③ `757e499`/`2ad273a`/`30c7f47` 的桥端 `/v1/realtime-mic/call-route` 定时闸门、0.35s `native_tts_wakeup_ack` 抢跑、2.5s 盲目 `park/unpark`；<br>④ `e4a5db9` 的 1.8s 端侧 + 3s 桥端双循环 `startActivity`/`am start`；<br>⑤ 实时模式对 Path B `master_mute` / `LocalAudioGate` / `AudioServiceMuteGuard` / `post_wake_ack` / `PLAY_AUDIO` 动态切换的全部耦合（`60f2cd9`/`189f274`/`f8bdc39`） | 这些改动要么是已被推翻方案的死代码，要么是直接制造 09:38 / 09:59 重启、静音竞态、底噪放大和 AMS 抖动的根源。 |
| **流程级重做** | ① **唤醒检测与单飞互斥**（对齐 Nabu `pq0` + `oq0`，下沉音箱端本机 logcat，等 `WAKEUP_NORMAL` → 2s 内 `[TtsCard]: onWakeup`，通话中忽略二次唤醒）；<br>② **音频焦点与原生压制**（对齐 Nabu `lq0`，申请 `AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE` + `USAGE_VOICE_COMMUNICATION`，焦点丢失即安全退出）；<br>③ **一体化本机 duplex 音频引擎**（对齐 Nabu `el` + `dl/cl/zk`：先连 WS 等 `session.created` → 再原子化 `setMode(3)` + `AudioRecord(7)` + `AEC` + 同步预建 `24k AudioTrack.play()` → 独立非阻塞播放线程 → 端侧 45s/900s 超时 → 严格逆序释放并 `abandonAudioFocus`）；<br>④ **事件驱动 PhoneBox 前台协同**（仅开始时与检测到 ScrollText/失焦时按需拉回） | 解决 `0a05f2b` 永不停、`96c3e22` 懒建轨与并发无锁、`e4a5db9` `speaking` 死锁、`757e499` 0.35s 撞车与桥端 18–30s 滞后等系统性问题，不是局部修补能兜住的。 |

---

## 3. 我们当前流程（`f8bdc39`）vs Nabu 接管版 全量差异对照

> 以下 Nabu 接管版行为均已逐行核对 `_runtime-logs/nabu-apk/decompiled-takeover` 源码（并交叉核对 `decompiled-coexist` 及全量关键字检索：在整包源码中 `appops`、`PLAY_AUDIO`、`setMasterMute`、`setStreamMute`、`setStreamVolume`、`media_session`、`ScrollText` 均为 **0 命中**）。

| 维度 | Nabu 接管版（反编译源码实证） | 我们当前实现（HEAD `f8bdc39` 源码实证） | 差异影响评估 |
|---|---|---|---|
| **1. 唤醒事件来源与读日志位置** | 音箱本机 `SpeakerService` 启 `ProcessBuilder("logcat","-b","main","-v","raw","-T",now,"VpmService:I","MICO.speech:D","*:S")`（`pq0.java:182`）。零 ADB 往返、零阻塞。 | 电脑桥 `adb logcat -v threadtime` 读全量日志，且 `process_logcat_line` 内同步执行 `on_arbitration_won`、多条 `adb`、HTTP 阻塞（`device_wake_bridge.py:4542, 4889`）。 | 桥端处理 logcat 经常滞后 **18–30s**（`flow-compare.md` 实证），导致所有基于 logcat 的时序门控全面错拍。 |
| **2. 唤醒触发条件** | 两段严格匹配（`pq0.java:138-166`）：先见 `notify, from(1)=MDSPPECH, msg(0)=WAKEUP_NORMAL` 记时；若见 `from(0)=VPM` / `WAKEUP_CANCEL` / `msg=5009` 则取消；必须在 **0~2000ms** 内见到 `[TtsCard]: onWakeup, isVoiceWakeup=true, mute=false` 才触发启动。 | 只要见到 `MDSPPECH.*WAKEUP_NORMAL`（`ARB_WON`）就立刻触发 `on_arbitration_won` 启动整套 handoff（`device_wake_bridge.py:216, 4542`）；`[TtsCard]: onWakeup` 反被用来**提前缩短**通话模式等待到 **0.35s**（`4545-4559`）。 | 我们把 Nabu “确认有效唤醒的起点”误改成了“立刻抢进通话模式的催命符”，直接触发 09:59:01 碰撞重启。 |
| **3. 原生出声 / 原生 TTS 压制机制** | **唯一机制：Android 规范音频焦点**（`lq0.java:219-233`，共存版 `br0.java:161-173` 同）：`AudioFocusRequest.Builder(4 /* AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE */)` + `AudioAttributes(usage=2 /* VOICE_COMMUNICATION */, contentType=1 /* SPEECH */)`。若 `requestAudioFocus != 1` 则直接放弃；若通话中收到 `AUDIOFOCUS_LOSS (-1)` 则立即取消通话。**不调用 `appops` / `master_mute` / `media_session`**。 | **实时链路 0 次调用 `requestAudioFocus`**！完全依赖电脑 ADB 异步下发 `cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore` + `cmd media_session dispatch pause`，且在 `60f2cd9`/`f8bdc39` 禁用 `master_mute`。 | **核心架构差距**。09:38 实机已证实：没有 `AudioFocus` 时，即使设了 `PLAY_AUDIO ignore`，原厂仍完整播完 7s 媒体流云端回答；09:59 证实对已启动的「我在」同样无效。 |
| **4. `PLAY_AUDIO allow/ignore` 与看门狗恢复** | **完全不使用**（全包 0 命中）。官方闹钟天然不受影响，不存在看门狗反向恢复竞态。 | Path B 为保官方闹钟，在空闲与 `AudioServiceMuteGuard` 90s 看门狗回调 `_on_mute_guard_watchdog()`（`device_wake_bridge.py:416-424`）无条件恢复 `PLAY_AUDIO allow`，且不检查实时会话是否活跃。 | 09:38:22 90s 看门狗直接把 `PLAY_AUDIO` 放回 `allow`，叠加 `PLAY_AUDIO` 本身对媒体流拦截不可靠，导致原厂答复长驱直入。 |
| **5. `master_mute` 门控** | **完全不使用**（全包 0 命中）。 | 实时交接寄生在 Path B `on_arbitration_won` 内，共享 `LocalAudioGate`（90s 看门狗）和 `AudioServiceMuteGuard`（90s 看门狗）。虽经 `60f2cd9`/`f8bdc39` 打补丁跳过 `post_wake_ack`，但 `device_wake_bridge.py:4601`（原生 Speak/ScrollText）、`3356`（冷缓存）、`MainActivity`/`KioskKeepAliveService` `ACTION_RETURN_TO_ORB` 仍存在触发 `master_mute` 路径。 | 产生“误静音 90s 无声（epoch 41）”与“不静音又压不住原厂（09:38/09:59）”的两难死循环。 |
| **6. `call_route` 闸门** | **无外部闸门、无通话中 `park/unpark`**。由单协程顺序天然保证：先 `requestAudioFocus` → 再连豆包 WS 直到 `session.created` → 再切 `setMode(3)`；若遇原生抢焦点（`-1`）直接结束会话，不反复开关模式。 | 桥端经 `adb forward :18876` POST `/v1/realtime-mic/call-route` 远程开关 `realtimeCallRouteAllowed`：先 `false` → 定时 1.6s（或 `onWakeup` 后 0.35s）改 `true` → 见原生 Speak 改 `false` 拆模式 2.5s 后再硬改 `true`（`device_wake_bridge.py:1980-2084`）。 | 跨进程异步闸门本身极易错拍：① 0.35s 抢跑；② 2.5s 冷却远短于原生 7s 回答导致中途二次撞车；③ `2ad273a` 并行下 `_fire()` 可能静默丢放行；④ `openAudioRecordWithRetry` 忽略闸门撤销。 |
| **7. 通话模式进入时机** | **在豆包 WS 拿到 `session.created` 之后**（`el.java:202-217, 328`、`oy.java:187-234`）。先网络建连（天然留出数百毫秒让原厂响应 `AUDIOFOCUS_LOSS`），建连失败绝不碰 `setMode(3)`。 | 在 `session/start` 与 WS 握手**并行**时就按定时器放行 `setMode(3)`（`device_wake_bridge.py:2868-2884`），哪怕 WS 还没连上（`wsReady=false`）也已进入 `MODE_IN_COMMUNICATION` 并开麦（靠 150 帧 `notReadyBuf` 硬缓存）。 | 过早进入通话模式（尤其在 `onWakeup` 后 0.35s），极大提高与原厂「我在」重叠概率，且 WS 失败时白白折腾一次 HAL 模式切换。 |
| **8. 下行音轨创建、写入与打断** | **与 `setMode(3)` 同块原子创建**（`el.java:422-430`）：`setMode(3)` → `AudioRecord(7)` → `AEC` → **`new AudioTrack(STREAM_VOICE_CALL, 24000, MONO, PCM16, max(4800, minBuf), MODE_STREAM)` → 校验 `STATE_INITIALIZED` → 立刻 `play()`** → 再 `startRecording()`。写入由独立播放协程 `cl.java` 从 `ArrayDeque`（上限 4MB）取块调用 **`WRITE_NON_BLOCKING`**；打断时清队列 + `pause/flush/play`（`dl.java:255-260`）。 | **懒创建 + 跨线程无锁 + 阻塞写入**（`DoubaoSeeduplexNativeSession.java:386-460`）：等收到首包 `response.output_audio.delta` 才 `ensureTrack()`（无 `realtimeCallRouteHeld` 门控）；在 OkHttp 回调线程调 **`WRITE_BLOCKING`**；`call_route` 停车时不释放 `track` 反调用 `flushTrack()`（末尾又 `t.play()`）；`stopInternal()` 与 `writeDownlink()` 并发无锁。 | 09:38:50 懒建 24k 通话轨正好撞在原生媒体流刚结束的 HAL 过渡期；`WRITE_BLOCKING` 卡死 WS 事件；`flushTrack -> play()` 锁死 `orb_state="speaking"`。 |
| **9. 采麦参数与 PCM 处理** | `new AudioRecord(7, 16000, 16, 2, max(3200, minBuf))` + `AEC`；`zk.java` 每次凑满 640B（20ms），**无软增益**，原样 Base64 发送；发送队列 >= 131072B 报错退出。 | `AudioRecord(7, 16000, ...)` + `AEC` + 20ms 帧，但 `WakeSpeechHelper.java:875-886` 残留 **24x 软增益**（peak 40~1200 拉到 9000），且 `captureRate != 16000` 存在数组越界；`appendPcm` 无条件设 `userSpeechSeen=true`。 | 安静底噪被 24x 放大后破坏云端 VAD/静音判定与回声抑制表现。 |
| **10. 会话结束、超时与状态还原** | **端侧自闭环**（`dl.java:153-157`, `el.java:248-286`, `lq0.java:286-289`）：45s 无活动空闲超时 + 900s 会话上限 + `session.closed` + 焦点丢失。退出严格逆序：`AudioRecord.stop/release` → `AEC.release` → `AudioTrack.pause/flush/release` → `setSpeakerphoneOn(saved)` → `setMode(saved)` → 关 WS → 撤 UI → `abandonAudioFocusRequest`。 | 依赖电脑桥每 0.5s 轮询宿主机状态（50s `no_speech` / 60s `idle` / 120s-300s `stall`）。**致命缺陷**：① `e4a5db9` 使 `orb_state` 永锁 `speaking`，60s `idle` 永不触发；② **`0a05f2b` 使挂断时 `_realtime_mic_uplink` 为 `None` 且 0 处调 `/v1/realtime-duplex/stop`**，音箱端永不释放麦/轨/模式/WS！ | 每结束一轮实时会话，音箱端就泄露一套活着的通话模式与音轨到待机期，成为下一轮唤醒的必爆地雷。 |
| **11. 二次唤醒处理** | **单飞互斥**（`oq0.java:71-81`）：1800ms 防抖；若当前通话协程 `speakerService.d.isActive()` 为 `true`，**直接忽略二次唤醒**，不打断、不重切模式。 | 1.2s 防抖；通话中再次收到 `ARB_WON` 时 `on_arbitration_won` 立刻清空 `_realtime_session_active=False`、不发旧会话 stop（`use_adb=False`）、直接覆写新 epoch、把 `call_route` 设为 `false` 拆模式再重开（`device_wake_bridge.py:3313-3403`）。 | 误触发或连续二次唤醒会把活跃的通话模式撕裂重连，直接与新唤醒的原生「我在」撞在一起。 |
| **12. 通话 UI 与 ScrollText 处理** | 全屏不透明 2038 悬浮窗 `"Nabu LX04 Call"`（`lq0.java:247-252`），视觉盖住底层 `ScrollTextActivity`。（但违背我方“必须显示 PhoneBox 表情球/桌宠”的产品约束。） | 去掉蓝罩（`e4a5db9`），保留 PhoneBox 表情球/桌宠，但采用端侧每 1.8s `startActivity` + 桥端每 3s 两次 `adb shell am start` 强刷前台。 | 产品方向正确，但双端盲刷过于粗暴；改事件驱动 + 借助 `AudioFocus` 源头压制原厂会干净得多。 |

---

## 4. 整机重启最可能机制链（严格区分证实级别）

### 4.1 底层硬件前提【已证实】
- **证据来源**：用户实测结论 + `_runtime-logs/cursor-native-conflict-reboot-20261210.log:1-5`。
- **事实**：纯原生小爱链路不重启；当我们的通话音频图（`MODE_IN_COMMUNICATION` + `VOICE_COMMUNICATION` 上行 + `24k STREAM_VOICE_CALL` 下行）叠加到原生小爱音频管线（MiVpm 常驻采集 + 原生「我在」或云端 TTS 媒体流 `SpeechSynthesizer.Speak`）时，MTK 音频 HAL 出现 `AudioALSACaptureDataProviderNormal` / `EchoRef` `readThread failed errno 1`，随后 `audio@2.0-service-mediatek` 发生 SIGSEGV 导致整机重启。
- **对 `cursor-mute-race-20261212.log:44` “USB 供电归因”的纠偏**：该日志仅因重启后 `boot reason = usb` 且无 kernel panic 就排除音频冲突，忽略了两点——① MTK 无电池插电音箱在看门狗/关键 HAL 异常复位重启时，`boot reason` 本就常见显示 `usb`；② 无法解释 **09:38:50 恰好在原生播完后启动 24k 下行即重启**、以及 **09:59:01 恰好在收到原生唤醒应答 1 秒后进通话模式开麦同一秒重启** 的高度时间耦合。

### 4.2 两条直接触发机制链（含叠加放大器）

```mermaid
flowchart TD
  subgraph Root["公共架构根因（代码已证实）"]
    R1["实时链路 0 次申请 AudioFocus<br/>（缺 AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE）"]
    R2["嫁接 Path B 静音体系<br/>（PLAY_AUDIO ignore + 90s看门狗）"]
    R3["0a05f2b 挂断不发 stop<br/>→ 上一轮通话态常驻泄露"]
    R4["e4a5db9 speaking 死锁<br/>+ 1.8s/3s 高频 am start"]
  end

  subgraph C0959["机制链 A：09:59 现场（装 f8bdc39 后）"]
    A1["09:59:00 唤醒 → wake_ack=allow_short<br/>原生「我在」开始播放（无 AudioFocus/无 mute）"]
    A2["桥见 [TtsCard]: onWakeup<br/>device_wake_bridge.py:4554 缩短保护窗至 0.35s"]
    A3["09:59:01 放行 call_route<br/>setMode(3) + AudioRecord(7) + AEC 正面撞上仍在播的「我在」"]
    A1 --> A2 --> A3
  end

  subgraph C0938["机制链 B：09:38 现场（二次唤醒后）"]
    B1["09:38:22 epoch 41 90s看门狗触发<br/>_on_mute_guard_watchdog 恢复 PLAY_AUDIO allow"]
    B2["09:38:30 二次唤醒再设 ignore + 09:38:31 解 master_mute<br/>（无 AudioFocus，且上轮可能未停）"]
    B3["09:38:39-46 原生完整播放媒体流答复<br/>（系统已处于通话模式）"]
    B4["09:38:50 豆包首包音频到达<br/>ensureTrack 首次懒创建 24k STREAM_VOICE_CALL AudioTrack"]
    B1 --> B2 --> B3 --> B4
  end

  HAL["MTK Audio HAL 冲突<br/>AudioALSACaptureDataProviderNormal / EchoRef 异常<br/>→ audio@2.0-service-mediatek SIGSEGV → 整机重启"]

  R1 --> A1
  R1 --> B2
  R2 --> B1
  R3 --> B2
  R3 --> A3
  R4 --> B2
  A3 --> HAL
  B4 --> HAL
```

| 环节 | 证实级别 | 依据 |
|---|---|---|
| 实时链路从未调用 `requestAudioFocus`；Nabu 全程仅靠 `AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE` 压原生 | **已证实（代码）** | 本仓 `git grep` 仅 `WakeSpeechHelper.java:2707` Path B TTS 调用；Nabu `lq0.java:219-233`、`br0.java:161-173` 及全包搜索 |
| `0a05f2b` 后本机 duplex 挂断时永不通知设备停麦/停轨/退模式 | **已证实（代码）** | `scripts/device_wake_bridge.py:2327-2356, 2410, 2885, 2965, 3210`；全仓对 `/v1/realtime-duplex/stop` 调用为 0 |
| `757e499` 在 `[TtsCard] onWakeup` 后把放行缩短至 0.35s | **已证实（代码）** | `scripts/device_wake_bridge.py:4545-4559` |
| `96c3e22` 懒创建 `AudioTrack`、丢弃 `realtimeCallRouteHeld` 门控、无锁并发；`e4a5db9` `flushTrack()->play()` 锁死 `speaking` | **已证实（代码）** | `DoubaoSeeduplexNativeSession.java:371, 386-460, 573-594`; `host_session.py:431-439` |
| 09:38:22 `PLAY_AUDIO allow` 来自 90s 看门狗回调未检实时态 | **已证实（代码+时间线）** | `scripts/lx04_audio_mute.py:326-333`; `scripts/device_wake_bridge.py:416-424` |
| 09:59:01 重启系 0.35s 抢进通话模式正面撞击原生「我在」HAL；09:38:50 重启系原生媒体流播完过渡期懒建 24k 通话轨撞击 HAL | **强推断**（高置信度，待 pstore/HAL 日志坐实） | 精确吻合两次秒级时间线 + `cursor-native-conflict-reboot-20261210.log` 已证 HAL 崩溃机制 |
| 原厂 `micolauncher` 收到 `AUDIOFOCUS_LOSS_TRANSIENT` 后是否会立刻中止「我在」和后续云端 TTS | **推断 / 待实机验证** | Nabu 反编译源码证实其没有任何其他抑制手段，但本仓尚无 Nabu 在此台 SP5.5 音箱上的同机 logcat 实证 |

---

## 5. 按 Nabu 流程全面调整的建议方案（流程级架构重构）

> **硬性产品约束**：通话期间必须继续显示 PhoneBox 表情球或桌宠（**不加不透明蓝罩**）；HOME 保持 `com.xiaomi.micolauncher`；不卸载 Nabu（`dev.herald.lx04`）；不破坏已跑通的 Path B 轮次对话。

### 5.1 总体分层设计（彻底解耦实时模式与 Path B 轮次模式）

```mermaid
flowchart LR
  subgraph Device["音箱 APK（实时模式主控，对齐 Nabu 接管版）"]
    W["本机轻量 logcat 监听<br/>VpmService:I MICO.speech:D *:S<br/>WAKEUP_NORMAL → 2s内 [TtsCard] onWakeup"]
    G["单飞互斥 + 1800ms 防抖<br/>（通话中直接忽略二次唤醒）"]
    F["Step1: requestAudioFocus<br/>GAIN_TRANSIENT_EXCLUSIVE<br/>VOICE_COMMUNICATION + SPEECH<br/>（失焦 -1 立即退出）"]
    WS["Step2: 直连豆包 WS<br/>发送 session.create<br/>等待 session.created"]
    AU["Step3: 原子建立通话音频图<br/>setMode(3) → speakerphone<br/>→ AudioRecord(7)+AEC<br/>→ 立即建 24k AudioTrack.play()<br/>→ startRecording()"]
    RUN["Step4: 三路独立循环<br/>上行 640B 无软增益 / 下行非阻塞队列<br/>端侧 45s 空闲 & 900s 上限超时"]
    END["Step5: 强制对称逆序释放<br/>rec → AEC → track → speaker/mode<br/>→ 关 WS → abandonAudioFocus"]
    W --> G --> F --> WS --> AU --> RUN --> END
  end

  subgraph Host["电脑宿主机 / PhoneBox 协同（纯配置 + UI，零音频干预）"]
    CFG["启动/设置变更时下发配置<br/>（不含 ADB call_route 闸门<br/>不碰 master_mute / PLAY_AUDIO）"]
    UI["接收端侧状态遥测<br/>driving PhoneBox 表情球/桌宠<br/>listening / thinking / speaking / idle"]
    SC["按需事件驱动拉回 PhoneBox<br/>（仅起呼 1 次 + 检测到 ScrollText 时单次）"]
  end

  CFG -.->|"配置同步"| Device
  Device -->|"轻量状态事件"| UI
  UI --> SC
```

### 5.2 五大流程级重构步骤

1. **步骤一：彻底切断实时模式与 Path B 静音/看门狗体系**
   - 在 `scripts/device_wake_bridge.py` 中，一旦处于 `conversation.mode == "realtime_voice"` 且 `handoff_after_xiaoai_wake == True`：
     - **完全旁路** Path B 的 `_schedule_wake_ack_mute`、`master_mute`、`LocalAudioGate`、`AudioServiceMuteGuard`（及其 90s 看门狗）、`PLAY_AUDIO ignore/allow` 动态切换和 `media_session dispatch pause`；
     - `micolauncher PLAY_AUDIO` 始终保持 `allow`（与 Nabu 一致，官方闹钟 100% 不受干扰）；
     - 彻底删除桥端 `/v1/realtime-mic/call-route` 定时闸门、`0.35s` `[TtsCard]` 抢跑、`2.5s` `park/unpark`、以及全部遗留的 MiVpm `SIGSTOP/stop/start` 死代码。
2. **步骤二：将实时唤醒检测与单飞互斥下沉至音箱 APK（对齐 Nabu `pq0` + `oq0`）**
   - 复用 APK 已有 `READ_LOGS` 权限，在音箱端起本机 `logcat -b main -v raw -T <now> VpmService:I MICO.speech:D *:S` 监听：
     - 收到 `notify, from(1)=MDSPPECH, msg(0)=WAKEUP_NORMAL` 记时间戳；
     - 收到 `from(0)=VPM` / `WAKEUP_CANCEL` / `msg=5009` 立即取消；
     - 仅当 **0~2000ms 内** 收到 `[TtsCard]: onWakeup, isVoiceWakeup=true, mute=false` 才触发实时通话；
     - 加入 **1800ms 防抖**与 **单飞互斥锁**：只要当前通话活跃（连接中或通话中），**直接忽略二次唤醒**，不重入、不拆模式！
   - *过渡兼容*：若暂不马上在 APK 里做本机 logcat，电脑桥端也必须改为**独立纯读线程 + 异步事件队列**（绝不在读循环里跑同步 `adb`/`HTTP`），并同样严格执行“两段唤醒匹配 + 通话中忽略二次唤醒”。
3. **步骤三：重写一体化本机 duplex 音频引擎（对齐 Nabu `lq0` + `el` + `dl/cl/zk`）**
   - 废除 `WakeSpeechHelper`（管麦/模式）与 `DoubaoSeeduplexNativeSession`（管 WS/音轨）的割裂设计，收拢为一个单状态机、单所有权的 `RealtimeDuplexEngine`：
     1. **先抢焦点**：`AudioFocusRequest.Builder(AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE)` + `AudioAttributes(USAGE_VOICE_COMMUNICATION, CONTENT_TYPE_SPEECH)`；申请失败直接中止；监听 `AUDIOFOCUS_LOSS (-1)` 触发立即安全退出；
     2. **再连豆包 WS**：先完成握手并等到 `session.created`（不在 `MODE_NORMAL` 之外等待网络；可配置 `min_settle_ms` 防极快网络仍撞「我在」）；
     3. **原子建音频图**：`setMode(MODE_IN_COMMUNICATION)` → `setSpeakerphoneOn` → `new AudioRecord(7, 16000, MONO, PCM16, max(3200, minBuf))` → `AcousticEchoCanceler` → **立刻创建并 `play()` `AudioTrack(STREAM_VOICE_CALL, 24000, MONO, PCM16, max(4800, minBuf), MODE_STREAM)`** → `rec.startRecording()`；
     4. **三路解耦运行**：
        - 上行：20ms（640B）原始 PCM 直接发送，**彻底删除 `25365ad` 的 24x 软增益**，增加发送队列上限熔断；
        - 下行：OkHttp 回调仅解码入有界 `ArrayDeque`（上限 4MB），独立播放线程用 `AudioTrack.write(..., WRITE_NON_BLOCKING)` 8ms 节拍写入；用“队列非空或距上次写入 < 100ms”精确判定 `speaking`（彻底修复 `e4a5db9` `speaking` 死锁）；
        - 超时与打断：端侧自带 **45s 无活动空闲超时**与 **900s 会话上限**；收到 `input_audio_transcription.started` / `response.canceled` 时在播放线程锁内清队列并 `pause/flush/play`；
     5. **强制对称逆序退出**（覆盖正常结束、45s 超时、焦点丢失、网络错误、用户手动停止、服务销毁）：`rec.stop/release` → `aec.release` → `track.pause/flush/release` → 还原 `speakerphone` 与 `mode` → 关 WS → 通知宿主机回待机 → `abandonAudioFocusRequest`。同时确保桥端/UI 手动停止必定调用 `/v1/realtime-duplex/stop`。
4. **步骤四：PhoneBox 表情球/桌宠 UI 协同（保体验、去风暴）**
   - 保持 PhoneBox `laoai-orb` / `laoai-dsh-pet` 页面，**绝不恢复不透明蓝罩**。
   - 端侧实时状态变化（`connecting` / `listening` / `thinking` / `speaking` / `idle` + 字幕文本）立即推送宿主机，驱动 PhoneBox 表情球/桌宠实时切换。
   - **删除 1.8s 端侧和 3s 桥端循环拉前台**，改为：
     - 会话启动时切页并拉前台 1 次；
     - 仅在检测到 `ScrollTextActivity` 启动（或窗口焦点离开 PhoneBox）时单次触发 `bringPhoneBoxToFront`（加 1.5s 防抖）。
5. **步骤五：清理技术债与测试护栏**
   - 补齐单测覆盖：端侧 `stop` 对称调用（防 `0a05f2b` 回归）、`speaking -> listening` 转换（防 `e4a5db9` 死锁）、二次唤醒互斥、实时模式下 0 次调用 `master_mute` / `PLAY_AUDIO`、焦点申请失败不进 `MODE_IN_COMMUNICATION`。

### 5.3 风险与必须实机验证的关键点

| 优先级 | 验证点 / 风险 | 验证方法与判定标准 | 若实机不符合预期时的预案 |
|---|---|---|---|
| **P0（最核心）** | **`AudioFocus(GAIN_TRANSIENT_EXCLUSIVE)` 能否在当前 SP5.5 音箱上压住原厂「我在」和后续云端 TTS？** | 实机在 `[TtsCard] onWakeup` 后立刻申请焦点，抓全量 `logcat`（含 `MediaFocusControl`、`MICO.speech`、`MICO.cap`、`AudioFlinger`），确认 `micolauncher` 收到 `AUDIOFOCUS_LOSS_TRANSIENT` 后是否中止回复且不弹 `ScrollTextActivity`。 | 若实机证实 `micolauncher` 仍会播云端 TTS，则核对同机 Nabu 运行时的实机 `logcat`，查明 Nabu 靠的是“焦点中止原厂交互”还是“进入通话模式后原厂收不到语音自然无回复”或是其他设备环境差异，再针对性处理（**不退回 90s 看门狗 + `master_mute` 混用**）。 |
| **P0** | **`[TtsCard]: onWakeup` 到「我在」HAL 输出真正关闭的耗时 vs 豆包 WS 建连耗时** | 测量 `[TtsCard]` 到 `AudioTrack` 释放的毫秒数以及豆包 `session.created` 耗时；测试快速网络下（WS < 300ms）是否会在「我在」未播完时撞车。 | 在 Step 2 与 Step 3 之间加入可配下限 `min_settle_ms`（如 600–1200ms 实机二分调优），保证只在「我在」完全结束或已被焦点中断后再进 `setMode(3)`。 |
| **P0** | **连续多轮与通话中二次唤醒压测（不重启 + 不泄露模式）** | 连续做 ≥5 轮「唤醒 → 多轮对话 → 45s 自动挂断 → 再唤醒」+「通话中再喊小爱同学」压测；每轮结束查 `dumpsys audio` 确认 `Mode=0 (NORMAL)`、无残留 `AudioRecord`/`AudioTrack`、无重启。 | 若偶发重启，立刻抓取重启前实时 `logcat -b all`（`AudioALSA*` / `AudioFlinger`）及重启后 `/sys/fs/pstore` / `dropbox`，核实具体崩溃点。 |
| **P1** | **移除 24x 软增益后豆包拾音灵敏度与打断体验** | 在 1–3 米距离正常音量实测豆包 VAD 识别、多轮对话与打断，对比 Nabu 同机表现。 | 若仅个别场景偏小声，评估是否受 `AEC`/麦克风增益配置影响，绝不恢复粗暴的 24x 全帧放大。 |
| **P1** | **ScrollText 弹出频率与 PhoneBox 事件驱动拉回观感** | 观察引入 `AudioFocus` 后 `ScrollTextActivity` 是否不再弹出；若仍偶发弹出，验证事件驱动单次拉回 PhoneBox 的耗时与观感。 | 优化事件检测延迟（本机监听或独立无阻塞 logcat 线程），确保 <300ms 拉回，仍不加不透明遮罩。 |
| **P2** | **Nabu（`dev.herald.lx04`）共存边界** | 保持不卸载 Nabu；验证测试期间 Nabu 服务未同时处于“启用接管”态（避免两家同时监听 `[TtsCard]` 同时抢 `AudioFocus` 与 `MODE_IN_COMMUNICATION`）。 | 在部署检查清单里明确：运行老爱实时模式前确认 Nabu 处于未启用/关闭接管态。 |
