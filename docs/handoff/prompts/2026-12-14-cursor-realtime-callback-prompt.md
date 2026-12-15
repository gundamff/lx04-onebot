# 任务：实时回调对接 + 本地工具调用 agent + 三处收口

你在单位机仓库 `D:\gits\lx04-onebot-src` 工作。当前 HEAD 应为 `ee7fed6`（`feat(wake): localize turn/realtime wake startup...`），已与 `origin/main` 对齐。请先 `git status` / `git log -1` 确认；有未提交的无关草稿（`_*.md`、`_*.py`、`_run-*`、`_runtime-logs/` 等）一律不要提交。

## 背景（已发生）
- 唤醒后音箱本地启动豆包实时对话、切页与连豆包并行的链路已通（ee7fed6）。
- 用户实测一轮后确认链路通了；反重力额度紧，**本次必须由 Cursor 改，不要用 agy**。
- 用户同意：回调对接豆包 Seeduplex + Gemini Live 同类事件；除驱动 UI/会话状态外，要具备生产力——实时会话声明本地工具，模型发 tool call，**电脑上的 agent 执行**，结果交回当前实时会话播报/展示。
- 不要走「把识别文字同步给 agent 再打断云端」那条路；不要让云端先说「做不了」再由本地补一句。

## 目标 1：共用实时回调处理
对接豆包 Seeduplex，以及 Gemini Live 的同类事件，做成**共用处理**（不要把 Gemini Live 做成完整官方支持）。事件至少包括：
- 转写（user transcript）
- 模型文字（assistant text）
- 下行音频（assistant audio）
- 打断（interrupted / barge-in）
- 一轮结束（turn_complete）
- 工具调用（tool_call）

用这些事件驱动桌宠/表情球的听/想/说，并同步会话状态。

仓库里已有归一化类型可复用/扩展：
- `src/lx04_onebot/realtime/base.py`：`RealtimeEvent`、`RealtimeToolCall`
- `src/lx04_onebot/realtime/host_session.py`：主机事件环，注释写明有 tool call hook 但「no tool platform」
- `src/lx04_onebot/realtime/doubao_seeduplex.py`、`device_native.py`（音箱侧原生双工时 PC 只吃遥测）
- 测试：`tests/test_realtime_host_event_loop.py` 等

请自行摸清现有遥测/事件如何从音箱 APK 报到主机，把 tool_call 与其它事件接到同一套处理，而不是各写一套。

## 目标 2：生产力 / 本地工具 → 电脑 agent
- 实时会话（豆包与 Gemini Live 都走这套口）声明本地工具。
- 模型发出工具调用后，由**电脑上的 agent**执行（例：查 D 盘空间、写作「鹈鹕骑自行车」这类任务）。
- 执行结果交回**当前**实时会话播报或展示。
- 密钥不要打印、不要提交、不要写进日志明文。
- 自行查清本仓库/本机已有的 agent 接入点（若已有 OpenCode/本地 runner/插件钩子就接上；没有就加一个清晰、可测的主机侧执行口，并在配置示例里说明）。优先可测、可关、默认可安全降级。

## 目标 3：上一轮三处收口（一起做）

### 3a 单台快路径唤醒，输掉仲裁不能启动
- 设备当前 `wake_trigger_policy=arbitration_won`，仍要等官方多设备判定（约 0.5s）。
- 此前认可方向：实时已配置时，**单台**不等官方多设备判定，从本地唤醒就开始；若随后收到 `WAKEUP_CANCEL` / `msg=5009` 要立刻停。
- 附近还有别的小爱时，**输掉的设备不能去连豆包**。
- 把单台快路径落实（例如 `local_vpm_single_device` 或等价逻辑）；不要让输掉仲裁的设备启动。
- 相关线索：`LocalWakeStateMachine.java`、`config.py` 的 `wake_trigger_policy`、`scripts/device_wake_bridge.py`、`tests/test_local_wake_and_parallel_start.py`。

### 3b 切页不再绕远，音箱要能真正切到桌宠页
- 实测：`directPbOk=false`、`hostAssistOk=true`。X1 上 PhoneBoxAgent 只监听 `127.0.0.1:8765`，音箱配的是 `http://192.168.31.161:8765`，直连失败后改由电脑主机代切（约 1.6s）。
- 优先让音箱能真正切到桌宠页（例如让 PhoneBox 对局域网可达，或给音箱一条可靠的直连/代理路径）。不要改 HOME（`com.xiaomi.micolauncher`）。
- PhoneBox 相关：`src/lx04_onebot/phonebox/client.py`、`scripts/phonebox_sync.py`、`docs/phonebox-companion.md`。PhoneBox 本体若在 X1 上跑，可改本仓的同步/启动/配置说明与桥接逻辑；不要去改无关个人项目。

### 3c 去掉结束时重复切主页
- 实测：音箱本地回 home 后，桥又 `phonebox_goto home`，切了两次。去掉重复。

## 明确不要做
- 不要专门扩「识别里混入豆包自己回话」的回声抑制（用户这次没点名）。
- 不要改 HOME；`persist.mi.aivs.ip` 保持 `127.0.0.1`；不要卸载 Nabu（`dev.herald.lx04`）。
- 不要 force push；不要提交密钥和无关草稿文件。
- 不要自行扩大成全平台完整 Gemini Live 官方支持。

## 诊断与测试
- 保持诊断日志（便于对照直连/代切、唤醒策略、tool call）。
- 补/改自动化测试，覆盖：共用事件处理、tool call→agent→回灌、单台快路径与取消/输掉不启动、结束不重复切页、切页直连优先等你改到的行为。
- 本地测试通过后再提交并推送到 `origin/main`（或当前跟踪分支）。公司任务约定：测过就提交推送，不必再问。

## 部署（若改了 APK）
- 单位机与家里 X1 的 debug 签名不同，**单位机编的 APK 不能直接 adb install -r 到音箱**。
- 若有 APK 改动：在家里 X1 的 `D:\gits\lx04-onebot-path-b` 拉取后重编再装。**不要** `git reset` / `checkout` 毁掉 Path B 工作树；不要卸载现有应用。
- 音箱序列号 `21065/A9NJ92919`；adb：`C:\Users\zhang\AppData\Local\Android\Sdk\platform-tools\adb.exe`（在 X1 上）。
- 安装后核对音箱安装包与编出来的包 SHA256 一致；配置同步仍有效。
- 若本机无法直接操作 X1，把需要在 X1 执行的精确步骤写进提交说明/回报文件，并保证源码已推送。

## 完成标准
1. 代码与测试落地上述 1–3；测试通过。
2. 已 commit + push（无密钥、无关草稿）。
3. 在仓库根写一份简短回报文件 `_cursor-realtime-callback-report.md`（**这个文件也不要 commit**），内容用中文写清：
   - 改了哪些文件/模块
   - 工具调用如何接到电脑 agent（配置项、接口、执行器）
   - 三处收口各自结果
   - 测试命令与结果
   - commit hash 与是否已 push
   - APK 是否有改动、是否已安装、安装哈希
   - 还没验证的实机行为与风险

开始调查并实现。先读相关代码与现有测试，再改。
