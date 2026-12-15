# LX04 实时通话流程对齐 Nabu 接管版重构 + Jev 决策路由接入报告

- 日期：2026-12-13
- 仓库：`D:\gits\lx04-onebot-src`（`main`，基于 HEAD `f8bdc39`，**未执行 git commit / push**，未碰音箱/未部署）
- 参考基线：`agy-review.md`、`docs/nabu-audio-chain.md`、`_runtime-logs/nabu-flow-compare-20261210/flow-compare.md`、`_runtime-logs/nabu-apk/decompiled-takeover`（`pq0`/`oq0`/`lq0`/`el`/`cl`/`dl`/`zk`/`oy`/`hl`/`ll`）、`_runtime-logs/cursor-native-conflict-reboot-20261210.log`、`jev-router-ux-design-20261208.md`

---

## 1. 崩溃修复改动清单、与 Nabu 逐步对照，以及与审查报告的不一致之处

### 1.1 崩溃修复涉及的文件

| 文件 | 变更性质 | 核心改动 |
|---|---|---|
| `device/android-webview-kiosk/app/src/main/java/io/github/gundamff/lx04onebot/DoubaoSeeduplexNativeSession.java` | 重构（主干） | 独立单飞引擎，完整对齐 Nabu `lq0/el/dl/cl/zk/ll` 生命周期：单飞锁 + 1800ms 防抖；先抢 `AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE`；WS 连接+`session.created`+静默 settle（仍在 `MODE_NORMAL`）；原子进 `MODE_IN_COMMUNICATION`→`AudioRecord(7)`→`AEC`→**预建并 `play()` 24k `STREAM_VOICE_CALL` AudioTrack**→`startRecording()`；专用非阻塞上行线程（640B 裸 PCM、零 24x 软增益、128KB WS 背压）与专用非阻塞下行线程（4MB 队列、独占 `AudioTrack`、`WRITE_NON_BLOCKING`+8ms、100ms speaking hold、仅打断时 flush）；严格逆序对称释放 + `abandonAudioFocusRequest` + 结束遥测（`ended=true`）。 |
| `device/android-webview-kiosk/app/src/main/java/io/github/gundamff/lx04onebot/ConversationOverlayHelper.java` | 修改 | 移除 1800ms 轮询 `reassertPhoneBoxRunnable`；改为通话启动时拉起 PhoneBox 前台一次 + 1500ms 防抖按需接口 `reassertPhoneBoxOnDemand()`；继续保持无不透明蓝罩，画面仍为 PhoneBox 表情球/桌宠。 |
| `device/android-webview-kiosk/app/src/main/java/io/github/gundamff/lx04onebot/WakeSpeechHelper.java` | 修改 | `armRealtimeNativeDuplex()` 不再启动旧 `runRealtimeMicLoop`（消除双线程争抢通话模式/录音），完全交由 `DoubaoSeeduplexNativeSession` 单所有权管理；新增 `stopRealtimeNativeDuplex(epoch)` 及自然结束回调 `onRealtimeNativeDuplexEnded(epoch)`；`stopRealtimeMicUplink()` 无论标位是否变化都对称停止 `DoubaoSeeduplexNativeSession`（锁外 join 防死锁）；移除 `runRealtimeMicLoop` 中残留的 24x 软增益（`Math.min(24.0, 9000.0/framePeak)`）及重采样后的越界风险；`setRealtimeCallRouteAllowed()` 不再远程干扰在跑的原生双工会话。 |
| `device/android-webview-kiosk/app/src/main/java/io/github/gundamff/lx04onebot/KioskKeepAliveService.java` | 修改 | `MicControl.stopNativeDuplex()` 直接调用 `WakeSpeechHelper.stopRealtimeNativeDuplex(epoch)`；`onDestroy()` 也对称调用 `stopRealtimeNativeDuplex(0)`。 |
| `device/android-webview-kiosk/app/src/main/java/io/github/gundamff/lx04onebot/SpeakerHttpServer.java` | 修改 | 补齐 HTTP 409 `Conflict` 状态文案（单飞/防抖拒绝时返回规范 409）。 |
| `src/lx04_onebot/web/runtime.py` | 修改 | 修复 `ingest_device_native_telemetry()` 传入不存在参数 `tts_active` 导致**每次遥测必抛 HTTP 500 `TypeError`** 的隐蔽 Bug（改为 `tts_done=(orb != "speaking")`）；端侧上报 `ended=True` 时立即对称关闭宿主机 `DeviceNativeDuplexRealtimeBackend` 会话并回到 `idle`。 |
| `src/lx04_onebot/realtime/host_session.py` | 修改 | `apply_device_native_telemetry()` 识别端侧 `ended=True`，取消空闲定时器并将 `running/ready` 置 `False`。 |
| `scripts/device_wake_bridge.py` | 重构 | ① 新增 `stop_device_realtime_native_duplex()`（POST `/v1/realtime-duplex/stop`，失败降级服务 intent），在 `_finish_realtime_handoff_to_standby`、`hangup_to_standby`、`session/start` 失败/异常、`stop_active_turn_on_bridge`、官方闹钟触发、`main()` 退出时**全路径对称停止端侧双工**；② 实时模式下彻底脱离 Path B `master_mute` / `post_wake_ack` 定时器，90s `_on_mute_guard_watchdog()` 与 `hangup_to_standby` / `ensure_process_warm` 均不再把 `micolauncher PLAY_AUDIO` 放回 `allow`（仅闹钟、切离实时模式、桥退出时强制恢复）；③ `on_arbitration_won` 增加单飞保护（通话中/启动中直接忽略二次唤醒，不拆通话模式）与 1.8s 实时防抖，并修复冷缓存时误武装 Path B 静音定时器的竞态；④ 删除 `[TtsCard]: onWakeup` 后 0.35s 抢进 `call_route`、删除原生 `Speak` 期间拆建 `call_route`、删除 `poll_realtime_session_status` 中每 3s 强制拉前台轮询；⑤ `process_logcat_line` 在异步模式下把 `ARB_WON` 丢给单飞后台线程，消除 logcat 读循环 18–30s 堆积滞后；⑥ 先取 `duplex-bootstrap` 再决定 `device_native_duplex`/`playback_sink`，修复非豆包后端（如 `local_loopback`）误发 `device_native_duplex=True` 导致 HTTP 400 的回归；⑦ 实时启动时探测 `persist.mi.aivs.ip` 并自动给端侧下发合适 `min_settle_ms`（已拦 aivs 时 350ms，未拦时 1600ms）。 |
| `scripts/mode3-realtime-enable.ps1` | 新增 | 可逆的 Mode 3 实时语音设备端准备脚本（对齐 Nabu 部署两步：`persist.mi.aivs.ip=127.0.0.1` + `com.xiaomi.micolauncher PLAY_AUDIO ignore`，保留 HOME 为 `com.xiaomi.micolauncher`，不触碰 Nabu，快照前态方便切回 Path B / Mode 1）。 |
| `tests/test_realtime_nabu_alignment.py`（新增）及更新 `test_realtime_native_call_route_gate.py`、`test_realtime_device_native_duplex.py`、`test_mode3_wake_handoff.py` | 新增/更新 | 覆盖 Nabu 顺序、无 24x 软增益、无轮询拉前台、无 `speaking` 锁死、对称 `/v1/realtime-duplex/stop`、90s 看门狗保护、二次唤醒单飞、官方闹钟优先停双工放行、遥测 `tts_active` 修复。 |

