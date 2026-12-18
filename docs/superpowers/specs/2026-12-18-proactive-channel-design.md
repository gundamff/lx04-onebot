# 主动通道（Proactive Channel）设计

## 目标

让 agent / 定时任务 / 长任务回报能通过一条宿主机入口，主动推送到音箱，覆盖：

- 控制表情球（含指定桌宠片段）
- 控制音箱切页/保持页
- 语音播报
- 以上组合

## 现有能力核实

| 入口 | 能做 | 不能做 |
| --- | --- | --- |
| APK `:8876` `POST /v1/speak` | 文本 TTS 或 `audio_url` 播报；拉起/保持 orb；`keep_orb` | 指定桌宠 `.webm`；调度 |
| APK `:8876` `POST /v1/show-orb` | 会话态 idle/listening/thinking/speaking/error；字幕 | 指定片段；无声音 |
| APK `:8876` `POST /v1/stop` | 停播、清 keep_orb | — |
| 宿主 `:8875` `POST /api/dsh-pet/anim` | 指定片段 | 不播 TTS |
| 宿主 `:8875` `POST /api/orb/expression` | aora 表情 id | 不播 TTS |
| 调度器 | **本仓库无** | 定时由 AstrBot / 外部 cron 触发 HTTP |

结论：公开播报契约仍在 `:8876`；缺的是「一条宿主编排入口」把 speak + 指定表情组合起来。

## 方案（已选）

在宿主 `:8875` 增加统一编排，**不改 APK、不写密钥**：

- `GET /api/proactive/capabilities` — 能力清单
- `POST /api/proactive/announce` — 一次请求组合视觉 + 可选语音

内部顺序：

1. 写入 `pet_anim` / `expression`（若有）
2. 若有 `text`/`audio_url` → `SpeakerApkClient.speak`（`:8876`）
3. 仅有视觉 → `show-orb` 或仅宿主 `play_pet_anim`/`set_expression`
4. 若指定了 `clip` 且需要展示 → `goto` 到 `dsh_pet_page_id`，保证片段页可见

`speak_base_url` 优先参数，否则 `proactive.speak_base_url_hint`。音箱不可达时仍应用宿主视觉，并返回 `speaker_error`（不假装播报成功）。

调度不进本仓库：外部每 2 小时 POST announce 即可。

## 三场景

1. **定时站起来**：外部 cron/agent → `announce{text, clip?, keep_orb:true, source:reminder}`
2. **长任务回报**：任务结束 → `announce{text:结果, state:speaking, keep_orb:true, source:task_done}`
3. **活跃气氛**：`announce{text}` 或 `announce{clip:"玩水枪"}` 或两者一起

## 桌宠表情

全量默认角色片段仍经本通道的 `clip` 字段主动触发；单击/双击/无聊为页内本地触发，见 `TRIGGER-MATRIX.md`。
