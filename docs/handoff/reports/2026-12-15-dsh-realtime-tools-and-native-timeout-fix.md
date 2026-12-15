# 实时工具回调与唤醒原生“网络超时”提示修复（DSH 接手）

日期：2026-12-15（香港时间）

## 问题

1. 唤醒后原厂小爱会播报「连接网络超时，稍后重试」。根因是 `persist.mi.aivs.ip=127.0.0.1`
   让原厂云端不可达，而实时模式走本地唤醒，不再由唤醒桥做原生压制；原厂
   `PromptSoundPlayer` 走非通话音频流（通常是 `STREAM_MUSIC`），不会被
   `STREAM_VOICE_CALL` 的实时通话音频替换掉。
2. 豆包实时工具调用后卡住不回复。实际抓到 `response.function_call_arguments.done`
   事件时，旧 APK 只从事件顶层读 `name`/`call_id`/`arguments`，结果全部为空，
   设备记 `tool_call name=- callId=-`；主机侧又因为 `realtime_local_agent.enabled=false`
   且没有可用的持久 OneBot 网关而未处理/回灌；同时 `/sync` 在禁用时省略
   `local_tools`，导致设备一直保留旧的工具声明。

## 改动

### APK（需要 X1 重编安装）

- 新增纯 Java `RealtimeToolCallParser`：递归解析顶层/嵌套（`item`、`function_call`、
  `data`、`payload`、`response` 等）和 camelCase 字段，并从事件增量缓存参数，
  名称缺失时回退到当前声明的第一个工具名。
- `DoubaoSeeduplexNativeSession`：
  - 使用新解析器处理 `function_call_arguments.done`，记录不包含值的键名用于排查；
  - 维护 `toolCallPending`，工具调用响应期间的 `response.done` 不再误发
    `turn_complete`，等待工具结果期间不触发空闲超时；
  - 回灌工具结果后刷新活动时间并保持等待状态，直到模型的新文本/音频到达。
- `LocalAudioGate`：实时会话期间把 `STREAM_MUSIC`/`STREAM_SYSTEM`/`STREAM_RING`/
  `STREAM_NOTIFICATION` 临时置 0 并保存原值；绝不改 `STREAM_VOICE_CALL` 和
  `STREAM_ALARM`，会话结束/失败/官方闹钟恢复时还原。
- `WakeSpeechHelper` 在 arm 实时会话时开启上述抑制，启动失败或会话结束时恢复；
  `KioskKeepAliveService` 与 `MainActivity` 初始化 `LocalAudioGate` 上下文。

### 主机（台式已生效，需重启主机服务）

- `local_agent.py`：修正 `AsrTranscript` 构造参数（旧代码传了不存在的
  `confidence`/`source`，且缺少 `device_id`，即使网关正常也会抛 `TypeError`）。
- `web/runtime.py`：
  - `realtime_local_agent.mode="onebot"` 且 OneBot 为 `reverse_ws` 时，改用运行时
    已有的持久反向 WS 连接（DSH 桥），不再创建未启动的客户端；
  - 始终安装工具调用处理回调；即使本地 agent 被禁用，只要工具调用带 `call_id`
    也会回灌一条失败结果，避免设备无限等待；
  - 设备配置同步始终下发 `local_tools`（禁用时为空数组），清除设备上残留的旧工具声明。
- 台式 `config/config.local.toml`（未入库）：`[realtime_local_agent]` 改为
  `enabled=true`、`mode="onebot"`，系统提示词补充：电脑类任务直接调用
  `run_local_agent_task` 工具。

## 验证

- 相关单测：`tests/test_realtime_tool_chain_native_mute.py`、
  `tests/test_realtime_unified_telemetry_and_agent.py`、
  `tests/test_realtime_t72_local_tools.py`、`test_realtime_host_event_loop.py`、
  `test_realtime_nabu_alignment.py`、`test_local_wake_and_parallel_start.py` 等
  共 83 项全部通过。
- 主机端模拟设备遥测 `tool_call`（任务：检测 D 盘剩余空间）真实经过
  `D:\gits\lx04-dsh-plugin\python\onebot_dsh_bridge.py` → DSH headless，约 5 秒
  返回「D 盘目前剩余空间大约是 2.65 TB，空间很充足。」并通过遥测响应
  `commands: submit_tool_result` 排队回灌。
- 主机服务已用新代码重启，`/api/orb`、`/api/realtime/session/status` 正常；
  新配置已同步到音箱（`config_version=5`，`has_system_prompt=true`，`prompt_len=218`）。

## 待部署

- 台式没有 X1 的 debug keystore，APK 需在 X1 的 Path B 用原 debug 签名重编并
  `adb install -r`。涉及文件：
  `RealtimeToolCallParser.java`（新增）、`DoubaoSeeduplexNativeSession.java`、
  `LocalAudioGate.java`、`WakeSpeechHelper.java`、`KioskKeepAliveService.java`、
  `MainActivity.java`。
- 安装前真机端到端（原生提示消失、D 盘工具调用返回并朗读）尚未验证。