### 1.2 实时通话流程与 Nabu 接管版逐步对照

| 步骤 | Nabu 接管版（反编译 `pq0/lq0/el/dl/cl/zk/ll`） | 改动前 LX04 (`f8bdc39`) | 改动后 LX04（本次重构） |
|---|---|---|---|
| **1. 唤醒防抖与单飞** | `pq0`: 1800ms 防抖；`lq0`: 会话活跃直接拒绝新触发，不拆现有通话 | 仅 1.2s 防抖；二次 `ARB_WON` 重置状态并 `stopInternal()` 拆通话重进，与新原生「我在」叠加 | 桥端 + APK 双层单飞：实时活跃/启动中直接忽略二次唤醒，不拆通话模式；实时防抖对齐 **1800ms** |
| **2. 原生音频抑制** | 部署两步（`PLAY_AUDIO ignore` + `persist.mi.aivs.ip 127.0.0.1`）+ `AudioFocus` 独占；无 `master_mute` | 依赖 Path B `master_mute` + 90s 看门狗回退 `PLAY_AUDIO allow` + 待机放回 `allow`，二次唤醒原生云端 TTS 漏播 | 实时模式零 `master_mute`；持久 `PLAY_AUDIO ignore`（看门狗/待机/预热均不放回，闹钟/切回 Path B/退出时强制恢复）；提供 `mode3-realtime-enable.ps1` 同步 `aivs` + 端侧 `AudioFocus` 独占 |
| **3. 音频焦点** | `lq0`: `AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE` + `USAGE_VOICE_COMMUNICATION` / `CONTENT_TYPE_SPEECH`；被拒中止，丢焦停止 | 实时链路**完全未申请音频焦点** | 与 Nabu 完全一致：先申请 `AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE`，被拒直接退出（绝不切 `setMode(3)`），`AUDIOFOCUS_LOSS` 触发干净停机 |
| **4. 建链与进入通话模式时机** | `el`: 在 `MODE_NORMAL` 下先连 WS 并等 `session.created`（20s 超时、20s OkHttp ping），就绪后才切 `setMode(3)` | 桥端 logcat 看到 `[TtsCard]: onWakeup` 后 0.35s 抢进 `MODE_IN_COMMUNICATION`，与原生「我在」正面相撞（09:59 复现） | 废除桥端 0.35s 抢跑与远程 `call_route` 定时器；APK 在 `MODE_NORMAL` 下先完成 WS `session.created`（含 20s ping）且满足 `min_settle_ms`（aivs=127.0.0.1 时 350ms，未设时 1600ms）后才切模式 |
| **5. 硬件初始化顺序** | `el`: 原子执行 `save`→`setMode(3)`→`speakerphone`→`AudioRecord(7)`→`AEC`→**预建并 `play()` 24k `STREAM_VOICE_CALL` AudioTrack**→`startRecording()` | `WakeSpeechHelper` 与 `DoubaoSeeduplexNativeSession` 分裂；`AudioTrack` 拖到首包 `response.output_audio.delta` 才懒建（09:38 随即重启） | 在 `DoubaoSeeduplexNativeSession.runSession()` 内按 Nabu 相同原子顺序一次性建齐 `setMode(3)`→`speakerphone`→`AudioRecord(7)`→`AEC`→**预建并 `play()` 24k AudioTrack**→`startRecording()` |
| **6. 上行采集** | `zk`: `READ_NON_BLOCKING` 640B 裸 PCM、5ms 睡眠、128KB WS 背压、零软增益 | 阻塞读 + `WakeSpeechHelper` 残留 24x 软增益把底噪放大到 9000 + 重采样越界风险 | 专用 `lx04-duplex-uplink` 线程，`READ_NON_BLOCKING` 640B 裸 PCM、5ms、128KB 背压、**零软增益**（同时清理 `WakeSpeechHelper` 24x 软增益） |
| **7. 下行播放与 speaking 状态** | `cl/dl`: 专用下行线程独占 `AudioTrack`、4MB `ArrayDeque`、`WRITE_NON_BLOCKING`+8ms、100ms speaking hold；仅打断时 flush | OkHttp 回调线程直接 `WRITE_BLOCKING` + 无锁跨线程读写 `track`；`output_audio.done` 调 `flushTrack()` 结尾又 `play()` 导致 `speaking` 永久锁死且截断尾音 | 专用 `lx04-duplex-downlink` 线程独占 `AudioTrack`、4MB 队列、`WRITE_NON_BLOCKING`+8ms；`isSpeakingNow()` 按队列字节数 + 100ms hold 计算；仅打断/取消时经 `flushRequested` 在下行线程 flush，`output_audio.done` 不 flush |
| **8. 结束与对称释放** | `el`: 45s 空闲/900s 上限/`session.closed`/停机 → 停线程→`rec.stop/release`→`aec.release`→`track.pause/flush/release`→恢复 speakerphone/mode→关 WS→`abandonAudioFocusRequest` | `0a05f2b` 后桥端**零调用** `/v1/realtime-duplex/stop`，挂断/超时后设备留在通话模式 | 端侧 45s 空闲/900s 上限 + `finally` 严格逆序对称释放 + 上报 `ended=true`；桥端在挂断/超时/失败/闹钟/退出全路径对称调用 `/v1/realtime-duplex/stop` |
| **9. 画面与桥滞后** | 原生接管 UI 无轮询拉前台；端侧事件驱动无 ADB logcat 阻塞 | Android 1.8s + 桥端 3s 双重轮询拉 PhoneBox 前台；logcat 循环同步跑 `on_arbitration_won` 阻塞 18–30s | 去除 1.8s 与 3s 轮询（仅启动拉前台一次 + `ScrollText` 出现时防抖按需拉起），画面保持 PhoneBox 表情球/桌宠；`ARB_WON` 异步单飞派发不阻塞 logcat 读取 |

