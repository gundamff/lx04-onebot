# 实时通话音频路由（call-route 闸门）交付说明

**日期：** 2026-12-10  
**范围：** `device_wake_bridge.py`、`WakeSpeechHelper.java`、`playback.py` 与对应单测

## 问题与目标

设备侧实时 handoff 需对齐 Nabu：上行在 host `session/start` 完成前就应拉起麦克风；`MODE_IN_COMMUNICATION` 须经 bridge 闸门，避免 native「我在」或 session 未就绪时抢 HAL。

## 改动摘要

| 模块 | 行为 |
|------|------|
| Bridge handoff | `session/start` 改异步线程；mic arm + `call_route allowed=false` + 定时放行与 WS 握手并行 |
| Wake ack suppress | `LX04_REALTIME_CALL_ROUTE_FAST_SEC`（默认 0.35s）代替 1.6s 等待 native TTS |
| **闸门修补** | `session/start` 失败时取消定时器并向设备 POST `allowed=false`（`handoff_session_failed`），防止已失败的 handoff 仍进入通话模式 |
| 设备 mic | 20ms（320 sample）帧、更大 not-ready 缓冲、闸门轮询 50ms |
| Host 下行 | `iter_stream_chunks` read_timeout 0.08s，降低 speaker pull 延迟 |

## 验证

```text
uv run pytest tests/test_realtime_native_call_route_gate.py tests/test_realtime_call_audio_route.py -q
# 13 passed
```

单测覆盖：arm 后调度放行、suppress 快路径、session 与 mic 并行、session 失败撤销闸门、native Speak 停车、TTS wakeup 调度。

## 设备侧建议复测

1. `wake_ack=suppress` 唤醒 → 约 0.35s 内应听到下行，logcat 出现 `call_route allowed=true`。
2. 故意让 `session/start` 失败（断网/停服务）→ 不应在失败后仍出现 `MODE_IN_COMMUNICATION` / `call route MODE_IN_COMMUNICATION`。
3. 允许短「我在」模式 → 仍应等待 ~1.6s 再放行通话路由。

## 环境变量（可选）

- `LX04_REALTIME_CALL_ROUTE_MIN_DELAY_SEC`（默认 1.6）
- `LX04_REALTIME_CALL_ROUTE_FAST_SEC`（默认 0.35）