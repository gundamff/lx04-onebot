# T-72 本地工具链修复说明

## 问题根因（已核实）

1. **音箱本地唤醒**走 `SyncedDeviceConfig.toDuplexStartBody()` → `WakeSpeechHelper` → `DoubaoSeeduplexNativeSession`，但同步配置未持久化 `local_tools`，启动体也未带上工具声明。
2. **PC bootstrap / sync** 虽在 `runtime.py` 下发 `local_tools`，`Config.fromJson` 用 `String.valueOf(List)` 生成非法 JSON，`session.create` 里 `JSONArray` 解析失败被静默吞掉。
3. **遥测回灌**：`postTelemetry` 成功后统一调用 `applyHostTelemetryCommands(commands)`，与 `local_initiated` 无关，本地启动会话同样会应用 `submit_tool_result` 指令。

## 修改文件

| 文件 | 改动 |
|------|------|
| `device/.../MiniJson.java` | 新增 `parseValue`、`encodeLocalToolsField`（List/Map → 合法 JSON，禁止 `List.toString`） |
| `device/.../SpeakerApiContract.java` | `SyncedDeviceConfig` 增加 `realtimeLocalToolsJson`；`fromSyncJson` / `toStorageJson` / `toDuplexStartBody` 贯通 `local_tools` |
| `device/.../DoubaoSeeduplexNativeSession.java` | `Config.fromJson` 使用 `MiniJson.encodeLocalToolsField` |
| `tests/test_realtime_t72_local_tools.py` | 新增 JVM 与源码不变量测试 |

## 关键修复点

- 主机 sync 的 `realtime.local_tools` 写入设备私有存储，`本地唤醒` 启动 duplex 时原样放入 `duplexBody.local_tools`。
- Bootstrap / HTTP `/v1/realtime-duplex/start` 传入的 `local_tools` 数组经 MiniJson 解析后，能正确进入 `session.create.session.tools`（含 `run_local_agent_task`）。

## 已跑测试

```text
uv run pytest \
  tests/test_realtime_t72_local_tools.py \
  tests/test_realtime_system_prompt.py \
  tests/test_realtime_unified_telemetry_and_agent.py \
  tests/test_local_wake_and_parallel_start.py::test_java_speaker_config_sync_http_and_secret_safety \
  -q
```

结果：
- `tests/test_realtime_t72_local_tools.py`：**5 passed**
- 联跑 `test_realtime_system_prompt` + `test_local_wake...config_sync` + `test_realtime_unified_telemetry_and_agent`：**19 passed**（其中 `test_phonebox_goto_proxy_route` 在本机偶发 `WinError 10053` 连接中断，与本次改动无关；单独重跑 telemetry 文件可通过）

## 仍未在真机验证

- 音箱本地 VPM 唤醒 → 豆包 WS 实际上报 `session.create` 含 `tools`（需抓 DUPLEX_TL / 厂商侧日志）。
- 端到端：模型触发 `run_local_agent_task` → 主机 agent 执行 → TTS 回会话朗读。
- `realtime_local_agent.enabled=false` 时 sync 不带工具、会话无 tools 的行为（逻辑上应与现网一致，未跑设备）。

## 刻意未改

- HOME / aivs 回环 / Nabu / 回声 / 提前开麦 / 自动挂断 / Gemini Live 完整支持。
- 未提交、未 push。