### 1.3 独立核实后发现与 `agy-review.md` 不一致/补充的 4 处重要结论

1. **修正审查报告对原生音频抑制的偏乐观判断**：`agy-review.md` 5.2 节曾假设「Nabu 只靠 AudioFocus，无需 `PLAY_AUDIO ignore`」，建议实时模式保持 `micolauncher PLAY_AUDIO allow`。结合 2026-12-10 实机日志核实（`cursor-native-conflict-reboot-20261210.log`），**Nabu 接管版在未执行部署两步（`PLAY_AUDIO ignore` + `persist.mi.aivs.ip=127.0.0.1`）时同样因原厂 `TtsPcmPlayer` 并发播放触发整机重启**。因此本次未采用「只靠 AudioFocus」的激进假设，而是采用下面第 2 节的三层稳妥抑制方案。
2. **新发现高危 Bug：`PreviewRuntime.ingest_device_native_telemetry()` 此前每次遥测必报 HTTP 500 `TypeError`**：`src/lx04_onebot/web/runtime.py:3079` 向 `set_preview_orb_state()` 传递了不存在的关键字参数 `"tts_active": orb == "speaking"`（实际签名只接受 `tts_done: bool`），导致 APK 每 400ms POST `/api/realtime/device/telemetry` 全部 500 失败并被端侧 `catch (Throwable ignored)` 静默吞掉！本次已修复为 `tts_done=(orb != "speaking")`，并补上 `ended=True` 关闭宿主机实时会话与回归单测。
3. **新发现回归 Bug：`96c3e22` 破坏非豆包后端（如 `local_loopback`）的 Mode 3 交接**：`scripts/device_wake_bridge.py` 此前即使 `/api/realtime/device/duplex-bootstrap` 失败（非豆包后端返回 400），仍无条件在 `/api/realtime/session/start` 里发 `device_native_duplex=True` 与 `playback_sink="device_native"`，导致宿主机直接拒收 HTTP 400（也造成基线 `test_mode3_wake_handoff.py` 中 2 个测试失败）。本次改为先取 bootstrap 并以实际 `native_duplex_armed` 为准，非豆包后端平滑回退 host relay，2 个原失败用例已修复通过。
4. **补充 `flushTrack()` 的副作用**：审查报告指出 `e4a5db9` 在 `response.output_audio.done` 调 `flushTrack()` 导致 `speaking` 锁死；进一步对照 Nabu `cl.java/dl.java` 发现，在 `output_audio.done` 时立刻 `pause()+flush()` 还会直接丢弃 `AudioTrack` 尚未播完的缓冲尾音。本次改为仅在打断/取消时 flush，`output_audio.done` 让队列自然播完并在 100ms hold 后回到 `listening`。

