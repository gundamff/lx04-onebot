# 当前状态与结论（2026-12-15）

配合 [README.md](README.md) 阅读。时间均为香港时间。

## 1. 运行状态（整理时实测）

- 台式监听：`192.168.31.232:8875` 主机服务在跑（17:10:43 启动）；DSH 网页 `127.0.0.1:3080` 在跑；OneBot-DSH 桥 `127.0.0.1:6203` 在跑；PhoneBox Agent `127.0.0.1:8765` 在跑。唤醒桥 `device_wake_bridge.py` 没在跑。
- adb：音箱 `21065/A9NJ92919` 为 `device`；`adb forward tcp:18876 tcp:8876`；`adb reverse tcp:8765 tcp:41408`。
- HOME：`com.xiaomi.micolauncher/.Launcher`。`persist.mi.aivs.ip = 127.0.0.1`。
- 路由检查：`/` 与 `/settings` 返回 302 到 `/phonebox/settings`；`/phonebox/settings`、`/orb`、`/status` 返回 200。
- 音箱 `/v1/config`：`conversation_mode=realtime_voice`，`provider=doubao_seeduplex`，`local_wake_enabled=true`，`local_wake_active=true`，`read_logs_granted=true`，`wake_trigger_policy=local_vpm_single_device`，`phonebox_orb_page=laoai-dsh-pet`，`idle_timeout_ms=45000`，`max_duration_ms=900000`，`has_api_key=true`。

### 配置要点（台式 `config/config.local.toml`，只列非敏感项）

- `[conversation] mode = "realtime_voice"`
- `[realtime] provider = "doubao_seeduplex"`，`handoff_after_xiaoai_wake = true`，已配置 `system_prompt`（对话前注入的中立提示词，`43cd33a`）
- `[realtime_local_agent] enabled = false`，`mode = "stub"`，`declare_tools = true`
- `[pipeline] wake_trigger_policy = "arbitration_won"`，`single_device_fast_wake = true`。因为 `single_device_fast_wake=true` 且实时豆包就绪，同步给音箱的策略被提升为 `local_vpm_single_device`（见 `9cbabdd` 报告）。
- `[onebot] mode = "reverse_ws"`，`backend_type = "dsh"`，`reverse_ws_url = "ws://127.0.0.1:6203/ws"`
- `[phonebox] orb_page_id = "laoai-dsh-pet"`，`public_base_url = "http://192.168.31.232:8875"`，`agent_url = "http://127.0.0.1:8765"`
- `[reply_router] enabled = false`（Jev 可选路由，未启用）

密钥只在 `config/secrets.local.json` 或环境变量里（如 `LX04_REALTIME_API_KEY`），不要打印或提交。

### 整理期间观察到的实时会话

- 17:19:43 epoch 12：音箱本地 VPM 唤醒（`local_vpm_single_device`）→ 本地启动豆包（`localInitiated=true`）→ 并行切到 `laoai-dsh-pet`。三轮问答正常，期间有 `barge_in` 记录。17:20:20 以 `external_stop` 结束。
- 17:20:26 epoch 13：再次本地唤醒。17:20:41 用户一句话识别完成后，豆包返回 `response.function_call_arguments.done`，设备记 `tool_call name=- callId=-`，主机记 `telemetry_events_fed kinds=tool_call`。之后到 17:26 仍在 `listening`，麦克风持续上行，没有回复音频，也没有自动结束。上行统计里大量窗口 `speechFrames>0`、峰值上万。
- 这与「一直收音、不会自己结束」的未完成问题一致。本次没有停止它，也没有改动。

## 2. 近期提交（新到旧）

| 提交 | 时间 | 内容 |
|---|---|---|
| `b242246` | 12-15 17:08 | docs: report commit hash（修正向导清理报告里的提交号） |
| `0d1f831` | 12-15 17:08 | 配置入口改向导，删除废弃旧页与额度看板入口 |
| `ae1f98d` | 12-14 20:24 | fix(realtime): persist local_tools into local duplex session.create（T-72） |
| `9cbabdd` | 12-14 20:06 | feat(realtime): unify device telemetry events and host local agent tools |
| `ee7fed6` | 12-14 18:49 | feat(wake): localize turn/realtime wake startup on speaker with parallel UI and Doubao launch |
| `4ee952d` | 12-14 17:04 | diag(realtime): add persistent millisecond timeline logs across device, bridge and host |
| `43cd33a` | 12-14 11:54 | feat(realtime): inject provider-agnostic session prompt before dialogue |
| `9e87baf` | 12-13 20:20 | fix(realtime): suppress competing playback early and detect PromptSoundPlayer in realtime |
| `079e992` | 12-13 18:20 | Fix realtime duplex stop and visible listening phases |
| `b064fc8` | 12-13 16:56 | align on-device duplex lifecycle with Nabu takeover flow; add optional Jev reply router |
| `f8bdc39` | 12-12 09:53 | post_wake_ack must not race realtime handoff master_mute |
| `e4a5db9` | 12-11 20:46 | show PhoneBox orb/pet during call, not opaque shield |
| `96c3e22` | 12-10 15:56 | on-device Doubao duplex and ScrollText shield |

## 3. 已落地结论

### 实时对话（豆包 Seeduplex，音箱本机双工）

