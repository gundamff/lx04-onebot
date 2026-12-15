IMPORTANT: _analysis-cursor.md already exists and agrees with the planned P0/P1 bridge fixes (arb_won+handoff sync suppress_competing_playback; early release_official; PromptSound logcat). Read it. If _analysis-opencode.md appears, read it too.

你是实现员。仓库 D:\\gits\\lx04-onebot-src，当前 HEAD 079e992。

先读 _analysis-brief-native-opt.md。若同目录已有 _analysis-opencode.md / _analysis-cursor.md，也一并读完再动手。

## 已有结论（必须当真）
第二轮：原生 PromptSoundPlayer MediaPlayer 播了约 4.7s「明天星期几」类简答；PLAY_AUDIO=ignore + aivs=127.0.0.1 没挡住；我们 duplex 约 3s 才就绪、约 8–9s 才可能出声；用户听到叠音后整机重启。
代码缺口：
1. 实时 arb_won / handoff_start 只 ignore PLAY_AUDIO，没有立刻 _suppress_competing_playback（含 media_session pause）。
2. _release_official_capture_for_realtime 延后到 duplex bootstrap 之后才后台跑。
3. logcat 反应式压制主要靠 NATIVE_SPEAK_RE（SpeechSynthesizer.Speak）/ ScrollText；PromptSoundPlayer / MediaPlayer 长播可能漏检。
4. 实时下禁止用 master_mute（会静掉我们的通话下行）。079e992 停止修复不要回退。

## 你要做的最小流程优化
1. 实时唤醒路径（arb_won handoff_will_start、以及 _start_realtime_handoff_session_impl 开头）同步立刻调用 _suppress_competing_playback（或等价：PLAY_AUDIO ignore + media_session pause），不要等 bootstrap。
2. 把 _release_official_capture_for_realtime 提前到 handoff 一开始就启动（可仍后台，但必须早于/并行于 duplex bootstrap，不能等 session/start 后半段）。
3. 扩展实时态对原生播报的 logcat 检测：覆盖 PromptSoundPlayer / 明显的 MediaPlayer 长播相关行（务必避免误伤闹钟 USAGE_ALARM 路径；官方闹钟优先逻辑保持）。命中后走与 realtime Speak 相同的 appops+media_session 压制，且不要 teardown call route、不要 master_mute。
4. 若仅桥侧改动仍不够「更早接住」，可在设备 APK 增加轻量 preempt（仅 AudioFocus EXCLUSIVE + 不进 MODE_IN_COMMUNICATION），在 arb_won/handoff 最早通过已有 speaker HTTP 调用；只有确有必要时才改 APK。优先桥侧。
5. 复查 settle / duplex arm 是否还能在 aivs=127.0.0.1 时更早并行（不要破坏 Nabu 对齐的 focus→WS→settle→setMode 顺序安全）。目标是缩短「原生已答完我们还没接上」的窗口，而不是盲目砍 settle。
6. 补/改单测（tests/test_realtime_*.py、test_mode3_wake_handoff.py 等），覆盖：实时 arb_won 会立刻 suppress_competing；PromptSound 类行在 realtime 会触发压制；停止修复相关行为不被破坏。

## 约束
- 不改 HOME，不卸 Nabu，不恢复不透明蓝遮罩，不扩大新产品方向。
- 保持 aivs=127.0.0.1 策略（张鹏已授权）。
- 不要 force push。改完跑相关 pytest。通过后 commit + push origin/main。
- 最终回复写明：根因、对照结论采纳了什么、改了哪些文件、测试结果、commit hash。不要部署到 X1（部署由助手做）。

开始改代码并提交推送。
