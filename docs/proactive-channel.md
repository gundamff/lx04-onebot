# 主动通道（后端无关）

宿主 `:8875` 只提供**编排能力**，不拥有业务触发（站起来提醒、长任务汇报、气氛话等）。  
定时与业务逻辑由已连接的 agent 后端决定；本仓库**不内置 cron**，也**不安装 OS 计划任务**。

音箱实时语音对话（realtime）与本通道彼此独立：主动 HTTP/OneBot 播报不会接管实时双工。

## 能力

| 能力 | 入口 |
| --- | --- |
| 探测 | `GET /api/proactive/capabilities` |
| 说话 / 片段 / 表情 / 组合 | `POST /api/proactive/announce` |
| 长任务结果汇报 | `POST /api/proactive/report` |
| 仅桌宠片段 | `POST /api/dsh-pet/anim` |
| 仅 expression | `POST /api/orb/expression` |
| OneBot | `lx04_proactive_announce` / `lx04_proactive_report`（及别名） |

配置：`[proactive] speak_base_url_hint = "http://<音箱局域网IP>:8876"`。

## HTTP 契约

### 组合播报

```bash
curl -s -X POST http://127.0.0.1:8875/api/proactive/announce \
  -H 'Content-Type: application/json' \
  -d '{"text":"该站起来活动一下了。","clip":"超大伸懒腰","keep_orb":true,"source":"backend"}'
```

常用字段：`text` / `audio_url` / `clip` / `expression` / `state` / `keep_orb` / `goto` / `source`。

- 仅 `clip` 或 `expression`：宿主保持 `idle`、清空字幕，不进 thinking /「准备播报…」。
- `text` 或 `audio_url`：走音箱 `:8876 /v1/speak`。

### 任务汇报

```bash
curl -s -X POST http://127.0.0.1:8875/api/proactive/report \
  -H 'Content-Type: application/json' \
  -d '{"text":"任务做完了：报告已生成。","source":"task_done"}'
```

宿主**不会**自动挂接 OneBot/工具完成点；后端在任务结束时主动调用。

### CLI（调试用）

```bash
python scripts/proactive_announce.py capabilities --host http://127.0.0.1:8875
python scripts/proactive_announce.py announce --host http://127.0.0.1:8875 \
  --text "你好" --clip 超大伸懒腰 --source backend
python scripts/proactive_announce.py report --host http://127.0.0.1:8875 \
  --text "任务做完了"
```

## OneBot 契约

在已连接的 Reverse/Forward WebSocket 上发送 API 帧：

```json
{
  "action": "lx04_proactive_announce",
  "params": {
    "text": "该站起来活动一下了。",
    "clip": "超大伸懒腰",
    "keep_orb": true,
    "source": "backend"
  },
  "echo": "proactive-1"
}
```

汇报：

```json
{
  "action": "lx04_proactive_report",
  "params": { "text": "任务做完了：报告已生成。", "source": "task_done" },
  "echo": "report-1"
}
```

别名：`lx04_announce` / `proactive_announce`，`lx04_report` / `proactive_report`。

若后端在没有等待中的 `ask()` 时发出 `send_private_msg`（未请求回复），宿主会把纯文本走主动播报（与 HTTP announce 相同路径）。  
**优先推荐 HTTP**：cron/HTTP 插件无需依赖长连接。

## DeepSeek Harness + `@goodandready/dsh-cron`（调用方示例）

当前家里台式后端是官方 DSH；**不要**在本仓库写 DSH 主动插件。使用现成 [GooDAnDReaDY/dsh-cron](https://github.com/GooDAnDReaDY/dsh-cron)：

1. 在 DSH 安装/启用 `@goodandready/dsh-cron`。
2. 新建 **HTTP** 类型任务（runtime `http`），例如每 2 小时提醒：
   - `httpUrl`: `http://127.0.0.1:8875/api/proactive/announce`（若 DSH 与宿主不在同机，换成宿主机局域网 IP）
   - `httpMethod`: `POST`
   - `httpHeaders`: `{ "Content-Type": "application/json" }`
   - `httpBody`:
     ```json
     {
       "text": "该站起来活动一下了。",
       "clip": "超大伸懒腰",
       "keep_orb": true,
       "source": "dsh-cron"
     }
     ```
   - `schedule`: 如 `0 */2 * * *` 或插件支持的 `2h` 别名
3. 长任务结束后由 agent/工具再发一次 HTTP `POST /api/proactive/report`（或 OneBot `lx04_proactive_report`），而不是指望宿主自动发现完成。

宿主侧只负责收到请求后播报；**触发节奏与文案由 dsh-cron / 后端配置**。

## 安装新桌宠页（音箱）

主动通道改的是宿主 API；桌宠待机轮播/单击双击改的是页面。更新后需重新写入音箱桌面：

1. 拉起本分支的 `lx04-onebot`（设置页）。
2. 打开设置 → 音箱桌面配置 → 选择 **dsh-pet**。
3. 点「安装/写入桌宠页」（或「安装全部页面」），确保写入 `laoai-dsh-pet`。
4. 音箱切到桌宠页验证：待机会轮播空闲池；单击/双击分别走 click / 玩耍池。
