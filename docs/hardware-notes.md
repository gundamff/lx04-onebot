# LX04 音箱端实机适配说明（刷机流程已拆至 `lx04-flash`）

> [!CAUTION]
> **刷机、备份、ROM 风险详表、可选 WebView/PhoneBox/米家辅助、APK 安装授权与 `logcat` 抓取脚本已全部迁至独立仓库：[https://github.com/gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)**。
>
> **硬件安全红线（任何时候不可违反）**：
> 1. 先在 `lx04-flash` 中运行 `-DryRun` 演练，并亲眼确认机身底标严格为 **`LX04`**。
> 2. **绝对禁止**用任何 LX04 固件或刷机脚本去刷 **`X08E`**（或任何非 `LX04` 设备）。
> 3. 务必先记录固件并备份，再刷 **社区官改 SP5.5**（不等于安装或复用闭源 Nabu APK；保持 `MicoLauncher` 为系统 HOME）。
> 4. `Goldloli/xiaoai-deepseek-lx04` 早期仅在原厂 `2.42.118` 验证过；不同 SP5.5 批次请务必用探测脚本实机核对 `logcat` 路径，绝不凭空编造正则。

---

## 1. 与 `lx04-flash` 的分工

| 步骤 | 所在仓库 | 说明 |
| :--- | :--- | :--- |
| 设备底标确认、刷前备份、SP5.5 刷机指南、ROM 风险表、WebView 升级准备与 PhoneBox 配对 | **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** | 含 `scripts/01`–`08` 与 `docs/03-flash-sp55-guide.md`、`docs/06-webview-upgrade-prep.md`、`docs/hardware-notes.md` |
| 音箱 APK 源码构建（`device/android-webview-kiosk/`） | 本仓库 **`lx04-onebot`** | 本机 Android SDK 或 GitHub Actions 构建 Debug APK（不提交 `*.apk` 与 `gradle-wrapper.jar`） |
| 宿主机运行时、Path B 唤醒桥接、PhoneBox `laoai-orb` 页面同步、OneBot v11、TTS 与配置页 | 本仓库 **`lx04-onebot`** | 宿主机监听局域网 `:8875`（避开 PhoneBox `:8765`）；音箱 APK 主动播报接口监听 `:8876` |
| AstrBot 伴随插件 | **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)** | 安装到 AstrBot 的 `data/plugins/` 或由 `lx04-onebot` 按路径加载 |

---

## 2. 刷完 SP5.5 后面向 `lx04-onebot` 的实机核对项

在与 LX04 处于同一局域网、USB/ADB 连接稳定的宿主机上，使用 [`lx04-flash`](https://github.com/gundamff/lx04-flash) 的 `scripts/05-capture-logcat-sp55.ps1` 或本仓 `scripts/probe_sp55_official_asr.py` 采集并脱敏日志样本后，逐项核对：

- [ ] **核对多设备唤醒与仲裁日志**：区分「附近其他小爱获选（仅本机听到唤醒，应忽略）」与「本机 LX04 获选」；
- [ ] **核对 Path B 官方 ASR 最终文本路径**：确认 `MICO.cap` / `MICO.speech` 在本机 SP5.5 上正常输出，再用 `scripts/device_wake_bridge.py --asr-mode official_intercept` 联调；
- [ ] **核对分层边界与原生能力保留**：
  - 原版透传（`stock`）：不接管问答，且 **米家控制与官方闹钟完整可用**；
  - 当前主交付（**原生唤醒 + 轮次对话** / Path B + OneBot + TTS）：确认静音门控有效抑制原生抢答叠音，播报走 `STREAM_ALARM`，且空闲期不屏蔽官方闹钟与提醒；
  - 实时语音（`realtime-adapter`）与自定义 KWS（`custom_kws`）：属于未来规划，当前不做实机部署要求；
- [ ] **核对 4 寸横屏（`800×480`）显示**：主路线验证官方 PhoneBox 待机 + `custom-html-only` 表情球页（`laoai-orb`）；若暂未升级 WebView，验证老 WebView CSS 降级与过渡 Kiosk 壳（[`webview-compat.md`](webview-compat.md)）；
- [ ] **核对音箱 APK `:8876` 主动播报接口**：用 `python -m lx04_onebot.speaker_client --speaker http://<音箱局域网IP>:8876 health` 检查在线状态。

---

## 3. 临时备用验通路

若 SP5.5 上 logcat 旁路核对耗时超出预期，可临时用 [`yihong0618/xiaogpt`](https://github.com/yihong0618/xiaogpt)（免 root、走小米云接口；LX04 通常需加 `--use_command`）先跑通一次端到端发声验证，但它仅作临时备用，不是本项目主架构。
