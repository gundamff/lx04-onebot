# 主动通道使用说明

对外入口在宿主 `:8875`，语音最终仍走音箱 APK `:8876`（需配置 `[proactive] speak_base_url_hint`）。

## 能力探测

```bash
curl -s http://127.0.0.1:8875/api/proactive/capabilities | python -m json.tool
# 或
python scripts/proactive_announce.py capabilities --host http://127.0.0.1:8875
```

## 场景 1：每两小时站起来活动

可安装调用（**不会**自动写入你电脑的计划任务）：

```bash
python scripts/proactive_announce.py reminder --host http://127.0.0.1:8875
# 等价 HTTP：
curl -s -X POST http://127.0.0.1:8875/api/proactive/announce \
  -H 'Content-Type: application/json' \
  -d '{"text":"该站起来活动一下了。","clip":"超大伸懒腰","keep_orb":true,"source":"reminder"}'
```

定时示例：`scripts/standup_reminder.example.sh`（cron）或 `scripts/standup_reminder.example.ps1`（任务计划程序）。

## 场景 2：长任务完成后语音汇报

**未自动挂接。** 仓库里没有统一的「音箱下达长任务完成」总线；普通对话回合走原有 TTS，不会走 announce。

异步 agent / AstrBot / 插件在任务结束时请主动调用：

```bash
python scripts/proactive_announce.py report --host http://127.0.0.1:8875 \
  --text "任务做完了：报告已生成。"
# 或
curl -s -X POST http://127.0.0.1:8875/api/proactive/report \
  -H 'Content-Type: application/json' \
  -d '{"text":"任务做完了：报告已生成。","source":"task_done"}'
```

## 场景 3：活跃气氛（话 / 表情 / 一起）

```bash
# 只说话
python scripts/proactive_announce.py atmosphere --host http://127.0.0.1:8875 --text "来玩一会儿！"
# 只播玩耍片段（不会进入「准备播报…」）
python scripts/proactive_announce.py atmosphere --host http://127.0.0.1:8875 --clip 玩水枪
# 两者一起
python scripts/proactive_announce.py atmosphere --host http://127.0.0.1:8875 \
  --text "来玩水枪！" --clip 玩水枪
```

## 视觉-only 约定

仅 `clip` / `expression`、无 `text`/`audio_url` 时：宿主保持 `idle`、清空字幕，可选 `show_orb(idle)` 唤醒；**不会**进入 `thinking`，也不会留下「准备播报…」或 `source` 标签当字幕。`/api/orb/stop` 会清空残留字幕。
