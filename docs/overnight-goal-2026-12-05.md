# 今晚自主目标书（2026-12-05 → 06 验收）

> 给 `agy /goal` 用。分支：`feat/path-b-official-asr-intercept`。
> 工作区：`C:\Users\zhangpeng\projects\lx04-onebot-path-b`（Path B worktree）。
> 当前 tip / 安装版基线：`c5d7359`。设备：LX04 `192.168.31.80`，序列 `21065/A9NJ92919`。
> 时区：Asia/Hong_Kong。

## 背景（必读）

1. **现网模式 2 主路是官方 ASR 截流（Path B）**：logcat `MICO.cap` / `MICO.speech` → `device_wake_bridge.py` → OneBot/AstrBot → 设备侧 TTS。**已实机跑通**。不得擅自换成「自建云端 ASR + 环形缓冲」当主路。
2. 用户 21:46 反馈「这次好多了」（叠音缓解）；同条提出四条显示/会话问题（见下）。
3. README 已改为两个正交维度（对话模式 × 唤醒来源；两个下拉）。模式 3 选方案 a，**最后做**。
4. 新方向：表情球作为 **PhoneBox 页面**；配置进 **PhoneBox 电脑管理页**；音箱小屏不做配置。

必读文档：

- [`../README.md`](../README.md) 第 2 节与 2.9
- [`open-issues-2026-12-05-path-b.md`](open-issues-2026-12-05-path-b.md)
- [`phonebox-companion.md`](phonebox-companion.md)
- [Issue #3](https://github.com/gundamff/lx04-onebot/issues/3)

## 今晚必须完成（可验收）

### A. 四条显示 / 会话收尾（Issue #3 第 7–10）

| # | 问题 | 完成标准 |
| :--- | :--- | :--- |
| 1 | 长句文字被圆角裁切 | 答句可滚动完整阅读；问句不永久叠在答句上挡字 |
| 2 | 播完不回待机，表情球停在暂停脸 | TTS 结束后自动回到 PhoneBox 待机；球不再死滞 |
| 3 | 停在表情球再唤醒：无我方输出，稍后官方自己出声 | 再次唤醒后有我方 TTS/输出；不应只剩官方自己冒出来 |
| 4 | 频谱条是假的 | 播放时条跟随真实音频；静音时基本不动（可用日志/截图证明） |

自测约束：**不要叫张鹏开口说话**。尽量编 APK；设备可达时装到 `192.168.31.80`。家里 X1 的 ADB：`C:\Users\zhang\AppData\Local\Android\Sdk\platform-tools\adb.exe`（单位机若无直连，用现有可达方式或日志/桥接自测，并在提交说明里写清测了什么）。

### B. 表情球作 PhoneBox 页面 + 配置进管理页

完成标准：

1. 表情球以 PhoneBox **页面**形式出现（Pages + Custom HTML 或网页地址组件）。唤醒切到该页（webhook / rules / `phonebox.goto` / `PUT /api/settings` 等官方公开能力）。
2. **不再**把覆盖层 Activity 盖住 PhoneBox 当长期方案（临时兼容可留，文档标明废弃路径）。
3. 播完走 PhoneBox 自带空闲回主页（对齐 A.2）。
4. 配置在电脑 PhoneBox 管理页完成（常见 `http://127.0.0.1:8765/settings`）；音箱 4 寸屏**不再**承担配置录入。
5. 设置项为**两个下拉**：维度 A 对话模式（官方原版 / 轮次对话 `turn_based`/`onebot` / 实时对话）；维度 B 唤醒来源（原生小爱 / 自定义 KWS）。
6. **端口**：本仓预览现网 `:8875`；**不得抢 PhoneBox 的 8765**。文档写清。
7. 截流、mute、TTS、保活仍在本仓服务/桥接；Custom HTML 只做显示与点按。

### C. 提交与推送

- 改完测完后提交并推送 **同一分支** `feat/path-b-official-asr-intercept`。
- **不要 force-push**。
- 不要提交：秘钥、`_agent-work/`、`.gradle/`、`gradlew*`、`local.properties`、evidence、wav、`PATH-C-BACKUP-ONLY.md`、APK。
- 更新 `docs/open-issues-2026-12-05-path-b.md` 与 Issue #3（评论或正文）标注今晚完成项。

## 明确今晚不要做

- 模式 3 各家 realtime 完整适配
- 自定义 KWS 完整实现
- 安装 Nabu、改 HOME（仍是 MicoLauncher）
- 反编译 / fork / vendor PhoneBox APK
- 把伴随屏能力塞进基础终端
- 用自建云端 ASR / 环形缓冲**推掉**已跑通的官方截流主路

## 红线

- 不反编译闭源包；不提交密钥与 APK。
- 不编造「已在实机验证」；测了什么写什么。
- PowerShell 不要用 `&&`；双引号 python -c 里不要写 `\"`。

## 验收（明天张鹏）

1. 长句可读可滚；播完回 PhoneBox 待机；再唤醒有我方输出；频谱跟音频。
2. 表情球是 PhoneBox 页；配置在电脑管理页、两个下拉；8765 未被本仓抢走。
3. 分支已推送，Issue/docs 已同步。
