# Path B 已知问题与工程进展

> 本文记录 **老爱桌面（`lx04-onebot`）** 当前主交付路径 **原生唤醒 + 轮次对话（Path B：`LX04_ASR_MODE=official_intercept`）** 的已知问题、已落地修复与待优化方向。
> **工程边界**：保持 `MicoLauncher` 为系统 HOME；不反编译/fork/vendor PhoneBox APK；不把已跑通的 Path B 官方 ASR 截流替换成未验证的云端自建 ASR；实时语音（`realtime-adapter`）与自定义 KWS（`custom_kws`）留作后续阶段。

---

## 1. 已修复的核心显示与会话问题

以下问题均已定位根因、落地代码修复并补齐自动化回归测试（见 [`tests/test_overnight_acceptance_2026_12_05.py`](../tests/test_overnight_acceptance_2026_12_05.py) 与 [`tests/test_path_b_wake_stability_and_thinking_ui.py`](../tests/test_path_b_wake_stability_and_thinking_ui.py)）：

1. **长回复字幕被 4 寸屏圆角裁切 / 叠字**
   - 重构 `phonebox-orb.html`、`phonebox/client.py`（`custom-html-only` 片段）与 `index.html` 字幕区为紧凑底部字幕坞（安全左右边距、自动滚动与触控暂停），问句在答句到达后自动收起，消除底层残影叠字。
   - 新增 `lx04_onebot.text.markdown_to_speaker_plain` 及 WebView-61 安全前端 `mdToPlain()`，在字幕展示与 TTS 合成前统一剥离 Markdown 标记。
2. **播完不回待机 / 表情球停滞**
   - 修复 `scripts/device_wake_bridge.py` 模块级状态初始化与异常隔离，防止桥接主循环中断；修复 `app.js` 轮询调用路径并为降级表情球补齐自然眨眼与说话口型；TTS 结束后通过 `/api/orb/tts-done` + PhoneBox `POST /api/goto/home?countdown=0` + `idleSec` 兜底回到 PhoneBox 待机主页。
3. **再次唤醒无我方输出 / 外部解静音后官方抢答**
   - 在 `on_arbitration_won()` 引入 `_wake_epoch`，每次新唤醒重置去重窗口与陈旧定时器；`AudioServiceMuteGuard` 与设备侧 `LocalAudioGate` 重入时均校验真实 `isMasterMute` 状态并及时重申静音；播报结束后正确释放 `AudioFocus`，且 `official_intercept` 模式下不再额外抢占麦克风。
4. **频谱条无真实音频联动**
   - 新增纯标准库 5 段 PCM WAV Goertzel 频谱提取（`src/lx04_onebot/tts/spectrum.py`，暴露 `/api/audio/<name>/spectrum`），静音严格归零，播报时跟随真实音频动态起伏。
5. **表情球页面化与电脑端配置**
   - 完成 PhoneBox 公开 HTTP API 客户端与同步脚本（`scripts/phonebox_sync.py --install --custom-html-only`），将 `laoai-orb` 写入 PhoneBox；宿主机默认端口固定为 `:8875`（避开 PhoneBox `:8765`）；音箱 4 寸屏锁定不展示配置表单，统一在电脑端 `/phonebox/settings` 配置。
6. **官方闹钟与提醒兼容**
   - 保持 `com.xiaomi.micolauncher` 的 `PLAY_AUDIO` 在空闲期为 `allow` / `default`，仅在活跃对话窗口内临时抑制，并监听闹钟事件立即解除静音，避免屏蔽官方闹钟与提醒。

---

## 2. 仍在持续优化的已知差距

### 1) 原生抢答叠音（已显著缓解，持续观察边界场景）

- **根因**：若静音门控介入晚于原厂 `SpeechSynthesizer.Speak`，会出现原厂先发声、我方 TTS 后跟上的叠音。
- **当前方案**：默认允许原厂极短唤醒确认（「我在」），随后在宽限窗结束或收到 `ASR_FINAL` / `ScrollText` 时立刻由设备侧 `LocalAudioGate` + 宿主机 `AudioServiceMuteGuard` 介入 `master_mute`；我方 TTS 播报前解除静音并走 `STREAM_ALARM`。
- **后续关注**：在连续多轮对话、网络抖动或外部打断场景下继续观察是否偶发残留原生播报。

### 2) 端到端响应延迟（P1）

- **观测数据**（详见 [`docs/path-b-latency-model-compare-20261206.md`](path-b-latency-model-compare-20261206.md)）：
  - PhoneBox 切页 `goto laoai-orb` 约 **57 ms**（不是瓶颈）；
  - 短句场景下，`/api/chat` 端到端 wall 耗时约 **8.7–13.2 s**（其中 LLM/AstrBot 等待约 **3.0–6.5 s**，TTS 合成与本地残差约 **5.3–7.0 s**，未计约 2–3 s 的唤醒与官方 ASR）；
  - 长回复在无流式 TTS 情况下体感可达 **16–21 s**。
- **已落地（按句分段 TTS）**：主机侧将回复按句拆分后**并行合成**各段 WAV，再拼接为单一 `audio_url`，保持现有 STREAM_ALARM / 字幕 / 静音门控 / `tts_done` 单次播完逻辑不变；`/api/chat` 额外返回 `audio_segments`、`tts_first_seg_ms`、`tts_total_synth_ms` 指标。长回复的 TTS 墙钟更接近「最慢一句」而非「各句相加」。
- **仍待**：设备侧按段队列起播（首句合成完即可出声，不必等拼接）；厂商真正流式 TTS；继续压缩 OneBot/AstrBot 等待。不要抛弃已跑通的 Path B 官方 ASR 截流主路径。

### 3) 唤醒切页与设备侧冷启动

- 切入 PhoneBox `laoai-orb` 页面本身耗时极低（毫秒级），但在设备休眠醒屏或后台服务被 `micolauncher` 清理后仍可能出现冷启动开销；可搭配独立 UID 看护包 `:reopen` 与后台保活预热持续观察。

### 4) 非主路径边界

- **Path A（`AudioRecord` + 主机 SAPI）**：中文设备麦识别可靠度不足，保持非主路径定位。
- **自定义 KWS（`custom_kws`）与全双工实时对话（`realtime-adapter`）**：属于后续规划，当前未交付生产实现。
