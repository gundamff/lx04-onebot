# 第二轮原生先答 + 叠音 + 整机重启：流程优化对照分析

日期：2026-12-13。仓库：D:\gits\lx04-onebot-src，当前 HEAD 079e992。
只分析与给出可落地改动建议。实现由 agy 先做；本材料给 OpenCode / Cursor / agy 对照。

## 用户事实（必须当真）
- 第一轮正常；点停止也正常。079e992 停止修复不要回退。
- 第二轮崩溃前，用户明确听到原生小爱回复和我们的回复同时响起。
- 第二轮问题：「明天星期几」。原生很快给结论，我们介入晚。
- 用户多次认为崩溃与原生冲突有关。

## 日志时间线（epoch 47）
- 19:02:54 唤醒
- 19:02:55 桥确认 PLAY_AUDIO=ignore、aivs=127.0.0.1
- 19:02:57 duplex 就绪
- 19:03:00 first PCM
- 原生 MediaPlayer 写出约 4.74s 音频，约 19:03:00–19:03:01 结束，完成回调标 PromptSoundPlayer（无回复文字，时长远超唤醒提示音）
- 我们 24k 音轨 19:03:02.310 flush/start，19:03:03.459 underrun 后恢复
- 日志未直接拍到重叠，但不能否定用户听到的叠音
- 19:03:05 左右整机突然重启，无 shutdown，Last boot reason usb
- 桥随后退出，现仍停着

## 代码现状（079e992）关键缺口
1. 实时 arb_won / handoff_start 只做 `_ignore_mico_play_audio` + `_suppress_phonebox_audio`，**不**立刻调 `_suppress_competing_playback()`（内含 `cmd media_session dispatch pause`）。
2. `_release_official_capture_for_realtime`（dismiss UI + suppress_competing）是在 `_start_realtime_handoff_session_impl` 里 **后台线程延后** 才跑（约 3212 行），晚于 duplex bootstrap。
3. PLAY_AUDIO=ignore + aivs=127.0.0.1 **未能**挡住 PromptSoundPlayer 这段 ~4.7s MediaPlayer 播放（离线/本地简答仍可能出声）。
4. 设备侧 AudioFocus EXCLUSIVE 要等 duplex session 启动后才申请；在那之前原生可先播完简答。
5. 我们介入晚：唤醒→duplex 就绪约 3s；可能出声约 8–9s。简答类问题原生 2–3s 内就答完。
6. 实时模式刻意不用 master_mute（会静掉我们的 STREAM_VOICE_CALL/ALARM）。不要为压原生而重新引入 realtime 下的 master_mute。

## 约束
- 不要扩大成新产品方向
- 不要恢复不透明蓝色遮罩
- 不要改 HOME，不要卸载 Nabu
- 不要抑制用户未同意的东西；aivs 回环是张鹏 17:24「做」授权的，保持 127.0.0.1
- 不要回退 079e992 停止修复
- 官方闹钟/提醒仍需能响（PLAY_AUDIO=allow 在闹钟优先路径）

## 请各自回答（对照）
A. 根因判断：原生简答为何在 PLAY_AUDIO=ignore + aivs 回环下仍能播？和我们介入晚、叠音、随后重启的因果链。
B. 最小流程改动（按优先级）：唤醒/arb_won 起如何更早压掉原生播报；如何让我们更早接住简答；是否需要设备侧额外动作（早要 AudioFocus、加强 pause、检测 PromptSound/MediaPlayer 再压一次等）。
C. 明确不要做的事。
D. 建议改哪些文件/函数，以及对应测试怎么补（优先现有 tests/test_realtime_*.py、test_mode3_wake_handoff.py）。
E. 风险：会不会误伤闹钟、会不会让 HAL 冲突更糟。

实现方（agy）在对照后直接改代码、跑相关单测；通过后提交并推送。只改桥/主机则部署到 X1 Path B 并拉起桥；APK 变了才装音箱。