---

## 2. 原生音频抑制采用的方案与理由

鉴于「单靠 AudioFocus 在 LX04 SP5.5 上压不住原厂 `TtsPcmPlayer` / 云端媒体流（12-10 Nabu 实机重启已证实）」以及「不能破坏已跑通的 Path B 轮次对话与官方闹钟」，采用**三层协同抑制方案**：

1. **第一层（端侧 APK，对齐 Nabu `lq0.java`）**：
   - 通话启动第一步申请 `AudioFocusRequest(AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE)` + `AudioAttributes(USAGE_VOICE_COMMUNICATION, CONTENT_TYPE_SPEECH)`。
   - 抢焦失败直接中止，绝不触碰 `setMode(MODE_IN_COMMUNICATION)`；通话中收到 `AUDIOFOCUS_LOSS (-1)` 立即对称释放退出；会话结束 `abandonAudioFocusRequest`。
2. **第二层（桥端实时模式隔离，彻底消除竞态与看门狗漏放）**：
   - **彻底脱离 Path B `master_mute`**：实时模式下不走 `LocalAudioGate`、`AudioServiceMuteGuard.acquire*`、`_schedule_wake_ack_mute`，避免 `master_mute` 与通话下行互掐。
   - **持久 `micolauncher PLAY_AUDIO ignore`**：只要宿主机配置处于 `conversation.mode=realtime_voice` 且 `handoff_after_xiaoai_wake=true`，桥端在启动同步、每次唤醒、通话中、待机以及 90s 看门狗/进程预热期间**全程保持 `com.xiaomi.micolauncher PLAY_AUDIO ignore`**（在 `_allow_mico_play_audio()` 入口做总防线，确保 90s 看门狗、`hangup_to_standby`、`ensure_process_warm` 都不会把它放回 `allow`），同时保持 `RECORD_AUDIO` 放行让 MiVpm 唤醒正常工作。
   - **官方闹钟与 Path B 无损**：一旦 logcat 命中 `is_official_alarm_line`（`AlarmBoomActivity` / `USAGE_ALARM`），桥端**先对称停掉当前实时双工与宿主机通话会话**，再 `force=True` 立即恢复 `PLAY_AUDIO allow` 并解静音，保证闹钟既响得出来又不与通话模式冲突；切回 Path B（`onebot`）或桥端退出时也强制恢复 `PLAY_AUDIO allow`；Path B 本身流程完全不变。
