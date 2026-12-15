# 实时回调 + 本地 Agent + 三处收口 — Cursor 回报

## 改动模块（主要文件）

| 区域 | 文件 |
|------|------|
| 共用遥测事件 | `src/lx04_onebot/realtime/telemetry_events.py`、`device_native.py`、`host_session.py`、`web/runtime.py` |
| 本地 Agent | `src/lx04_onebot/realtime/local_agent.py`、`config.py`、`config/config.example.toml` |
| 豆包回灌 | `doubao_seeduplex.py`（`submit_tool_result`）、APK `DoubaoSeeduplexNativeSession.java`（telemetry `events` + `commands`） |
| 单台快唤醒 | `config.py` `pipeline.single_device_fast_wake`、`build_device_sync_config` 下发 `local_vpm_single_device` |
| PhoneBox 直连 | `web/server.py` `/api/goto/*`、`/api/push/*` 代理；sync 将 `phonebox_agent_url` 指到主机 `:8875` |
| 结束重复切页 | `scripts/device_wake_bridge.py` `hangup_to_standby` 在 `was_native_duplex` 时跳过 `phonebox_goto home` |
| 测试 | `tests/test_realtime_unified_telemetry_and_agent.py` 等 |

## 工具调用 → 电脑 Agent

- 配置节 `[realtime_local_agent]`（默认 **关闭**）：
  - `enabled` / `mode`（`stub` | `onebot` | `subprocess`）/ `timeout_seconds` / `subprocess_argv` / `declare_tools`
- 实时会话在 `declare_tools=true` 且 enabled 时，向音箱 bootstrap/sync 附带 `local_tools`（默认工具 `run_local_agent_task`）。
- APK 将 `response.function_call_arguments.done` 写入 telemetry `events` → 主机 `RealtimeHostSession` 统一 `tool_call` 处理 → `RealtimeLocalAgentExecutor` 执行。
- **device_native**：结果经 telemetry 响应 `commands: [{type: submit_tool_result, ...}]` 回音箱 WS 回灌。
- **主机豆包**：`DoubaoSeeduplexRealtimeBackend.submit_tool_result` 直接写 WS。
- 诊断：`host_realtime_tl` 事件 `tool_call_start` / `tool_result_queued_for_device` / `tool_result_submitted`（不含密钥与完整 prompt）。

## 三处收口

1. **单台快路径**：`pipeline.single_device_fast_wake = true` 且实时豆包就绪时，同步到音箱的 `wake_trigger_policy` 提升为 `local_vpm_single_device`（配置文件仍可保持 `arbitration_won`）；`WAKEUP_CANCEL` 中止逻辑仍在 APK `LocalWakeStateMachine`。
2. **切页**：音箱 `phonebox_agent_url` 改为 LAN 上主机 `http://<pc>:8875`，由主机转发至本机 PhoneBox `:8765`（`/api/goto` 兼容路由）。
3. **结束不重复 home**：桥 `hangup_to_standby` 在原生双工已本地回待机时不再 `phonebox_goto home`。

## 测试

```text
uv run pytest tests/test_realtime_unified_telemetry_and_agent.py tests/test_realtime_nabu_alignment.py tests/test_local_wake_and_parallel_start.py tests/test_realtime_host_event_loop.py -q
```

结果：**通过**（本会话 24+ 项相关用例）。

## Git

- Commit：`9cbabdd` — `feat(realtime): unify device telemetry events and host local agent tools`
- 已 push：`origin/main`

## APK

- **有改动**：`DoubaoSeeduplexNativeSession.java`（tools、telemetry events、tool result 回灌）。
- **本机未安装**到音箱（单位机与 X1 签名不同）。
- 家里 X1 重装步骤（Path B）：
  1. `cd D:\gits\lx04-onebot-path-b` → `git pull`
  2. 按 Path B 文档 Gradle 编 debug APK
  3. `C:\Users\zhang\AppData\Local\Android\Sdk\platform-tools\adb.exe -s 21065/A9NJ92919 install -r <apk>`
  4. 核对安装包 SHA256 与编出包一致

## 未实机验证 / 风险

- 豆包 `session.create` 带 `tools` 与 `conversation.item.create` function output 在真实 Seeduplex 账号上的兼容性需联调。
- `single_device_fast_wake` 误开会导致多小爱环境抢跑；默认 false。
- `onebot` 模式依赖本机 OneBot 网关已连通。
- PhoneBox 代理增加一跳延迟，但应优于原先 directPb 失败后的 1.6s 代切。