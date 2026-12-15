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
  - 实机日志确认 Seeduplex v3 不支持 OpenAI 的 `response.create`（会返回
    `unknown event name:response.create` 并关闭 WS）；工具结果改为官方协议的
    `conversation.item.create` + `event_id` + `items: [{call_id, role:"tool",
    content:[{type:"input_text", text}]}]`，不再发送 `response.create`。
- `LocalAudioGate`：实时会话期间只把 `STREAM_MUSIC` 的扬声器音量索引临时置 0
  （原厂 `PromptSoundPlayer`/MediaPlayer 走该流），通过反射读取
  `AudioSystem.getStreamVolumeIndex(stream, DEVICE_OUT_SPEAKER)` 保存精确的扬声器索引，
  会话结束/失败/官方闹钟时还原；不改 `STREAM_VOICE_CALL`、`STREAM_ALARM` 或其他流。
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
  新配置已同步到音箱（`has_system_prompt=true`，`prompt_len=218`）。
- 已用 X1 的 debug keystore（用户放到 `C:\Users\zhang\.android\debug.keystore`）
  在本机下载 Android SDK/build-tools 构建 `app-debug.apk`，并用本机 adb 执行
  `adb install -r` 成功；音箱端 `base.apk` 的 SHA256 与本地构建一致，证书指纹与
  原安装包一致，权限/HOME/aivs/PhoneBox 页面保持。
- 顺带修复了音箱上 `/data/user/0/io.github.gundamff.lx04onebot/shared_prefs`
  SELinux 类别缺失导致配置从未真正落盘的问题（`chcon` 补上 `s0:c512,c768`），
  重装后配置版本成功保留，并已重新同步。
- 通过注入 VpmService 日志模拟本地唤醒做了设备侧验证：会话启动后
  `STREAM_MUSIC` 被静音（speaker 索引置 0）且 `STREAM_VOICE_CALL`/`STREAM_ALARM`
  不变；停止会话后扬声器音量索引精确还原为 15。
- 18:47 真人实测日志确认：工具调用已正确解析出 `run_local_agent_task` 与
  `callId`，主机 8 秒内经 DSH 返回结果；失败点只是设备回灌发送了不被支持的
  `response.create`，导致豆包返回 Bad_Request 并断开 WS 回到 PhoneBox 首页。
  已按上述协议修正并重新安装 APK，等待复测。
- 18:53 真人复测确认工具调用 + DSH 回灌 + 豆包播报成功（`tool_result_submitted
  sent=true`，随后正常播报 D 盘结果），但暴露三个后续问题并已修复：
  - **不能自动停止**：上行原始音量峰值每 20ms 刷新 `lastActivityElapsedMs`，
    环境噪声导致 45s 空闲超时永不触发；已移除上行峰值计时刷新，仅保留语音/模型/
    播放等活动事件。模拟唤醒空跑 47s 后按 `reason=idle_timeout` 自动结束并回待机。
  - **首轮播报无声/卡顿**：`computeSafeDownlinkGain` 读取 `STREAM_MUSIC` 音量，
    而我们为压原厂提示音把该音量临时置 0，导致首轮下行增益为 0.00；现通过
    `LocalAudioGate.getSavedMusicSpeakerVolume()` 读取抑制前的真实扬声器音量，
    首轮增益恢复为 0.24。
  - **首次唤醒建连慢**：配置同步/服务启动时增加豆包 WSS 端点预热（共享 OkHttp
    连接池）；模拟冷启动后首次唤醒 `connectMs` 从 2470ms 降至约 1027ms。
- 新增实时终止语检测：`RealtimeTerminationPhraseDetector` 识别「没事了 / 结束吧 /
  停止吧 / 不用了 / 再见 / 拜拜 / 先这样吧 / 停止对话」等短句（支持组合与
  「小爱同学」前缀），ASR 终稿命中后设备立即以 `user_termination_phrase` 结束会话
  并回 PhoneBox 待机；长句里偶然包含这些词不会误触发。

## 待真机确认

- 需要一次真人唤醒+说话验证：原厂「连接网络超时」提示消失，以及
  「查一下 D 盘剩余空间」触发工具调用、经 DSH 回灌并语音播报。
