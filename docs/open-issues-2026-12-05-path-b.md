# 2026-12-05 Path B 未收完问题（Asia/Hong_Kong）

> 分支：`feat/path-b-official-asr-intercept`（尖端含 `1029f36` / `3daf6c9` 等）。
> 本页记录当天实机仍未收完的问题、已做修复与待验证项，并对照公开参考项目。
> **边界**：不反编译、不安装 Nabu；不改 HOME。

## 参考项目对照（必须）

| 项目 | 是什么 | 与我们 Path B 的关系 |
| :--- | :--- | :--- |
| [Goldloli/xiaoai-deepseek-lx04](https://github.com/Goldloli/xiaoai-deepseek-lx04) | **旁路截官方 ASR**（logcat 读识别文本），不是重做麦克风；官方唤醒/ASR/TTS 能力未整个关掉；DeepSeek 分流问才临时主播放静音压原生抢答，再用原生 TTS 播回答 | 我们 Path B 同属「官方 ASR 截流」路线：主机 `device_wake_bridge.py` 截 `MICO.cap` / `MICO.speech` 终稿 → OneBot/AstrBot → 设备侧 TTS；另加表情球 UI、`master_mute` / `IAudioService` 压官方播报 |
| [huacao59109/deploy-nabu-lx04](https://github.com/huacao59109/deploy-nabu-lx04) | LX04 上的 **Nabu 部署仓**；应用以签名 APK 发布，**源码不公开** | 只作部署/实时语音形态对照。本项目**不装 Nabu、不反编译、不改 HOME**；丝滑全双工体验无法从公开材料完整还原内部实现 |
| [mewmix/nabu](https://github.com/mewmix/nabu) | 安卓本地 TTS/LLM 试验台（Kokoro / Gemma 等），**只是重名** | **不是** LX04 上的 Nabu；与表情球/小爱截流无关，勿混用 |

### 我们还不丝滑的差距（对照上表）

1. **Mute 时机**：Goldloli 在走 DeepSeek 分支时立刻做临时主播放静音，压住原生抢答。我们曾在「播自己的 TTS 时才 mute / unmute」上打转；`e8cb41f` 改 `STREAM_ALARM` 仍叠音。讲笑话实测（约 21:00 HK）：`arb WON`≈20s，官方 ScrollText≈23s 已播，`master_mute`≈28s 才下手，我方 TTS≈38s —— **mute 太晚是叠音主因**。`3daf6c9` / 热更侧改为 arb WON 即 fast-mute，**待用户再试**。
2. **出球冷启动**：唤醒→表情球曾约 **6s**（休眠醒屏 + `UNWAKEUP` 后应用被强停导致冷启动）。`ff848da` 保活预热已装，**待验证**是否明显缩短。
3. **对话延迟**：拿到识别文本后到出声仍慢。一次 live 样本（19:54 HK）：唤醒→ASR final ≈2.9s；ASR final→OneBot ok ≈**11s**（主因）；OneBot→`tts_play` ≈**3s**；唤醒→首包 TTS ≈16.4s。Goldloli 问答在音箱本机分流、Nabu 公开材料偏实时语音，我们中间多了一段主机 OneBot/AstrBot。
4. **官方先出声**：在 mute 未抢到窗口时，官方 TTS 先出、我方后到，两路叠音；与 Goldloli「先静音再播自己的」时序相反。

## 未收完问题清单

### 1) 官方 TTS 先出声、与我方叠音 — P0

- **现状**：用户唤醒后讲笑话，原生先出声，过一会我方回复跟上，仍叠音。
- **已做**：
  - `86a957e` 播报期间保持 mute，回复走 `STREAM_ALARM`
  - `e8cb41f` 优先 `master_mute` + keep-mute TTS（仍失败）
  - `3daf6c9` / 相关热更：arb WON / ASR final 即 fast-mute，抢在官方 `Speak` 前
  - `1029f36`：bridge 启动清 logcat；ScrollText 限制在唤醒窗口（减误触发）
- **仍待验证**：fast-mute 后官方是否还先出声；我方 TTS 是否仍可听。

### 2) 唤醒到表情球偏慢（约 6s）— P1

- **现状**：休眠醒屏 + 上一轮结束后系统强停应用 → 冷启动。
- **已做**：`ff848da` 保活预热（hangup/force-stop 后预热驻留；出球前亮屏/解锁屏）。
- **仍待验证**：连续唤醒出球是否明显快于约 6s。

### 3) 识别文本到手 → 出声仍慢 — P1

- **现状**（live 样本，秒级 bridge 日志）：ASR→OneBot ≈11s；再加 ≈3s 到 `tts_play`。
- **已做**：Path B 截流与去重（`04dd5f3`、`71b2b55` 等）；延迟归因已记入本页。
- **仍待验证 / 下一步**：拆 OneBot/AstrBot 排队与 TTS 合成耗时；避免二次 `mico_speech` 触发双回复。

### 4) Path A（AudioRecord + 主机 SAPI）设备麦中文识别仍走不通 — P2 / 旁路

- **现状**：稀疏交织/高 ZCR 等已部分修补（`feat/path-a-audiorecord-stt`，尖端 `5b0051c`），设备麦中文识别仍不可靠。
- **定位**：仅作旁路；现网主路径是 Path B。

### 5) Path C（开源识别 + 自定义唤醒）— 备案

- **现状**：已降为备案，**未实现**；无独立实现提交，不推空分支内容。

### 6) PhoneBox 挂断后自动再播 — P1

- **现状**：挂断回 PhoneBox 后偶发官方/残留再播。
- **已做**：`97c175c` 挂断前 remute。
- **仍待验证**：完整一轮对话结束后是否还会第二段播报。

## 相关提交（Path B，节选）

`1029f36` `3daf6c9` `e8cb41f` `86a957e` `ff848da` `97c175c` `9f8926d` `5b3592d` `04dd5f3` `71b2b55` `bc0a44c` `a1ef635`

## Live 延迟样本摘要（2026-12-05 19:54 HK）

| 段 | 约耗时 |
| :--- | ---: |
| 唤醒 → 官方 ASR final | 2.9s |
| ASR final → OneBot ok | 11.0s |
| OneBot ok → tts_play | 3.0s |
| 唤醒 → 首包 tts_play | 16.4s |