3. **第三层（对齐 Nabu 部署第二步 `persist.mi.aivs.ip` 与双速 settle 兜底）**：
   - 新增可逆脚本 `scripts/mode3-realtime-enable.ps1`（与 `mode2-path-b-enable.ps1` 成对，不改 HOME、不碰 Nabu），用于切入 Mode 3 前在设备上同时设 `persist.mi.aivs.ip=127.0.0.1` 与 `PLAY_AUDIO ignore`，彻底掐断原厂云端 TTS/媒体流与离线 `TtsPcmPlayer`；切回 Path B 运行既有 `mode2-path-b-enable.ps1` 即可完整还原。
   - 桥端启动实时模式时自动 `getprop persist.mi.aivs.ip` 探测：
     - 已为 `127.0.0.1`：下发 `min_settle_ms=350`（与 WS 握手重叠，几乎零感知等待）；
     - 尚未设置（如忘记跑准备脚本）：打印明确提示并下发保守 `min_settle_ms=1600`（仍与 WS 握手重叠），防止任何漏播提示音与 `setMode(3)` 重叠；也支持可选环境变量 `LX04_REALTIME_MANAGE_AIVS=1` 自动托管并在桥退出时还原。

---

## 3. Jev 决策模型接入说明（可配置、可关闭）

