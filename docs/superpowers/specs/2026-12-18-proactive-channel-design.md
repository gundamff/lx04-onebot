# 主动通道（Proactive Channel）设计

## 目标

让**任意已连接的 agent 后端**通过宿主机统一入口主动推送到音箱，覆盖：

- 控制表情球 / 指定桌宠片段
- 控制音箱切页/保持页
- 语音播报
- 以上组合

宿主**不拥有**业务触发（站起来提醒、长任务汇报、气氛话等）；定时与文案由后端决定。本仓库不内置 cron，不安装 OS 计划任务，不内置 DSH 主动插件。

## 现有能力核实

| 入口 | 能做 | 不能做 |
| --- | --- | --- |
| APK `:8876` `POST /v1/speak` | 文本 TTS 或 `audio_url` 播报；拉起/保持 orb；`keep_orb` | 指定桌宠 `.webm`；调度 |
| APK `:8876` `POST /v1/show-orb` | 会话态 idle/listening/thinking/speaking/error；字幕 | 指定片段；无声音 |
| 宿主 `:8875` `POST /api/dsh-pet/anim` | 指定片段 | 不播 TTS |
| 宿主 `:8875` `POST /api/proactive/*` | 组合编排 | 调度 |
| OneBot `lx04_proactive_*` | 与 HTTP 同能力（连接存活时） | 替代 HTTP cron 的首选路径 |
| 调度器 | **本仓库无** | 由 DSH `@goodandready/dsh-cron` 等外部插件触发 |

## 方案

宿主 `:8875` 提供后端无关编排：

- `GET /api/proactive/capabilities`
- `POST /api/proactive/announce`
- `POST /api/proactive/report`
- OneBot：`lx04_proactive_announce` / `lx04_proactive_report`（及别名）；未请求的 `send_private_msg` → 主动播报

视觉-only（仅 clip/expression）保持 idle、清空字幕，禁止 thinking（避免 APK「准备播报…」）。

实时语音对话与主动通道彼此独立。

## 调用方示例（非宿主职责）

1. 定时提醒：后端 cron（如 dsh-cron HTTP）→ `announce{text, clip?}`
2. 长任务汇报：后端结束时 → `report{text}`（宿主不自动挂接）
3. 气氛：`announce{text}` / `{clip}` / 两者一起

详见 `docs/proactive-channel.md`。
