# T-72 修复：本地唤醒启动的豆包会话必须真正带上 run_local_agent_task

## 背景
当前 HEAD 是 9cbabdd（feat(realtime): unify device telemetry events and host local agent tools）。
审查后发现：实时本地工具很可能到不了「音箱本地启动」的豆包会话。

## 已确认方向（必须遵守）
在实时会话里声明本地工具 run_local_agent_task；模型发出工具调用后由电脑 agent 执行，结果交回会话朗读。
**不要**改成把识别文字旁路给 agent 再打断云端。

## 假设（请自行核实后再改，可推翻）
1. 唤醒后实时会话由音箱本地启动：KioskKeepAliveService 用 cfg.toDuplexStartBody(...) 组启动体。SpeakerApiContract.toDuplexStartBody 目前**没有**放入 local_tools。
2. 主机同步配置 runtime.py 把 local_tools 写进同步 payload（约 3521），但 SpeakerApiContract 解析同步配置时**没有字段/没有保存** local_tools（搜 local_tools 在 SpeakerApiContract.java 为零命中）；toStorageJson 的 realtime 段也没有。
3. 主机 bootstrap payload（约 3380）也带 local_tools。DoubaoSeeduplexNativeSession.Config.fromJson 约 234 行用 String.valueOf(toolsRaw) 转 JSON。MiniJson 把数组解析成 List，List.toString 不是合法 JSON，后面 JSONArray 解析失败会被吞掉。因此即使 PC 下发 bootstrap，工具也可能没写进 session.create。
4. 回传链路看起来已有：设备遥测 tool_call → 主机执行 → submit_tool_result 放进遥测响应 commands → 设备发 function_call_output。请确认**本地启动的会话**也会轮询并应用这些 commands。

## 要达到的结果
- 音箱本地唤醒启动的豆包会话，在 session.create 里真正带上 run_local_agent_task。
- 若 bootstrap 启动仍会用到，同样要带上。
- 工具调用能到主机本地 agent，结果能回到该会话。
- 加测试覆盖：
  - 同步配置保存工具声明
  - 本地启动体带上工具
  - 解析后的 List 能变成合法 JSON 数组（不要靠 List.toString）
- 相关测试通过。**不要提交、不要 push**（由监督者审查后再提交）。
- 不要改 HOME、不要改 aivs 回环、不要卸载 Nabu、不要打印 API key 或 sync-config 原文。
- 不要做完整 Gemini Live 官方支持，不要改回声，不要做提前开麦或自动挂断。
- 不要扩大范围。

## 工作区
D:\gits\lx04-onebot-src
只改本仓库。完成后用简洁中文写一份变更说明到仓库根目录 _cursor-t72-local-tools-report.md（改了哪些文件、关键修复点、跑了哪些测试及结果、仍未验证的部分）。
