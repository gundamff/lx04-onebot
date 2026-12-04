# 迭代路线图

## M0：实机前可测版（2026-12-03 晚完成，面向 2026-12-04 晚 LX04 到手）

- [x] 确立以**最佳体验**为目标、**社区官改 SP5.5** 为推荐设备底座的路线（不等于安装 Nabu，绝不刷 X08E）
- [x] 明确仓库三块组成：音箱主体应用（`device/` + `src/lx04_onebot/` + `config/`）、独立刷机和安装脚本（`flash/`，含 LX04 红线校验，不内置镜像，尚未实机验证）、独立各 Agent 适配插件（`plugins/`，第一版仅接口/目录/清单，可选装音箱或电脑）；额度看板独立于基础配置之外
- [x] 落地三项并列对话模式配置与状态机（官方原版小爱 / OneBot 协议后端 / 双向实时语音接口占位）
- [x] 落地标准 OneBot v11 协议编解码、正向/反向 WebSocket、纯标准库 WS 传输与本机标准 WS 回声后端
- [x] 落地真实 TTS 播报（Windows SAPI 离线中文 / macOS `say` / Linux `espeak-ng` + 可选 `edge-tts` + 纯标准库 WAV 落盘兜底）
- [x] 落地统一本地 Web 服务：表情球实时预览与对话联调（`/orb`）、音箱/浏览器同套基础设置页（`/settings`）、额外编码/额度状态轮播页（`/status`）
- [x] 落地 `plugins/` 目录规范、JSON Schema 与外部插件加载注册器，保留 `bridge/` 日常管理转发桥占位
- [x] 补齐单元测试、本地端到端联调测试与 `flash/` LX04 安全检查单测

## M1：LX04 到手与 SP5.5 底座就绪（2026-12-04 晚 HKT）

- [ ] **第一步核对底标确为 `LX04`** 并运行 `flash/01-check-device.ps1`（绝对不要用 LX04 固件或脚本碰现有 X08E）
- [ ] 查看当前固件版本号、屏幕特征并运行 `flash/02-backup-device.ps1` + 完成必要底层本地备份
- [ ] 按 `flash/03-flash-sp55-guide.md` 刷入社区官改 **SP5.5**（刷完多为「2.99.99 开发版」，确认「英语绘本」进安卓桌面正常）
- [ ] 运行 `flash/05-capture-logcat-sp55.ps1` 抓取 SP5.5 实机 `logcat` 样本，**重新核对 Goldloli 旁路路径**（因 Goldloli 仅验证过原厂 2.42.118），校准唤醒/获选与 ASR 最终文本正则并补充脱敏回放测试
- [ ] 必要时若主路径一时未就绪，可用 `xiaogpt --use_command` 作临时备用验通路

## M2 预备（实机前可完成的板端脚手架 · 不勾选 M1/M2 实机项）

- [x] 为 Android 8.1 级 WebView 增加 Aora Bot / Swiper / Chart.js / Lucide / CSS 的优雅降级（见 `docs/webview-compat.md`；**实机渲染效果仍待验证**）
- [x] 在 `device/android-webview-kiosk/` 提供可构建的薄 WebView/Kiosk 工程与构建说明（**不提交 APK**；**未在 LX04/SP5.5 验证**）
- [x] `flash/04-install-app-and-grant.ps1` 指向上述产物路径约定，并保持未验证 / DryRun / LX04 红线
- [x] 本机额度采集桥接：`python3 -m lx04_onebot --collect-status` 写入 gitignored `config/status.local.json`（OpenCode Go / Cursor / Gemini 本地 feed 或 HTTP hook；无密钥入库；无本地文件时仍回落 sample）
- [x] Mode 3 `local_loopback` PC 文字/音频回环（云厂商实流仍占位；音箱麦/喇叭交接仍待实机）
- [x] `plugins/` AstrBot / DSH 酒馆 / Hermes / quota-status-board 的 PC 可测 prototype 适配器（`AgentPluginAdapter` lifecycle）

## M2：LX04 实机主体应用闭环

- [ ] 适配 Goldloli 旁路源码出口（遵守 Apache 2.0 版权与 NOTICE，不擅自添加本项目根目录 `LICENSE`），按所选对话模式分流，完成音箱主体应用板端打包并用 `flash/04-install-app-and-grant.ps1` 实机验证安装与授权
- [ ] 在 LX04（SP5.5）实机跑通：
  - 模式 1（官方原版小爱，保持米家正常可用）
  - 模式 2（`原厂唤醒获选 → 原厂 ASR 文本 → X1 AstrBot (OneBot v11) → 本机/下发 TTS 播报`）
- [ ] 在 LX04 4 寸屏上验证自定义表情球、基础设置页、亮度/息屏与音频焦点冲突处理
- [ ] 在 LX04 实机验证额外状态/额度看板（`/status`）WebView 轮播部署（采集脚本已在 PC 侧就绪）
- [ ] 实机确认 `device/android-webview-kiosk` 安装、保活、老 WebView 降级与音频焦点行为

## M3：模式 3 双向实时语音与平台插件落地

- [ ] 基于 `src/lx04_onebot/realtime/` 中立接口，按优先级对接 **OpenAI Realtime / Gemini Live / 豆包 Seeduplex / Hermes** 云实流（唤醒由小爱交接，对话不走 OneBot；PC `local_loopback` 已可测）
- [ ] 将 `plugins/` 下 AstrBot / DSH 酒馆 / Hermes prototype 深化为与真实平台进程的完整业务耦合，并支持安装时选择装到音箱或电脑

## M4：可选扩展 —— OneBot → 「日常管理」转发桥

- [ ] 明确「日常管理」原生接口契约与鉴权方式
- [ ] 基于 `src/lx04_onebot/bridge/` 预留接口实现独立协议转换转发桥，保持音箱端协议纯粹