### 3.1 配置段、开关名与默认值

在 `config/config.example.toml`、`src/lx04_onebot/config.py`（`ReplyRouterConfig`）新增独立配置段 `[reply_router]`：

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `enabled` | **`false`** | 总开关，**默认关闭**。仅当 `enabled = true` **且**成功读取到 API key 时才激活；否则完全走现有流程，**零外网请求**。 |
| `provider` | `"jev"` | 决策提供方（当前支持 `"jev"`）。 |
| `endpoint_url` | `"https://api.typesafe.ai/v1/systemone"` | Jev SystemOne 接口地址（可配置）。 |
| `model` | `"jev-latest"` | 模型名（可配置）。 |
| `timeout_ms` | `300` | 决策超时预算（毫秒，可配置，1..30000）。 |
| `min_confidence` | `0.65` | 最低置信度门槛（低于则静默降级）。 |
| `api_key_env` | `"JEV_API_KEY"` | 密钥环境变量名。 |
| `key_file_env` | `"LX04_JEV_ENV_FILE"` | 覆盖外部密钥文件路径的环境变量名（便于跨机器部署）。 |
| `key_file_path` | `"~/.lx04-secrets/jev.env"` | 仓库外默认密钥文件路径（在当前 Windows 宿主机自动展开为 `C:\Users\zhangpeng\.lx04-secrets\jev.env`，不硬编码个人用户名到仓库）。 |

### 3.2 Key 读取顺序与隐私护栏

- 读取顺序（实现在 `src/lx04_onebot/reply_router.py:resolve_reply_router_api_key`）：
  1. 环境变量 `cfg.api_key_env`（默认 `JEV_API_KEY`）；
  2. 仓库外 `.env` 文件：优先取环境变量 `LX04_JEV_ENV_FILE` 指定路径，否则取 `key_file_path`（默认 `~/.lx04-secrets/jev.env`），解析 `JEV_API_KEY=...`；
  3. 现有本地密钥文件 `config/secrets.local.json`（键名 `jev_api_key` / `reply_router_api_key`）。
- 隐私与密钥红线：
  - 密钥仅驻留内存请求头 `Authorization: Bearer <key>`，不写入 TOML、`/api/settings`（仅暴露布尔值 `has_api_key`）、`/api/orb` 或日志；
  - 路由日志仅记录 `provider`、`route`、`confidence`、`latency_ms`、`degraded`、`degrade_reason`、`text_len`、`text_hash`（SHA-1 前 8 位），**绝不记录用户原话明文与密钥**。

### 3.3 接入位置、契约与第一版 `fast_reply` 策略

