# 2026-12-05 Path B 未收完问题（Asia/Hong_Kong）

> 分支：`feat/path-b-official-asr-intercept`（当前安装尖端 **`c5d7359`**，含设备侧 `LocalAudioGate`）。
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

### 7) 长回复文字被裁切，应做滚动 — P1（今晚目标）

- **现状（21:46，「讲个笑话」截图，安装 `c5d7359`）**：笑话正文左右被屏幕圆角切掉；绿色问句「讲个笑话」叠在白色答句上方；底层隐约还有一层更淡的字。没有横向或区域内滚动。
- **要求**：文字显示做成滚动（可验收：长句完整可读、不裁切、不永久叠问句）。

### 8) 播完不回待机，表情球停住 — P1（今晚目标）

- **现状**：TTS 结束后仍停在表情球，未自动回到 PhoneBox 官方待机；球脸停在「暂停条」，不再动画。
- **要求**：语音输出完自动切回 PhoneBox 待机；表情球不再死滞。落地优先走 PhoneBox 空闲回主页，而不是长期覆盖层 Activity。

### 9) 停在表情球时再次唤醒：无我方输出，稍后官方自己出声 — P0（今晚目标）

- **现状**：第二轮能唤醒、有界面反应，但没有我方 TTS；过一会官方原生播报自己出来。
- **初步怀疑**：挂断后 mute / 会话状态 / 音频焦点未复位。
- **要求**：该状态下再次唤醒能正常我方输出，不要等官方自己冒出来。

### 10) 频谱条仍是假的 — P2（今晚目标）

- **已做**：`5b3592d` / `9f8926d` 曾改为「真实频谱」。
- **现状**：实机仍不像跟音频走；21:46 截图左侧也看不到波形。
- **要求**：频谱跟真实音频走（可验收：播 TTS 时条动、静音时基本不动）。

### 11) 表情球作为 PhoneBox 页面 + 配置进管理页 — P0（今晚目标，新增）

- **用户原话**：希望精灵球作为 PhoneBox 的一个页面出现，配置页也集成到 PhoneBox；音箱小屏不再做配置，要配置从 PhoneBox 管理页做。
- **落地口径**（已判定可行）：
  - 不反编译、不 fork、不 vendor PhoneBox APK；官方仓仅作接口参考。
  - 表情球 = PhoneBox 页面（Pages + Custom HTML 或网页地址组件）；唤醒切页；播完走 PhoneBox 空闲回主页。
  - 配置在电脑 PhoneBox 管理页（常见 `http://127.0.0.1:8765/settings`）；两个下拉（维度 A/B）；不往原生设置列表硬塞一级菜单。
  - 本仓预览现网 `:8875`，**勿抢 PhoneBox 8765**。
  - 截流/mute/TTS/保活仍在本仓服务；页面只显示与点按。
  - 不做：装 Nabu、改 HOME、模式 3 全面实现、伴随屏塞进基础终端、用自建云端 ASR 推掉官方截流。

## 相关提交（Path B，节选）

`c5d7359` `600a6cb` `1029f36` `3daf6c9` `e8cb41f` `86a957e` `ff848da` `97c175c` `9f8926d` `5b3592d` `04dd5f3` `71b2b55` `bc0a44c` `a1ef635`

## Live 延迟样本摘要（2026-12-05 19:54 HK）

| 段 | 约耗时 |
| :--- | ---: |
| 唤醒 → 官方 ASR final | 2.9s |
| ASR final → OneBot ok | 11.0s |
| OneBot ok → tts_play | 3.0s |
| 唤醒 → 首包 tts_play | 16.4s |
