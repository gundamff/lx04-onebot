# Path B 链路耗时与模型对比（2026-12-06）

> 测试时间：2026-12-06 18:51–18:56（Asia/Shanghai）  
> 机器：家里 X1（`zhangpeng-x1`）  
> 音箱会话：AstrBot `lx04_onebot:FriendMessage:200000001`（OneBot reverse WS `ws://127.0.0.1:6200/ws`）  
> Path B host：`http://127.0.0.1:8875`（`python -m lx04_onebot --serve`）  
> 原始数据：[`evidence/path-b-model-latency-20261206.json`](./evidence/path-b-model-latency-20261206.json)

## 1. 测了什么 / 没测什么

| 阶段 | 本次是否实测 | 方法 |
| :--- | :---: | :--- |
| 官方唤醒 / logcat ASR 截获 | 否 | 只能真实口语唤醒；本轮用文本 `/api/chat` 模拟「ASR 已出字」之后的链路 |
| PhoneBox 切到表情球页 | 是 | `POST http://127.0.0.1:8765/api/goto/laoai-orb?countdown=0` |
| AstrBot / 模型等待 | 是 | AstrBot `chat_request_stats.duration`（同一 umo） |
| TTS 合成（MiMo） | 是 | `/api/tts/test` 基线 + `/api/chat` 的 wall − AstrBot duration |
| 设备开始播报 | 部分 | `/api/chat` 返回 `audio_duration_ms`（音频时长，不是起播延迟）；真实扬声器起播需口语唤醒后看 bridge/logcat |

统一提示词（短句，避免偶然性）：

> 用一句话介绍你自己，不超过20字。（第N轮/模型id）

每次 `POST /api/chat`，`play_on_host_speaker=false`（仍合成 WAV，不在电脑喇叭播放）。只切换该 LX04 会话的 `/provider <序号>`，测完一个换下一个；其它 bot（如 NapCat）未改默认池。

测前该会话在：**OpenCode** `opencode_go_deepseek_v41_flash` / `deepseek-v4.1-flash`。  
测后留在：**Google** `google_gemini_38_flash` / `gemini-3.8-flash`。

未纳入本轮循环的已配置模型：`opencode_go_gpt56_luna`（更重、更慢预期）、已禁用的 `opencode_go_beam_free`。

## 2. 整条链路各阶段（短句场景）

| 阶段 | 实测 | 说明 |
| :--- | ---: | :--- |
| PhoneBox 切页 `goto laoai-orb` | **≈57 ms** | 本机回环一次 200 OK |
| AstrBot 模型等待（短句） | **约 3.0–6.5 s** | 见下表；今日同会话 OpenCode flash 共 89 次均值约 **5.0 s**，最大约 **14.2 s** |
| TTS 合成基线（「你好，延迟测试。」） | **≈1.95 s** | Xiaomi MiMo `mimo-v2.5-tts` / 茉莉 |
| `/api/chat` 端到端 wall（短句） | **约 8.7–13.2 s** | 含 OneBot 往返 + 模型 + TTS 合成 |
| wall − AstrBot（残差，约等于 OneBot 帧 + TTS 合成 + 本地开销） | **约 5.3–7.0 s** | 短回复下残差常接近或大于模型等待 |
| 真实唤醒→ASR 出字→切页 | **本轮未测** | Path B bridge 在 ASR final 后才 `POST /api/chat`；口语唤醒才能补这一段 |

结论先说：

1. **短句场景下，Google Gemini 并没有数量级优势**；模型段大约都在 4–6 秒。  
2. **端到端 wall 里很大一块是 TTS/本地残差（约 5–7 秒）**，不是「只有 OpenCode 慢」。  
3. 若体感常见 **16–21 秒**，更可能来自：**更长回复 → 模型更久 + TTS 更久 + 播报本身**，以及未计入本轮的唤醒/ASR；今日 OpenCode flash 单次模型最长已到约 14 s。

## 3. 模型对比（同提示词）

单位：毫秒；AstrBot 列为 `duration_s × 1000`。

| 来源 | Provider ID | 模型 | 轮次 | wall 均 / 最小 / 最大 | AstrBot 均 / 最小 / 最大 | 残差均 |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: |
| Google | `google_gemini_38_flash` | `gemini-3.8-flash` | 3 | **10607** / 8667 / 11644 | **4354** / 3047 / 5016 | 6252 |
| OpenCode | `opencode_go_deepseek_v41_pro` | `deepseek-v4-pro` | 2 | 10564 / 9614 / 11514 | 4546 / 3765 / 5328 | 6017 |
| OpenCode | `opencode_go_glm53_flash` | `glm-5.3-flash` | 3 | 10621 / 9509 / 12158 | 4984 / 4000 / 6469 | 5637 |
| OpenCode | `opencode_go_deepseek_v41_flash` | `deepseek-v4.1-flash` | 3 | 12050 / 11313 / 12904 | 5078 / 4390 / 5625 | 6972 |
| OpenCode | `opencode_go_qwen38_flash` | `qwen3.8-flash` | 3 | 11913 / 10915 / 13197 | 5323 / 4859 / 5718 | 6590 |
| OpenCode | `opencode_go_kimi_k3` | `kimi-k3` | 2 | 11100 / 11074 / 11127 | 5789 / 5578 / 6000 | 5311 |
| OpenRouter | `openrouter_deepseek_v41_flash` | `deepseek/deepseek-v4.1-flash` | 2 | 11775 / 11550 / 12001 | 6071 / 5938 / 6203 | 5705 |

按 **AstrBot 模型等待均值** 从快到慢：Gemini ≈ DeepSeek Pro < GLM flash < DeepSeek flash < Qwen flash < Kimi < OpenRouter DeepSeek flash。  
按 **端到端 wall 均值**：DeepSeek Pro / Gemini / GLM 最接近（约 10.6 s）；原会话 DeepSeek flash 约 12.1 s。

## 4. 分阶段解读

```
[真实唤醒/ASR]  --本轮未测-->  [切页 ~57ms] --> [AstrBot/模型 ~3–6s 短句] --> [TTS 合成 ~2s+] --> [设备播报]
                                      ^
                          文本 /api/chat 从这里开始测
```

- **慢点主要不在切页**（几十毫秒）。  
- **短句下模型段约 3–6 秒**；Gemini 最好一轮约 3.0 s，OpenCode DeepSeek flash 本轮约 4.4–5.6 s。  
- **TTS + 本地残差约 5–7 秒**，和模型段同量级，甚至更大。  
- 因此「换成谷歌」对短句体感可能略好，但**很难单独把 16–21 秒降到「秒回」**；要再抠需要缩短回复、加快/流式 TTS，或并行合成。

## 5. 会话最终状态

- 已执行 `/provider 1`，`/provider` 列表标记：`google_gemini_38_flash (gemini-3.8-flash) 👈`  
- 仅该 LX04 会话覆盖；未改全局 `provider_pool` 顺序。

## 6. 后续若要补全「唤醒/ASR」段

在音箱上真实说一句短问题，同时抓 `device_wake_bridge.py` 日志中的：

- 唤醒行时间戳  
- `MSG_ASR_FINAL_RESULT` / 出字时间  
- `phonebox goto ok`  
- `chat_wait_s=...`  
- TTS 起播 / `tts_done_logcat`

把这些戳补进同目录 evidence 即可与本报告的模型段对齐。