- **核心模块**：`src/lx04_onebot/reply_router.py`（`JevReplyRouter` / `RouteDecision` / `parse_jev_route_response`），严格校验闭集枚举 `fast_reply` / `filler_then_deep` / `silent_think` 与 `[0.0, 1.0]` 置信度；任何超时、HTTP 错误、网络异常、非法 JSON、未知标签、长文本或低置信度一律拒收并静默降级。
- **宿主机接口**：`PreviewRuntime.classify_reply_route()` + `POST /api/early-feedback/route`；`/api/orb` 与 `/api/settings` 同步 `reply_router.active`（仅 `enabled && has_api_key` 时为 `true`）。
- **桥端接入位置（独立于实时双工，仅作用于 Path B 轮次对话）**：`scripts/device_wake_bridge.py:handle_query()`：
  1. `t=0` 立即 `begin_turn()` + `set_orb("thinking", ...)`，**视觉动效绝不被判断层阻塞**；
  2. 同步提交 `/api/chat`（不给主回答加任何串行延迟）；
  3. 当 `is_reply_router_active()` 为 `False`（默认）时，**不请求 `/api/early-feedback/route`**，100% 保持原 `early_feedback` 行为；
  4. 当 `is_reply_router_active()` 为 `True` 时，并行查询 `/api/early-feedback/route`，由独立守护线程按 `ef_turn.generation` 控制垫话调度：
     - `filler_then_deep`：走现有 `EarlyFeedbackController.schedule_filler()` 播报简短垫话；
     - `silent_think`：跳过垫话，保持思考动画等待 `/api/chat`；
     - **`fast_reply`（第一版保守口径）**：**不新增回答生成来源**，按「跳过垫话、直接等待现有后端 `/api/chat` 回答」处理（零额外交互风险，待张鹏后续拍板是否引入独立快回源）；
     - 超时/失败/降级：静默回退到现有 `early_feedback` 逻辑。

### 3.4 Jev 真实调用验证结果（零密钥输出）

使用临时脚本从 `C:\Users\zhangpeng\.lx04-secrets\jev.env` 运行时读取密钥（脚本已删除，全程未输出密钥），向 `https://api.typesafe.ai/v1/systemone`（`model="jev-latest"`，临时脚本超时设 8000ms）实测 3 条样本：

| 样本类型 | HTTP 状态码 | 返回标签 (`answers.route.choice`) | `confidence` | 实测耗时 (`latency_ms`) | 备注 |
|---|---|---|---|---|---|
| 简单询问 | `null`（超时） | `null` | `null` | `8381` | 首次冷连接 `URLError` 超时，验证超时可干净降级 |
| 复杂规划 | **`200`** | **`filler_then_deep`** | **`1.0`** | `5664` | 契约完全匹配，分类准确 |
| 短指令（停止） | **`200`** | **`silent_think`** | **`1.0`** | `6806` | 契约完全匹配，分类准确 |

**实测工程观察**：当前网络环境下该接口端到端耗时约 **5.6s–6.8s**，显著高于设计文档 150–300ms 的垫话前预算。因此：
1. 默认 `enabled = false` + `timeout_ms = 300` + 异步非阻塞静默降级完全正确：即便打开开关，默认 300ms 预算下不会拖慢 `thinking` 动效与 `/api/chat`，超时会自动平滑回退原 `early_feedback`；
2. 若后续在低延迟链路或针对长耗时 Agent 任务（>10s）使用 Jev 路由，可按需调大 `[reply_router].timeout_ms`。

---

## 4. 测试与编译结果

### 4.1 全量 pytest 结果

执行命令：`uv run python -m pytest -q`

- **改动前基线（HEAD `f8bdc39`）**：`5 failed, 272 passed in 69.21s`
- **改动后全量结果**：**`3 failed, 293 passed in 82.49s`**（新增 20 项单测全过，并顺手修复了基线中 `test_mode3_wake_handoff.py` 的 2 个原失败用例）
- 剩余 3 个失败均为**改动前已存在**（与本次改动无关）：
  1. `tests/test_apk_proactive_speak.py::test_speaker_client_url_normalization_and_apk_packaging_invariants`：历史提交 `96c3e22` 为原生豆包 WebSocket 在 `app/build.gradle` 引入 `okhttp:4.12.0`，旧断言仍检查 `dependencies {}` 必须为空；
  2. `tests/test_mode2_wake_qa_and_ws_stability.py::test_windows_sapi_host_stt_real_chinese_wav`：本机 Windows SAPI 环境报错 `No voice installed on the system or none available with the current security setting`；
  3. `tests/test_t18_captions_and_stt.py::test_windows_sapi_attenuated_stt_matrix`：同上本机 Windows SAPI 语音包环境问题。

