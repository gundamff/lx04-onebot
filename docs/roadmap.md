# 迭代路线图

## M0：实机前可测版与三仓拆分

- [x] 确立以**最佳体验**为目标、**社区官改 SP5.5** 为推荐设备底座的路线（不等于安装闭源 Nabu，绝不刷 X08E）
- [x] 完成三仓拆分：音箱主体应用留在本仓 [`lx04-onebot`](https://github.com/gundamff/lx04-onebot)；刷机、备份与安装脚本独立拆至 [`lx04-flash`](https://github.com/gundamff/lx04-flash)；AstrBot 伴随插件独立拆至 [`lx04-astrbot-plugin`](https://github.com/gundamff/lx04-astrbot-plugin)；`quota-status-board` 与 DSH 酒馆 / Hermes 原型暂留本仓 `plugins/`（DSH / Hermes 后续可各自独立成仓）
- [x] 落地三项并列对话模式配置与状态机（官方原版小爱 / OneBot 协议后端 / 双向实时语音接口占位）
- [x] 落地标准 OneBot v11 协议编解码、正向/反向 WebSocket、纯标准库 WS 传输与本机标准 WS 回声后端
- [x] 落地真实 TTS 播报（Windows SAPI 离线中文 / macOS `say` / Linux `espeak-ng` + 可选 `edge-tts` + 纯标准库 WAV 落盘兜底）
- [x] 落地统一本地 Web 服务：表情角色实时预览与对话联调（`/orb`，Powered by Aora Bot）、音箱/浏览器同套基础设置页（`/settings`）、额外编码/额度状态轮播页（`/status`）
- [x] 落地 `plugins/` 规范、JSON Schema 与外部插件路径加载器，保留 `bridge/` 日常管理转发桥占位
- [x] 补齐单元测试、本地端到端联调测试与仓边界校验（刷机红线单测随刷机脚本迁至 `lx04-flash`）

## M1：LX04 到手与 SP5.5 底座就绪（通过 `lx04-flash` 执行）

- [ ] **第一步核对底标确为 `LX04`** 并在 [`lx04-flash`](https://github.com/gundamff/lx04-flash) 中先 `-DryRun` 再运行 `scripts/01-check-device.ps1`（绝对不要用 LX04 固件或脚本碰现有 X08E）
- [ ] 查看当前固件版本号、屏幕特征并运行 `lx04-flash/scripts/02-backup-device.ps1` + 完成必要底层本地备份
- [ ] 按 `lx04-flash/docs/03-flash-sp55-guide.md` 刷入社区官改 **SP5.5**（刷完多为「2.99.99 开发版」，确认「英语绘本」进安卓桌面正常）
- [ ] 运行 `lx04-flash/scripts/05-capture-logcat-sp55.ps1` 抓取 SP5.5 实机 `logcat` 样本，**重新核对 Goldloli 旁路路径**（因 Goldloli 仅验证过原厂 2.42.118），校准唤醒/获选与 ASR 最终文本正则并补充脱敏回放测试
- [ ] 必要时若主路径一时未就绪，可用 `xiaogpt --use_command` 作临时备用验通路

## M2 预备（实机前可完成的板端脚手架 · 不勾选 M1/M2 实机项）

- [x] 为 Android 8.1 级 WebView 增加 Aora Bot / Swiper / Chart.js / Lucide / CSS 的优雅降级（见 `docs/webview-compat.md`；**实机渲染效果仍待验证**）
- [x] 在 `device/android-webview-kiosk/` 提供可构建的薄 WebView/Kiosk 工程与构建说明（**不提交 APK**；**未在 LX04/SP5.5 验证**）
- [x] 在 [`lx04-flash`](https://github.com/gundamff/lx04-flash) 中维护 `scripts/04-install-app-and-grant.ps1` 指向上述 Kiosk 产物约定，并保持未验证 / `-DryRun` / LX04 红线
- [x] 本机额度采集桥接：`python -m lx04_onebot --collect-status` 写入 gitignored `config/status.local.json`（OpenCode Go / Cursor / Gemini 本地 feed 或 HTTP hook；无密钥入库；无本地文件时仍回落 sample）
- [x] Mode 3 `local_loopback` PC 文字/音频回环（云厂商实流仍占位；音箱麦/喇叭交接仍待实机）
- [x] AstrBot 独立插件（[`lx04-astrbot-plugin`](https://github.com/gundamff/lx04-astrbot-plugin)）与本仓 `plugins/`（`quota-status-board` / DSH 酒馆 / Hermes）的 PC 可测 prototype 适配器

## M2：LX04 实机主体应用闭环

- [ ] 适配 Goldloli 旁路源码出口（遵守 Apache 2.0 版权与 NOTICE，不擅自添加本项目根目录 `LICENSE`），按所选对话模式分流，完成音箱主体应用板端打包并用 `lx04-flash/scripts/04-install-app-and-grant.ps1` 实机验证安装与授权
- [ ] 在 LX04（SP5.5）实机跑通：
  - 模式 1（官方原版小爱，保持米家正常可用）
  - 模式 2（`原厂唤醒获选 → 原厂 ASR 文本 → AstrBot (OneBot v11) → 本机/下发 TTS 播报`）
- [ ] 在 LX04 4 寸屏上验证自定义表情角色、基础设置页、亮度/息屏与音频焦点冲突处理
- [ ] 在 LX04 实机验证额外状态/额度看板（`/status`）WebView 轮播部署（采集脚本已在 PC 侧就绪）
- [ ] 实机确认 `device/android-webview-kiosk` 安装、保活、老 WebView 降级与音频焦点行为

## M3：模式 3 双向实时语音与平台插件落地

- [ ] 基于 `src/lx04_onebot/realtime/` 中立接口，按优先级对接 **OpenAI Realtime / Gemini Live / 豆包 Seeduplex / Hermes** 云实流（唤醒由小爱交接，对话不走 OneBot；PC `local_loopback` 已可测）
- [ ] 在真实 AstrBot 进程中验证 [`lx04-astrbot-plugin`](https://github.com/gundamff/lx04-astrbot-plugin)，并按需深化/拆出本仓 `plugins/` 下的 DSH 酒馆 / Hermes 原型

## M4：可选扩展 —— OneBot → 「日常管理」转发桥

- [ ] 明确「日常管理」原生接口契约与鉴权方式
- [ ] 基于 `src/lx04_onebot/bridge/` 预留接口实现独立协议转换转发桥，保持音箱端协议纯粹
