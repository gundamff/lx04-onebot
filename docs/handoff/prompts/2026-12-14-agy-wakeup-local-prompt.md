# 任务：按张鹏 2026-12-14 18:17 方向，整理并修改轮次/实时两条唤醒链路

## 目标（必须一起做）
1. 先整理「轮次对话」和「实时对话」从唤醒 → 开始对话 → 切页 → 结束 的完整链路，写清每步在电脑还是音箱。
2. 按下面思路改代码：
   - 若已配置为实时对话：不必再经电脑做后续判断/串行交接，音箱应第一时间去拉豆包。
   - 页面 UI 与语音执行无先后，必须并行。
   - 把原先必须走 PC 的启动流程尽量挪到音箱端；电脑只负责把配置同步到音箱。
3. 跑相关测试与能做的编译。
4. 审查后提交并推送到 origin/main（不要 force push；不要提交密钥）。
5. 若改了 APK 或桥：部署到家里 X1 的 Path B（D:\gits\lx04-onebot-path-b），需要时在 X1 重建 APK 再装到音箱；单位机编的 debug APK 与已装包签名不同，adb install -r 会 UPDATE_INCOMPATIBLE，不要卸载绕过。安装后核对 SHA256。不要 git reset/checkout 覆盖 Path B（它脏且落后）；用文件复制并比哈希。
6. 部署后确认 HOME 仍是 com.xiaomi.micolauncher，persist.mi.aivs.ip 仍是 127.0.0.1。不要卸载 Nabu。

## 仓库
- 工作目录：D:\gits\lx04-onebot-src
- 当前 HEAD 应为 4ee952d
- 远端：https://github.com/gundamff/lx04-onebot.git main

## 硬约束
- 实时通话画面必须是表情球或桌宠；不要恢复不透明蓝色遮罩。
- 诊断日志 DUPLEX_TL / realtime_tl 保留，调试阶段尽量全面。
- 官方闹钟不要被误接管。
- 多设备：若提前响应本地 awaken 而不等 MDSPPECH 胜出，必须避免没被选中的设备也启动。若无法可靠判断只有一台，保留对胜出结果的处理并说明取舍。不要为了省 0.5 秒造成双机同时应答。
- 不要打印/提交 API key、access key 等密钥。
- 音箱 adb shell 是 root。远程命令里未加引号的 | 会被设备 shell 解释。不要让含 audioserver 的 grep 误启动 /system/bin/audioserver。
- 本次用户没有单独要求改「开麦前缓冲」；不要把范围扩成提前开麦，除非整理链路时发现它就是启动顺序改造的必要部分。优先：唤醒识别、配置在音箱本地、启动豆包与切页并行、减少经 PC 往返。
- 轮次对话的后端 agent 问答如果仍在电脑上，不要假装能完全去掉电脑。把实际改了什么、哪些仍必须过电脑写清楚。2026-12-10 口径：实时音频不必再过电脑；轮次仍可能过电脑。这次要求轮次与实时一起整理：唤醒/切页/经 PC 才能开始的部分按同一思路改到音箱端。

## 现状（供核对，不要机械照抄）
- 唤醒桥：scripts/device_wake_bridge.py，在 X1 上通过 adb logcat 读音箱日志。
- 匹配的是官方多设备仲裁胜出行：from(1)=MDSPPECH ... WAKEUP_NORMAL。
- 17:57 实测：本地 awaken / from(0)=VPM WAKEUP_NORMAL 在 17:57:57.870；MDSPPECH 胜出行 17:57:58.378（约晚 0.5s）。桥 wake_detected 的 logcatTs=17:57:58.378。
- on_arbitration_won：实时模式先同步压原生播放，然后 show_orb 先切页（注释写 Switch orb page FIRST）。show_orb 返回后才 start_realtime_handoff_session。
- 交接还要向主机取 duplex-bootstrap（含豆包密钥、模型、音色、system_prompt），再经 adb forward 的音箱 HTTP POST /v1/realtime-duplex/start 通知音箱启动。音箱随后自己连豆包。
- 17:57：切页约 17:57:58.76–58.79；音箱收到 duplex arm 17:57:59.892；检测到唤醒到启动约 1.5s；豆包 WS 握手约 1.74s；session.created 17:58:02.065；audiorecord_start 17:58:03.054。麦克风仍等 session.created。
- 轮次（Path B official_intercept）识别文本与回复目前经电脑。

## 期望架构方向
- 配置（模式、豆包参数等）由电脑同步到音箱本地并持久化；密钥同步到音箱时注意不要进 git、日志、截图。
- 音箱自己看到官方唤醒后：若本地配置已是实时对话，立刻连豆包，同时切桌宠/表情球页。
- 电脑不必再：经 adb 读日志 → 切页 → 再把启动参数送回音箱 这一串启动路径（或大幅缩短）。
- 单台场景可考虑不等 MDSPPECH 那 0.5s；多设备必须安全。
- 轮次：唤醒与切页按同样本地化；agent 问答若仍在 PC，保留并写清。

## 交付
在仓库内写一份短报告（例如 _agy-wakeup-local-start-report.md，不要提交密钥），并在结束输出中包含：
1. 两条链路整理（改前/改后，每步在哪）
2. 代码改动要点（文件列表）
3. 测试结果
4. 提交哈希与是否已推送
5. 是否已部署到 Path B / 是否已装 APK / 包哈希核对
6. HOME 与 aivs 回环确认
7. 仍必须过电脑的步骤
8. 风险与未完成项

完成后：git add 相关源码与测试（不要 add 密钥、local.properties、.gradle、无关临时文件）、commit、push。部署按上面规则。

先读代码再改。优先改架构与启动顺序，保持可回滚。