### 4.2 Android Debug APK 编译结果

执行命令：`JAVA_HOME=D:\.jdks\corretto-18.0.2` 下在 `D:\gits\lx04-onebot-src\device\android-webview-kiosk` 执行 `.\gradlew.bat :app:assembleDebug --no-daemon`

- **结果**：`BUILD SUCCESSFUL in 42s`（零编译错误）
- **APK 路径**：`D:\gits\lx04-onebot-src\device\android-webview-kiosk\app\build\outputs\apk\debug\app-debug.apk`（大小 `1,589,849` 字节）

---

## 5. `git status` 与 `git diff --stat`（未提交）

### `git status -sb`

```text
## main...origin/main
 M config/config.example.toml
 M device/android-webview-kiosk/app/src/main/java/io/github/gundamff/lx04onebot/ConversationOverlayHelper.java
 M device/android-webview-kiosk/app/src/main/java/io/github/gundamff/lx04onebot/DoubaoSeeduplexNativeSession.java
 M device/android-webview-kiosk/app/src/main/java/io/github/gundamff/lx04onebot/KioskKeepAliveService.java
 M device/android-webview-kiosk/app/src/main/java/io/github/gundamff/lx04onebot/SpeakerHttpServer.java
 M device/android-webview-kiosk/app/src/main/java/io/github/gundamff/lx04onebot/WakeSpeechHelper.java
 M scripts/device_wake_bridge.py
 M src/lx04_onebot/config.py
 M src/lx04_onebot/realtime/host_session.py
 M src/lx04_onebot/web/runtime.py
 M src/lx04_onebot/web/server.py
 M tests/test_mode3_wake_handoff.py
 M tests/test_realtime_device_native_duplex.py
 M tests/test_realtime_native_call_route_gate.py
?? .cursorignore
?? _agent-return-orb-fix.md
?? _run-agy-fix.bat
?? _runtime-logs/
?? device/android-webview-kiosk/.gradle/
?? device/android-webview-kiosk/local.properties
?? docs/nabu-audio-chain.md
?? scripts/_keep.txt
?? scripts/_note.txt
?? scripts/mode3-realtime-enable.ps1
?? src/lx04_onebot/reply_router.py
?? tests/test_realtime_nabu_alignment.py
?? tests/test_reply_router.py
?? uv.lock
```

（注：本次新增代码/脚本/测试文件为 `src/lx04_onebot/reply_router.py`、`scripts/mode3-realtime-enable.ps1`、`tests/test_realtime_nabu_alignment.py`、`tests/test_reply_router.py`；其余未跟踪本地文件如 `_runtime-logs/`、`.cursorignore`、`uv.lock` 等均未纳入版本控制。）

### `git diff --stat`

```text
 config/config.example.toml                         |   15 +
 .../lx04onebot/ConversationOverlayHelper.java      |   43 +-
 .../lx04onebot/DoubaoSeeduplexNativeSession.java   | 1321 ++++++++++++++++----
 .../gundamff/lx04onebot/KioskKeepAliveService.java |    3 +-
 .../gundamff/lx04onebot/SpeakerHttpServer.java     |    1 +
 .../gundamff/lx04onebot/WakeSpeechHelper.java      |   93 +-
 scripts/device_wake_bridge.py                      |  770 +++++++++---
 src/lx04_onebot/config.py                          |   70 ++
 src/lx04_onebot/realtime/host_session.py           |    8 +
 src/lx04_onebot/web/runtime.py                     |   87 +-
 src/lx04_onebot/web/server.py                      |    6 +
 tests/test_mode3_wake_handoff.py                   |    7 +-
 tests/test_realtime_device_native_duplex.py        |    5 +-
 tests/test_realtime_native_call_route_gate.py      |  112 +-
 14 files changed, 1989 insertions(+), 552 deletions(-)
```