- 豆包实时会话在**音箱本机**完成：音箱 `DoubaoSeeduplexNativeSession` 直连豆包 WS，上行用新开的通话源 `AudioRecord(VOICE_COMMUNICATION)`，下行在音箱本地用通话音轨连续播放。电脑只收遥测、同步状态、提供停止入口。
- 对照 Nabu 的结论：先 `setMode(MODE_IN_COMMUNICATION)`、无耳机时开外放、通话源录音挂回声消除，再开录；下行音轨要在进入通话模式后创建并确认初始化成功再 `play()`。Nabu 并没有读取小米 MiVpm 那一路录音（见 `analysis/2026-12-09-nabu-audio-chain.md`）。
- 实时通话画面保持 PhoneBox 表情球/桌宠，不恢复不透明蓝色遮罩。
- 实时模式不用 master_mute（会把我们自己的通话/闹钟音轨一起静掉）。

### 唤醒本地化与并行启动（`ee7fed6`）

- 音箱本机 `LocalWakeWatcher` 读本机 logcat 识别官方唤醒；配置由电脑同步到音箱并持久化（`/v1/config/sync`）。
- 唤醒后音箱本地并行做两件事：启动豆包实时会话、切 PhoneBox 页面，互不等待。
- 默认策略 `arbitration_won` 等官方多设备仲裁；`single_device_fast_wake=true` 时实时豆包就绪会提升为 `local_vpm_single_device`，从本地 VPM 唤醒就开始，若随后 `WAKEUP_CANCEL` / `msg=5009` 则中止。
- 环境变量 `LX04_DEVICE_LOCAL_WAKE=0` 可回退到桥驱动。
- 仍必须经过电脑的部分：配置同步；PhoneBox Agent 在电脑上；跨包 `appops PLAY_AUDIO` 由电脑侧 adb 维护；轮次对话的问答与 TTS 在电脑。

### 提示词注入（`43cd33a`）

- 对话前注入与厂商无关的会话提示词，让豆包知道自己是连接 agent 的小爱语音助手；为后续 Gemini Live 等留了中立提示词结构，但没有做完整官方支持。

### 实时回调与本地工具（`9cbabdd`、`ae1f98d`）

- 统一了设备遥测事件（转写、模型文字、下行音频、打断、一轮结束、工具调用），用于驱动桌宠/表情球状态。
- `[realtime_local_agent]` 默认关闭。开启且 `declare_tools=true` 时，向会话声明本地工具 `run_local_agent_task`；模型工具调用经遥测到主机，由电脑侧执行器执行，结果通过遥测响应 `commands: submit_tool_result` 回灌音箱，再回到当前会话。
- `ae1f98d` 修复了音箱本地唤醒启动的会话拿不到 `local_tools` 的问题（同步配置未持久化 `local_tools`，以及 `List.toString` 生成非法 JSON）。
- 当前台式配置 `realtime_local_agent.enabled=false`，所以本地工具链**没有在当前运行配置下启用**。真机端到端（模型触发工具 → 电脑 agent 执行 → 回到会话朗读）此前就标记为未验证。17:20 epoch 13 出现的 `tool_call name=- callId=-` 之后没有回复音频，原因未查。
- `9cbabdd` 同时收口：音箱切页改为经主机 `:8875` 代理 PhoneBox；原生双工本地回待机后桥不再重复 `phonebox_goto home`。

### 配置入口（`0d1f831`）

- 见 README 第 4 节。

## 4. 未完成问题（只记录现状，不要开始修）

1. **一直收音 / 不会自动停止**：12-13 张鹏反馈音箱一直在收音、不知道何时停止；12-14 长对话后他说「除了得手动停止 没有别的毛病了」。设备有 `idle_timeout_ms=45000` 的空闲结束逻辑，但空闲计时会被上行语音峰值、下行播放、转写等活动刷新。整理时 epoch 13 持续收音超过 6 分钟未自动结束。原因未定论。
2. **停止入口**：12-13 曾反馈屏幕上的停止不生效；`079e992` 修过实时双工停止与可见的聆听阶段。之后的实测中手动停止可以结束（epoch 12 在 17:20:20 `external_stop`）。
3. **连续拾音**：目标是唤醒后持续拾音、音频直接进实时会话。历史上出现过第二轮时上一轮连续麦未关（12-09，当时未一起改）。当前是否仍有残留未验证。
4. **抢话 / 打断**：设备日志里能看到 `barge_in` 事件（epoch 12），但抢话体验没有被张鹏确认验收。
5. **唤醒到响应的延时、切页卡顿**：12-14 张鹏反馈从唤醒到接上对话有延时，页面切过去会卡一下。唤醒本地化（`ee7fed6`）之后的延时对比没有形成结论。
6. **本地工具端到端**：见上节，当前未启用、未真机验证。
7. **桌宠画面**：见 README 第 7 节，未实机确认。
8. **原生简答叠音**：12-13 出现过原生回复与我们的回复同时响起、第二轮崩溃、唤醒后只剩原生响应且界面没切过去。之后有 `9e87baf` 等修复，相关分析见 `analysis/2026-12-13-native-answer-overlap-*.md`。

## 5. 记录但未要求实现的产品事项（不要自行开工）

- 配置向导第 3 步改为先选后端助手类型，再展开对应配置。
- 表情球（aora-bot）与桌宠（dsh-pet）应是同一套会话/点击流程，只换视觉插件；选卡标题写明名称；桌宠缺预览；背景可配置等。
- 处理过程中的停止能力（按钮或双击）；播报开头偶发截字。
