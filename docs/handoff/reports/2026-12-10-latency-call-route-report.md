# 实时延时优化报告（2026-12-10）

## 对照 Nabu 的延时差异

Nabu 豆包档（反编译 `_runtime-logs/nabu-apk/nabu-audio-chain.md`）：
- 唤醒后立刻 `MODE_IN_COMMUNICATION` + `AudioRecord(VOICE_COMMUNICATION)`，20 ms（640 B）上行。
- 不傻等 HTTP session；下行进程内 `AudioTrack` 边收边播。
- 演示观感：几乎无等待。

本仓库 757e499 实测（桥日志 epoch 32–34）：
- 桥约 +1.6 s 已放行 call_route，主机约 +5 s 已有上行 PCM。
- 设备却到 +16～19 s 才进通话模式 / 开通话录音，中间 `parked pending call_route`，并出现 keepalive `ACTION_START_REALTIME_MIC` 先 `allowed=false` 再 `true`。
- 下行 speaker pull 约 15 s 超时，几乎听不到回复。

根因（代码核实）：
1. **主因**：`armRealtimeMicUplink` 每次 arm 都把 `realtimeCallRouteAllowed=false`。晚到的同 epoch `startForegroundService`/keepalive 再次 arm，清掉桥已放行的闸门，设备一直 parked，直到再次放行 → 十几秒空洞。
2. **加重**：handoff 曾同步等 `session/start`；上行帧偏长；call route 固定 1.6 s；下行 `read_timeout` 0.25 s。

## 改了什么

### 提交 `2ad273a`（Cursor 第一轮）
- 桥：`session/start` 异步，与 arm mic / 调度 call route 并行；`suppress` 唤醒用 `LX04_REALTIME_CALL_ROUTE_FAST_SEC`（默认 0.35 s）。
- 设备：20 ms 帧、闸门轮询 50 ms、未就绪缓冲约 3 s。
- 主机下行：`iter_stream_chunks` `read_timeout` 0.25→0.08 s。
- session/start 失败时取消定时器并撤回 call_route 放行。

### 本提交（补关键闸门）
- `WakeSpeechHelper.armRealtimeMicUplink`：**同 epoch 且已 active 的再 arm 不再清 `realtimeCallRouteAllowed`**；新 epoch 首次 arm 仍清 false（保留 757e499 防重启闸门）。
- 测试：`test_same_epoch_rearm_keeps_call_route_allow_gate`。

## 测试结果

```
uv run pytest tests/test_realtime_call_audio_route.py \
  tests/test_realtime_native_call_route_gate.py \
  tests/test_realtime_speaker_stream_sink.py -q
16 passed
```

未装音箱、未注入假唤醒。装机验证等回报后再做。

## 会不会重新引入整机重启

- **新 epoch 首次 arm 仍 `allowed=false`**，须等桥按 native 落稳 / suppress 快路径放行后才 `MODE_IN_COMMUNICATION`。
- 只放宽「同 epoch 重复 arm」：不再误清已放行状态。
- session 失败仍撤回放行（`2ad273a`）。
- 风险：若同 epoch 重复 arm 发生在「不该通话」窗口且桥已放行，仍会保持通话模式；这与桥放行语义一致，不是撤掉闸门。

## 是否已推送

已推送：`30c7f47` 到 `origin/main`（普通 push，无 force-push）。上一笔相关提交 `2ad273a`。

