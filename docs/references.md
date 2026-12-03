# 参考项目、开源谱系与技术路线对照

> **边界与合规声明**：
> - 本项目**不反编译、不修改**任何闭源签名 APK（包括 Nabu 官方 APK）；
> - 复用或参考开源项目时严格遵守对应协议与署名要求；
> - 公开资料中的所有硬件/日志线索均在实机核对前标注为**「待实机核对」**。

---

## 1. 设备侧唤醒与识别主路径（复用并适配）

| 项目 | 协议 | 核心机制 | 在本项目中的定位与注意点 |
| :--- | :--- | :--- | :--- |
| [Goldloli/xiaoai-deepseek-lx04](https://github.com/Goldloli/xiaoai-deepseek-lx04) | **Apache 2.0** | 有完整源码和实机报告；沿用「小爱同学」唤醒和原厂 ASR/TTS，通过 `logcat` 旁路读取识别文本，原项目出口写死到 DeepSeek | **设备侧唤醒/识别主路径**。我们把它的 DeepSeek 出口改为按所选对话模式分流（模式 1 原版小爱 / 模式 2 标准 OneBot / 模式 3 移交实时语音后端），TTS 支持原厂或可配置引擎。<br>**重要风险**：Goldloli 只在原厂 **`2.42.118`** 上验证过；本项目推荐底座是社区官改 **SP5.5**，**刷完后实机必须重新核对 logcat 路径**。<br>**合规要求**：如后续收录或改编其源码，保留原版权与 `NOTICE` 要求，且**不要**因此给 `lx04-onebot` 根目录擅自添加 `LICENSE` 文件。 |

---

## 2. 明确不作为主路径的对照项目

| 项目 | 核心形态 | 不当主路径的原因与对照价值 |
| :--- | :--- | :--- |
| [huacao59109/deploy-nabu-lx04](https://github.com/huacao59109/deploy-nabu-lx04) | 闭源签名 APK，实时全双工语音（Hermes gpt-live / 豆包 Seeduplex），按社区官改 SP5.5 编写部署流程 | 源码不公开；**刷 SP5.5 不等于安装 Nabu**。不反编译也不修改其 APK；模式 3 实时语音后端采用完全开放的中立接口，不锁死 Nabu 体系。 |
| [rothdren-lion/xiaoai-lx04-doubao](https://github.com/rothdren-lion/xiaoai-lx04-doubao) | 自做唤醒词（「豆包豆包」）+ 实时语音 + 内网中转 | 本项目坚持沿用原厂「小爱同学」唤醒与多设备就近仲裁，不做自定义唤醒词；仅作实时语音与音频路由对照。 |
| [if-lensman/xiaoai-voice-bridge](https://github.com/if-lensman/xiaoai-voice-bridge) | 自做唤醒词（「豆包豆包」）+ 实时语音 + 内网中转桥接 | 同上，作内网语音中转和低延迟音频桥接的工程对照，不作为主路径。 |

---

## 3. UI、看板、固件与其他参考项目

| 项目 / 站点 | 协议 / 性质 | 参考内容与边界 |
| :--- | :--- | :--- |
| [xiaoai.qgmzmy.me/lx04/rom](https://xiaoai.qgmzmy.me/lx04/rom) | 社区公开固件与资料站（文件日期停在约 `2024-03-22`） | 官改（SP2/SP4/SP5/SP5.5/SP6）、正式版（2.30.4 / 2.6.8）与工程 ROM 资料来源。详见 [docs/hardware-notes.md](hardware-notes.md)；严禁将 LX04 固件刷到 X08E。 |
| [sam70361/aora-bot](https://github.com/sam70361/aora-bot) | Aora Bot License 1.1（个人/开源/<=3 人小团队免费，公开产品需署名） | **表情球交互参考谱系**。本仓库当前内置的表情球 SVG/动画与 JSON 主题包格式为独立实现，未复制其受限视觉资产；如后续直接复用其代码/素材须严格遵守其许可与署名要求。 |
| [syu-lk4b/xiaoai-lx04-agent-screen](https://github.com/syu-lk4b/xiaoai-lx04-agent-screen)（基于 [cenzihao1987-svg/lx04-status-display](https://github.com/cenzihao1987-svg/lx04-status-display)） | **MIT** | 按 SP5.5 编写的 LX04 状态显示/轮播项目。借鉴其 4 寸屏状态页与轮播展示思路，用于本项目**额外的编码/额度看板**（OpenCode Go、Cursor、Gemini/反重力）；**不照搬**其中的 Mac 专用功能（相册、`caffeinate`、Mac 音量控制）。 |
| [getgithubx/xiaoai-hermes](https://github.com/getgithubx/xiaoai-hermes) | 开源对照 | 小爱接入 Hermes 实时语音思路对照，可供模式 3 实时语音后端与 Hermes 插件设计参考。 |
| [yihong0618/xiaogpt](https://github.com/yihong0618/xiaogpt) | MIT | 免 root、走小米云接口的小爱 LLM 桥接工具；LX04 实机通常需要 `--use_command`。**可作为明天主路径未就绪时的临时备用验通路**，不是本项目主架构。 |
| [Giton22/kyllene](https://github.com/Giton22/kyllene) | 开源对照 | 小爱触屏音箱改造与系统行为的公开背景参考。 |
