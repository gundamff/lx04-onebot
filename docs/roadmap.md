# 迭代路线图

## M0：实机前可测版与三仓拆分

- [x] 确立以**最佳体验**为目标、**社区官改 SP5.5** 为推荐设备底座、**老爱桌面** 为产品名的三层架构（设备层 / 管道层 / 后端层）
- [x] 完成三仓拆分：音箱主体应用与宿主机运行时留在本仓 [`lx04-onebot`](https://github.com/gundamff/lx04-onebot)；刷机、备份与设备准备脚本拆至 [`lx04-flash`](https://github.com/gundamff/lx04-flash)；AstrBot 伴随插件拆至 [`lx04-astrbot-plugin`](https://github.com/gundamff/lx04-astrbot-plugin)
- [x] 落地管道/后端配置矩阵与轮次对话状态机（当前交付 **原生唤醒 + 轮次对话**；原版小爱透传保留米家红线；实时语音仅预留抽象接口）
- [x] 落地标准 OneBot v11 协议编解码、正向/反向 WebSocket、纯标准库 WS 传输与本机标准 WS 回声后端
- [x] 落地真实 TTS 播报（MiMo TTS / Windows SAPI / macOS `say` / Linux `espeak-ng` / 可选 `edge-tts` / WAV 兜底）与 5 段真实 PCM 频谱提取
- [x] 落地宿主机 Web 服务（`:8875`，避开 PhoneBox `:8765`）：PhoneBox 表情球页（`/phonebox/orb`）、电脑管理配置页（`/phonebox/settings`）、本地预览页（`/orb`）与完整设置页（`/settings`）
- [x] 落地 `plugins/` 规范、JSON Schema 与外部插件路径加载器，保留 `bridge/` 转发桥占位
- [x] 补齐单元测试、端到端回归测试与仓边界校验

## M1：LX04 硬件准备与 SP5.5 底座就绪（通过 `lx04-flash` 执行）

- [ ] **第一步核对底标确为 `LX04`** 并在 [`lx04-flash`](https://github.com/gundamff/lx04-flash) 中先 `-DryRun` 再运行 `scripts/01-check-device.ps1`
- [ ] 查看当前固件版本号、屏幕特征并运行 `lx04-flash/scripts/02-backup-device.ps1` + 完成必要底层本地备份
- [ ] 按 `lx04-flash/docs/03-flash-sp55-guide.md` 刷入社区官改 **SP5.5**（刷完多为「2.99.99 开发版」，确认「英语绘本」进安卓桌面正常）
- [ ] 运行 `lx04-flash/scripts/05-capture-logcat-sp55.ps1` 或本仓 `scripts/probe_sp55_official_asr.py` 抓取 SP5.5 实机 `logcat` 样本，核对本机唤醒/仲裁与 ASR 最终文本路径
- [ ] 必要时若主路径一时未就绪，可用 `xiaogpt --use_command` 作临时备用验通路

## M2 预备（板端脚手架与 PhoneBox 页面化集成）

- [x] 为老 WebView（如 Android 8.1 原厂 Chromium 61）增加 Aora Bot / CSS 优雅降级（见 `docs/webview-compat.md`）
- [x] 在 `device/android-webview-kiosk/` 提供可构建的 **老爱桌面** 后台服务/过渡 Kiosk 壳（`:app`）与跨 UID 看护模块（`:reopen`），暴露 `:8876` 主动播报 HTTP API（**不提交 APK**；**不设默认 HOME**）
- [x] 落地官方 PhoneBox 公开 HTTP API 客户端与同步脚本（`src/lx04_onebot/phonebox/`、`scripts/phonebox_sync.py --install --custom-html-only`），将 `laoai-orb` 注册为 PhoneBox 页面，配置统一放电脑端 `:8875/phonebox/settings`（**不反编译、不 fork、不 vendor PhoneBox APK**）
- [x] 在 [`lx04-flash`](https://github.com/gundamff/lx04-flash) 中维护 `scripts/04-install-app-and-grant.ps1`、`06-webview-upgrade-prep.ps1`、`07-phonebox-pair-hint.ps1` 与 `08-disable-mijia-user.ps1`
- [x] 落地实时接口 PC `local_loopback` 调试桩（云厂商实流与音箱麦/喇叭交接属于未来规划）
- [x] 落地 AstrBot 独立插件（[`lx04-astrbot-plugin`](https://github.com/gundamff/lx04-astrbot-plugin)）及本仓 `plugins/` 下的原型适配器（`quota-status-board` 仅作历史遗留原型，最终额度卡走官方 PhoneBox）

## 升级后集成官方 PhoneBox 路线（阶段 A → 阶段 B → 阶段 C）

> **统一口径（老爱桌面）**：WebView 升至 Chromium 83+（实测可达 138.x）后，**默认待机桌面 = 官方 PhoneBox**（日常与最终额度卡归口 PhoneBox），**语音唤醒 = 切入 PhoneBox `custom-html-only` 表情球页（`laoai-orb`）**，**当前交付主路径 = 原生唤醒 + 轮次对话（Path B + OneBot + TTS）**；Kiosk 壳主要作后台播报/静音服务及未装 PhoneBox 时的降级兜底。全程坚持：**不反编译/不 fork/不 vendor PhoneBox、不提交 APK、不设默认 HOME**。

### 阶段 A · WebView 升级（底座准备）
- [ ] 在底标确为 `LX04` 且已刷社区官改 SP5.5 的设备上，使用 [`lx04-flash`](https://github.com/gundamff/lx04-flash) 的 `06-webview-upgrade-prep` 探测当前 System WebView 版本并先备份原厂包
- [ ] 按需将 WebView 升级至 Chromium 83+（实测可达 138.x；升级完成前可先用老 WebView CSS 降级）

### 阶段 B · 用户态安装官方 PhoneBox APK
- [ ] 通过用户态 `adb install` 安装官方 PhoneBox APK（常见包名 `net.oxog.phonebox.deskpanel`，部分构建可能为 `com.ersinkoc.phonebox`，均不入仓、不合并源码）
- [ ] 与电脑侧 PhoneBox Agent（`:8765`）完成官方 USB 或 `phonebox://pair` 配对，并在 PhoneBox 中配置日常桌面卡片与最终额度卡

### 阶段 C · PhoneBox 页面化与唤醒切换闭环
- [ ] 在电脑端 `:8875/phonebox/settings` 或运行 `python scripts/phonebox_sync.py --install --custom-html-only` 写入 `laoai-orb` 页面
- [ ] 验证唤醒切至 `laoai-orb`、后台 `KioskKeepAliveService` 通过 `STREAM_ALARM` 播报、播完自动回 PhoneBox 待机主页（且不屏蔽官方闹钟与提醒）

## M2：LX04 实机主体应用闭环

- [ ] 在各批次 LX04（SP5.5）上持续验证当前交付主路径 **原生唤醒 + 轮次对话（Path B 官方 ASR 截流 → OneBot v11 / AstrBot → TTS 播报 + PhoneBox `laoai-orb`）** 以及原版小爱透传（保持米家与闹钟正常）
- [ ] 持续收尾 Path B 已知差距：降低端到端响应延迟（拆解 OneBot/LLM 与 TTS 耗时）、观察多轮对话静音门控与官方闹钟边界
- [ ] 在 LX04 4 寸横屏上验证 `device/android-webview-kiosk`（后台 `:8876` 主动播报服务 + `:reopen` 跨 UID 看护）的长期保活与音频焦点行为
- [ ] 验证未装 PhoneBox 或老 WebView 时的降级兜底路径

## M3：未来演进 —— 自定义 KWS、实时语音后端与生态插件

- [ ] 探索设备层可选强化（环形缓冲防丢句首）与自定义 KWS（`custom_kws`，如 sherpa-onnx 在 LX04 算力/内存下的可行性评估）
- [ ] 基于 `src/lx04_onebot/realtime/` 中立接口，按需对接 **OpenAI Realtime / Gemini Live / 豆包 Seeduplex / Hermes** 实时语音适配器（优先由实时模型通过 tool calling 调用外部工具，不把 OneBot 当流式外壳）
- [ ] 在真实 AstrBot 实例中持续打磨 [`lx04-astrbot-plugin`](https://github.com/gundamff/lx04-astrbot-plugin)，并按需将 DSH 酒馆 / Hermes 原型独立成仓

## M4：可选扩展 —— OneBot → 「日常管理」转发桥

- [ ] 明确「日常管理」原生接口契约与鉴权方式
- [ ] 基于 `src/lx04_onebot/bridge/` 预留接口实现独立协议转换转发桥，保持音箱端协议纯粹

## 进行中：唤醒页可替换（dsh-pet v1）

- [x] 将 [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet)（代码 MIT，默认素材 CC BY-NC-SA 4.0；不整仓 vendor）接入为独立 PhoneBox 12×6 网格页面 `laoai-dsh-pet`（默认保留 `laoai-orb`），支持 `phonebox_sync.py` 与 `/phonebox/settings` 安装/更新两页且互不覆盖用户页面
- [x] 唤醒目标沿用 `phonebox.orb_page_id` / `LX04_PHONEBOX_ORB_PAGE`（默认 `laoai-orb`，设置页可切换）；完成 `:8875` 白名单局域网反代（不暴露 dsh-pet 语音/聊天/管理端点）、`idle/listening/thinking/speaking/error` → `work-status` 状态映射、可导入示例 [`config/phonebox-dsh-pet-page.example.json`](../config/phonebox-dsh-pet-page.example.json) 与自动化测试
- [ ] 在 LX04 实机 PhoneBox 环境中联调 `laoai-dsh-pet` 触屏交互、透明 `.webm` 帧率与 512MB 内存表现（降级 Kiosk 壳暂不接 dsh-pet；其他桌宠后续按独立适配项目处理）

## 已记录、暂不着手

以下条目已记入路线图，**当前不排期、不开始实现**。

- [ ] **返回原生小爱桌面并可再拉起 PhoneBox**：提供一个 tab / 页面，让用户可以回到原生小爱桌面，使用原生机功能；同时也能再次拉起官方 PhoneBox。
- [ ] **其他桌宠生态扩展**：除已接入的 `dsh-pet` 外，若后续支持其他桌宠，交互部分预计以独立适配项目推进，不把各桌宠逻辑塞进主体应用。