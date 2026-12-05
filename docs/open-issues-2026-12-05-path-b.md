# 2026-12-05 Path B 未收完问题（Asia/Hong_Kong）

> 分支：`feat/path-b-official-asr-intercept`（21:46 实机基线 **`c5d7359`**；今晚已在同分支完成 #7–#11 代码实现、70 项 pytest 回归、Chrome 800×480 / 533×320 实测截图与 Debug APK 构建；待家网实机安装验证）。
> 本页记录当天实机仍未收完的问题、已做修复与待验证项，并对照公开参考项目。
> **边界**：不反编译、不安装 Nabu；不改 HOME；不把官方截流主路换成自建云端 ASR；模式 3 最后做。
> 同步：[Issue #3](https://github.com/gundamff/lx04-onebot/issues/3)、[`overnight-goal-2026-12-05.md`](overnight-goal-2026-12-05.md)、[`phonebox-companion.md`](phonebox-companion.md)。

## 参考项目对照（必须）

| 项目 | 是什么 | 与我们 Path B 的关系 |
| :--- | :--- | :--- |
| [Goldloli/xiaoai-deepseek-lx04](https://github.com/Goldloli/xiaoai-deepseek-lx04) | **旁路截官方 ASR**（logcat 读识别文本），不是重做麦克风；官方唤醒/ASR/TTS 能力未整个关掉；DeepSeek 分流问才临时主播放静音压原生抢答，再用原生 TTS 播回答 | 我们 Path B 同属「官方 ASR 截流」路线：主机 `device_wake_bridge.py` 截 `MICO.cap` / `MICO.speech` 终稿 → OneBot/AstrBot → 设备侧 TTS；另加表情球 UI、`master_mute` / `IAudioService` / `LocalAudioGate` 压官方播报 |
| [huacao59109/deploy-nabu-lx04](https://github.com/huacao59109/deploy-nabu-lx04) | LX04 上的 **Nabu 部署仓**；应用以签名 APK 发布，**源码不公开** | 只作部署/实时语音形态对照。本项目**不装 Nabu、不反编译、不改 HOME** |
| [mewmix/nabu](https://github.com/mewmix/nabu) | 安卓本地 TTS/LLM 试验台（Kokoro / Gemma 等），**只是重名** | **不是** LX04 上的 Nabu；与表情球/小爱截流无关，勿混用 |
| [ersinkoc/phonebox](https://github.com/ersinkoc/phonebox) | 开源伴随屏（Pages / Custom HTML / Agent API） | **仅公开接口参考**；不 fork、不 vendor APK。表情球做成 PhoneBox 页面；配置进电脑管理页 |

### 我们还不丝滑的差距（对照上表）

1. **Mute 时机**：曾在「播自己的 TTS 时才 mute」上打转；讲笑话实测（约 21:00 HK）mute 太晚是叠音主因。`3daf6c9` fast-mute + `c5d7359` `LocalAudioGate` 后，**21:46 用户反馈「这次好多了」——叠音已缓解、未关单**。
2. **出球冷启动**：唤醒→表情球曾约 **6s**。`ff848da` 保活预热已装，**待验证**。
3. **对话延迟**：live 样本（19:54 HK）ASR→OneBot ≈**11s**（主因）；OneBot→`tts_play` ≈**3s**。延迟主要在 OneBot/AstrBot 段，不是「缺环形缓冲」。
4. **官方通道仍可能冒出来**：第 9 条（停在表情球再唤醒后官方自己出声）说明会话收尾/mute 复位仍有洞。
5. **显示与 PhoneBox 集成**：长句裁切、播完不回待机、假频谱；以及「表情球作 PhoneBox 页面 + 配置进管理页」尚未落地。

## 未收完问题清单

### 1) 官方 TTS 先出声、与我方叠音 — P0（已缓解，未关单）

- **现状（早）**：唤醒后讲笑话，原生先出声，过一会我方跟上，仍叠音。
- **已做**：`86a957e` keep-mute + `STREAM_ALARM`；`e8cb41f` `master_mute`；`3daf6c9` arb WON/ASR final fast-mute；`1029f36` 清 logcat + ScrollText 限唤醒窗口；`c5d7359` 设备侧 `LocalAudioGate`。
- **21:46 实机**：用户反馈「这次好多了」。同句叠音明显好转，先记作缓解。

### 2) 唤醒到表情球偏慢（约 6s）— P1

- **现状**：休眠醒屏 + 强停冷启动。
- **已做**：`ff848da` 保活预热。
- **仍待验证**：连续唤醒出球是否明显快于约 6s。PhoneBox 页面化后，「出球」应变为切到 PhoneBox 表情球页，冷启动路径可能改写。

### 3) 识别文本到手 → 出声仍慢 — P1

- **现状**：ASR→OneBot ≈11s；OneBot→`tts_play` ≈3s。
- **已做**：截流去重（`04dd5f3`、`71b2b55` 等）；延迟归因已记入本页。
- **下一步**：拆 OneBot/AstrBot 排队与 TTS 合成耗时；避免二次 `mico_speech` 触发双回复。**不要**为此把主路换成自建云端 ASR。

### 4) Path A（AudioRecord + 主机 SAPI）设备麦中文识别仍走不通 — P2 / 旁路

- **现状**：稀疏交织/高 ZCR 等已部分修补（`feat/path-a-audiorecord-stt`，尖端 `5b0051c`），设备麦中文识别仍不可靠。
- **定位**：仅作旁路；现网主路径是 Path B。

### 5) Path C（开源识别 + 自定义唤醒）— 备案

- **现状**：已降为备案，**未实现**；无独立实现提交，不推空分支内容。

### 6) PhoneBox 挂断后自动再播 — P1

- **现状**：挂断回 PhoneBox 后偶发官方/残留再播。
- **已做**：`97c175c` 挂断前 remute。
- **仍待验证**：完整一轮对话结束后是否还会第二段播报。与第 9 条可能相关。

### 7) 长回复文字被裁切，应做滚动 — P1（已代码修复 + 本地 Chrome 800×480 / 533×320 验证，待实机复测）

- **现状（21:46，「讲个笑话」截图，安装 `c5d7359`）**：笑话正文左右被屏幕圆角切掉；绿色问句「讲个笑话」叠在白色答句上方；底层隐约还有一层更淡的字。没有横向或区域内滚动。
- **今晚已做**：
  - `phonebox-orb.html` 与 `index.html` / `app.css` / `app.js` 均重构字幕区为带圆角安全边距（左右留白 ≥34–40px、底部避让胶囊）的可滚动提词框（`#pbAiScroll` / `#orbAiScrollBox`），支持自动平滑滚动与触控暂停；
  - 绿色问句在答句到达约 2.2s 后自动淡出收起（`is-collapsed` / `is-question-collapsed`），不再永久挡住答案；
  - `#orbStage.has-dialog-captions #orbMonoCaption { display: none !important; }` 彻底消除底层残影叠字。
- **本地验证（Chrome 无头实测）**：`800×480`（`scrollHeight=417 > clientHeight=255`，`scrollTop=105`，`boxLeft=88 / boxRight=712`，`question_collapsed=true`）与 LX04 hdpi `533×320`（`scrollHeight=378 > clientHeight=153`，`scrollTop=154`，`ghost_mono_display=none`）均通过截图与 DOM 核验。

### 8) 播完不回待机，表情球停住 — P1（已定位根因 + 代码修复 + 本地验证，待实机复测）

- **现状**：TTS 结束后仍停在表情球，未自动回到 PhoneBox 官方待机；球脸停在「暂停条」，不再动画。
- **今晚定位到的根因**：
  1. `scripts/device_wake_bridge.py` 中 `global _last_scroll_suppress_at` **未在模块顶层初始化**，一遇到 `ScrollTextActivity` / `SpeechSynthesizer.Speak` 就抛 `NameError` 把桥接主循环直接打崩，导致后续 `tts_play completed` 与挂断回 PhoneBox 彻底失效；
  2. `app.js` 450ms 轮询误判 `typeof window.renderOrbView === "function"`（在 IIFE 内部恒为 `false`），导致页面永远不更新表情球状态；
  3. 表情球空闲样式像两条静止暂停杠（`||`）。
- **今晚已做**：
  - 初始化 `_last_scroll_suppress_at = 0.0`，抽离 `process_logcat_line()` 并包裹 `try/except` 保证桥接永不崩溃；
  - 修复 `app.js` 轮询调用 `window.Lx04WebApp.setOrbState`，在 `aora-fallback.css` 与 `phonebox-orb.html` 为表情球加入自然眨眼、漂移与说话口型；
  - TTS 播报结束三路协同回主页：`WakeSpeechHelper` 与桥接上报 `POST /api/orb/tts-done`、`device_wake_bridge.py` 调 PhoneBox `POST /api/goto/1?countdown=0`、`phonebox-orb.html` 自动触发 `phonebox.goto("1")` + PhoneBox `idleSec: 15` 兜底；安全超时挂断改用 `force=True` 破除 `_device_speech_active` 死锁；旧壳 `MainActivity` 亦补 `scheduleAutoStandbyAfterTts()`。
- **本地验证**：Mock PhoneBox HTTP 服务 + Chrome 实测收到 `POST /api/goto/1?countdown=0` 且 `returnedHomeCount >= 1`。

### 9) 停在表情球时再次唤醒：无我方输出，稍后官方自己出声 — P0（已定位根因 + 代码修复 + 单测验证，待实机复测）

- **现状**：第二轮能唤醒、有界面反应，但没有我方 TTS；过一会官方原生播报自己出来。
- **今晚定位到的复合根因**：
  1. 上述 `_last_scroll_suppress_at` `NameError` 崩溃后，第二轮日志根本无人处理，官方小爱顺理成章自己出声；
  2. 新一轮 `ARB_WON` 未清空 45s 去重窗口（`_last_text` / `_last_at`）及 `_device_speech_active` 脏状态，同句（如再次说「讲个笑话」）会被静默吞掉；
  3. `AudioServiceMuteGuard.acquire_fast()` 与 `LocalAudioGate.acquire()` 看到内存 `active=true` 时跳过真实 `isMasterMute` 检查，外部清静音后未重申 `setMasterMute(true)`；
  4. `_dismiss_official_speech_ui()` 误发 `KEYCODE_BACK` 会把自家界面退掉；`WakeSpeechHelper` 播完未释放 AudioFocus，且旧壳在 `official_intercept` 下仍误调 `startLevelMeterOnly()` 抢占麦克风。
- **今晚已做**：
  - `on_arbitration_won()` 引入 `_wake_epoch`，每次新唤醒强制重置 `_last_text` / `_last_at` / `_device_speech_active` 并取消陈旧定时器；
  - `AudioServiceMuteGuard.acquire_fast()` 与 `LocalAudioGate.acquire()` 重入时强制查真实 `isMasterMute`，若被外部清掉立刻重申 `setMasterMute(true)`；
  - 移除 `_dismiss_official_speech_ui()` 中的 `KEYCODE_BACK`；`WakeSpeechHelper` 补 `abandonAudioFocusLocked()`；`MainActivity` 在 `official_intercept` 模式下不再启动 `startLevelMeterOnly()`。
- **本地验证**：`test_wake_bridge_no_nameerror_and_round2_same_utterance_produces_our_tts` 与 `test_audio_mute_guard_reasserts_when_external_unmute_happens` 全绿（模拟卡在表情球 + 外部清静音 + 10s 后同句「讲个笑话」第二轮完整输出我方第 2 轮回复与 `ACTION_PLAY_TTS`）。

### 10) 频谱条仍是假的 — P2（已代码修复 + 本地 WAV/Chrome 验证，待实机复测）

- **现状（早）**：`app.css` 存在 `height: 100% !important` 覆盖 JS `style.height`，`aora-fallback.css` 在 `is-quiet` 下 `visibility: hidden` 且 `@media (max-height: 360px)` 把波形压成 `8×3px`，同时 Path B TTS 由 Android `MediaPlayer` 播放，WebView 根本拿不到音频数据。
- **今晚已做**：
  - 新增纯标准库 5 段真实 PCM WAV Goertzel 频谱提取器（`src/lx04_onebot/tts/spectrum.py`，20fps / 50ms，220/520/1050/2100/3600 Hz，严格 `SILENCE_RMS_GATE = 0.005`，静音严格输出 `[0,0,0,0,0]`）；
  - 服务端暴露 `GET /api/audio/<name>/spectrum` 并在 `/api/orb` 下发 `audio_spectrum_url` + `tts_started_at_ms` + `tts_duration_ms`；
  - `phonebox-orb.html`、`app.js`、Android `WakeSpeechHelper.startTtsSpectrumSync()` 全部改用 `scaleY` 驱动真实 5 段频谱，移除所有假 `listening-fallback` 装饰动画，修复 `max-height: 360px` 媒体查询。
- **本地验证**：纯静音 WAV 严格全零、低/中/静音停顿/高频多段 WAV 准确对应各频段；Chrome 实测静音 `[0,0,0,0,0]` vs 播报 `[0.36,0.37,1.0,0.90,0.30]` → `[0.28,1.0,0.29,0.28,1.0]` 动态起伏。

### 11) 表情球作为 PhoneBox 页面 + 配置进管理页 — P0（已落地 + Mock PhoneBox/Chrome/APK 构建验证，待实机配对测试）

- **今晚已落地**（详见 [`phonebox-companion.md`](phonebox-companion.md)）：
  - **PhoneBox 页面**：`/phonebox/orb` + `src/lx04_onebot/phonebox/client.py` + `scripts/phonebox_sync.py`（公开 `GET/PUT /api/settings`、`POST /api/goto/<page>?countdown=0`、`POST /api/push/<key>`，**绝不反编译/fork/vendor PhoneBox APK**）；
  - **电脑管理配置页 + 两个正交下拉**：`/phonebox/settings` 与 `/settings` 改为「维度 A · 对话模式 × 维度 B · 唤醒来源」两个下拉并校验矩阵（`stock_xiaoai + custom_kws` 拒绝）；音箱 4 寸屏 `/settings?device=1` 与 Android 布局锁定只读，不提供配置录入；
  - **端口分离**：本仓默认端口改为 **`:8875`**（`DEFAULT_WEB_PORT = 8875`），**永不抢占 PhoneBox `:8765`**；启用跨端口 CORS；
  - **后台服务播报**：`KioskKeepAliveService` 支持 `ACTION_PLAY_TTS` 直接由 `WakeSpeechHelper.playExternalTtsService` 播报，在 `phonebox_page` 模式下无需拉起 `MainActivity` 盖住 PhoneBox（旧覆盖层已降级标为过渡兼容）。
- **外部阻塞（诚实记录，留待明早家网实机核验）**：
  - 今晚运行环境位于公司网段（`192.168.0.197`），无法直连家中 LX04（`192.168.31.80:5555`，序列号 `21065/A9NJ92919`），因此 **APK 安装与真实 LX04 / PhoneBox 硬件闭环尚未实机跑过**。
  - Debug APK（`:app:assembleDebug` + `:reopen:assembleDebug`）已在本机 Gradle 构建成功；明早在家里电脑上执行安装、PhoneBox 页面同步并跑 2 轮实机语音冒烟即可闭环验收。

## 相关提交（Path B，节选）

`c5d7359` `600a6cb` `1029f36` `3daf6c9` `e8cb41f` `86a957e` `ff848da` `97c175c` `9f8926d` `5b3592d` `04dd5f3` `71b2b55` `bc0a44c` `a1ef635`

## Live 延迟样本摘要（2026-12-05 19:54 HK）

| 段 | 约耗时 |
| :--- | ---: |
| 唤醒 → 官方 ASR final | 2.9s |
| ASR final → OneBot ok | 11.0s |
| OneBot ok → tts_play | 3.0s |
| 唤醒 → 首包 tts_play | 16.4s |
