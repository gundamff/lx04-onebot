# 参考项目、开源谱系与借鉴边界

> **边界与合规声明**：
> - 本项目（**老爱桌面** / `lx04-onebot`）**不反编译、不修改**任何闭源签名 APK（包括 Nabu 官方 APK）；
> - **不反编译、不 fork、不 vendor** 官方 PhoneBox APK 或整仓源码；
> - 复用或参考开源项目时严格遵守对应协议、版权与商标政策；
> - 关联独立仓库：刷机与设备准备脚本见 [gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)，AstrBot 伴随插件见 [gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)。

---

## 1. 核心参考项目对照（参考了什么 vs 未复制什么）

| 项目 | 协议 / 性质 | 本项目参考或使用的内容 | 明确不做 / 未复制的内容 |
| :--- | :--- | :--- | :--- |
| [ersinkoc/phonebox](https://github.com/ersinkoc/phonebox) | **MIT** | 作为当前待机桌面与最终日常/额度卡片承载方（常见包名 `net.oxog.phonebox.deskpanel`）；仅通过其公开 HTTP API（`/api/settings`、`/api/goto/<page>`、`/api/push/<key>`）注册并切换 `custom-html-only` 表情球页（`laoai-orb`）。 | **不反编译、不 fork、不 vendor PhoneBox APK 或整仓源码**；不抢占 PhoneBox 默认端口 `:8765`。 |
| [sam70361/aora-bot](https://github.com/sam70361/aora-bot) | **MIT**（名称与官方 logo 受 `TRADEMARKS.md` 约束） | 接入官方主线 `@aora-bot/element@0.3.0` `<aora-bot>` Web Component 作为表情角色引擎，上游 `LICENSE` 与 `TRADEMARKS.md` 保留于 `third_party/aora-bot/`，对外按要求标注 **Powered by Aora Bot**。 | 产品命名为 **老爱桌面**，**不命名为 Aora Bot 或易混淆名称**；不使用其官方 logo 作本产品图标；不使用旧版 `emotion-ball` 分支或闭源包素材。 |
| [Goldloli/xiaoai-deepseek-lx04](https://github.com/Goldloli/xiaoai-deepseek-lx04) | **Apache 2.0** | 早期参考其「保留原厂『小爱同学』唤醒 + 旁路读取官方 ASR 终稿 + 临时静音压制原生抢答」思路。 | **未整包复制其设备端 Go/Magisk 栈**。当前主路径为本仓库独立实现的宿主机 Path B（`scripts/device_wake_bridge.py` 监听 `MICO.cap`/`MICO.speech` + `LocalAudioGate` + OneBot v11 + 设备侧 TTS）。且 Goldloli 早期仅验证过原厂 `2.42.118`，SP5.5 须实机核对。 |
| [syu-lk4b/xiaoai-lx04-agent-screen](https://github.com/syu-lk4b/xiaoai-lx04-agent-screen)（基于 [cenzihao1987-svg/lx04-status-display](https://github.com/cenzihao1987-svg/lx04-status-display)） | **MIT** | 早期仅参考其 4 寸屏轮播卡片与本地 JSON 驱动思路。 | **未整包搬入代码，未复制背景视频，未照搬 Mac 专用工具**（相册、`caffeinate`、Mac 音量控制）。当前日常待机与最终额度卡已归口官方 PhoneBox。 |
| [EtherealX2/DroidDeck-LX04](https://github.com/EtherealX2/DroidDeck-LX04) | **MIT** | 仅作 LX04 伴随屏功能与插件扩展思路参考（可通过外部插件协同，不依赖新版 WebView 的思路亦具参考价值）。 | **不与主应用缝合成单体 App，不整仓合入本仓库**。 |
| [huacao59109/deploy-nabu-lx04](https://github.com/huacao59109/deploy-nabu-lx04) | 闭源签名 APK 部署仓 | 仅作 4 寸横屏表情球视觉尺寸比例与设备部署边界对照。 | **不安装、不反编译、不复用闭源 Nabu APK；不更换系统 HOME**（保持 `MicoLauncher`）。刷 SP5.5 不等于安装 Nabu。 |

---

## 2. 其他开源组件与对照项目

| 项目 / 站点 | 协议 / 性质 | 参考内容与边界 |
| :--- | :--- | :--- |
| [nolimits4web/swiper](https://github.com/nolimits4web/swiper) / [chartjs/Chart.js](https://github.com/chartjs/Chart.js) / [lucide-icons/lucide](https://github.com/lucide-icons/lucide) | **MIT** / **MIT** / **ISC** | 降级 Web 预览页使用的前端组件，上游许可均保留于 `third_party/`。 |
| [rothdren-lion/xiaoai-lx04-doubao](https://github.com/rothdren-lion/xiaoai-lx04-doubao) / [if-lensman/xiaoai-voice-bridge](https://github.com/if-lensman/xiaoai-voice-bridge) | 开源对照 | 自做唤醒词 + 实时语音中转的工程对照，不作为当前主路径；可供未来规划中的 `custom_kws` / `realtime-adapter` 阶段参考。 |
| [getgithubx/xiaoai-hermes](https://github.com/getgithubx/xiaoai-hermes) | 开源对照 | 小爱接入 Hermes 实时语音的思路对照，供未来 `realtime-adapter` 与原型插件参考。 |
| [yihong0618/xiaogpt](https://github.com/yihong0618/xiaogpt) | **MIT** | 免 root、走小米云接口的临时备用验通路（LX04 通常需 `--use_command`），不是本项目主架构。 |
| [Giton22/kyllene](https://github.com/Giton22/kyllene) | 开源对照 | 小爱触屏音箱改造与系统行为的公开背景参考。 |
| 恩山论坛 LX04 资源帖 / [xiaoai.qgmzmy.me/lx04/rom](https://xiaoai.qgmzmy.me/lx04/rom) | 社区固件索引 | LX04 ROM 分类与 SP5.5 刷机指南统一维护于 [gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)；严禁将 LX04 固件刷入 `X08E`。 |

---

## 3. 易混淆同名项目（不是 LX04 Nabu）

| 项目 | 说明 |
| :--- | :--- |
| [mewmix/nabu](https://github.com/mewmix/nabu) | 安卓本地 TTS/LLM 试验台（Kokoro、Supertonic、Gemma 等，GPL-3.0）。**仅与 Nabu 重名**，与小爱触屏音箱 LX04 助手无关。 |

---

## 4. 与当前 Path B 主路径的流程对照

当前已交付主路径为 **原生唤醒 + 轮次对话（Path B：`LX04_ASR_MODE=official_intercept`）**：官方云 ASR → 宿主机 logcat 截流（`MICO.cap`/`MICO.speech`）→ 切入 PhoneBox `laoai-orb` → 静音门控抑制官方播报 → OneBot v11 / AstrBot → TTS 合成与音箱 `STREAM_ALARM` 播报 → 回 PhoneBox 待机。

| 维度 | Goldloli（早期参考） | deploy-nabu-lx04（公开材料） | 本项目 Path B（当前交付） |
| :--- | :--- | :--- | :--- |
| 唤醒 | 原厂「小爱同学」 | 共存/接管差异见其部署说明；源码不公开 | 原生「小爱同学」唤醒与多设备仲裁 |
| ASR | 官方 ASR，板端 logcat 旁路 | 闭源 APK，公开材料无法确认细节 | 官方 ASR，宿主机截获 `MICO.cap`/`MICO.speech` |
| 官方能力 | 规则分流原生 vs DeepSeek | 偏独立实时语音助手部署 | 截流增强，不破坏官方 ASR、闹钟与提醒 |
| 压官方播报 | DeepSeek 分支临时主播放静音 | 闭源，无法从公开材料确认 | 设备侧 `LocalAudioGate` + 宿主机 `AudioServiceMuteGuard`（`master_mute`）；播我方 TTS 前解除静音并走 `STREAM_ALARM` |
| UI 与待机 | 原生对话界面为主 | 闭源 Nabu 通话/桌面 UI（仅对照表情球尺寸） | 官方 PhoneBox 待机 + `custom-html-only` 表情球页（`laoai-orb`）；Kiosk 壳作后台服务/降级兜底 |
| 已知待优化项 | — | — | 见 [`docs/path-b-known-issues.md`](path-b-known-issues.md)（短句与长句延迟拆解、偶发叠音收尾） |
