# LX04 音箱端实机适配说明（刷机流程已拆至 `lx04-flash`）

> [!CAUTION]
> **刷机、备份、ROM 风险详表、Kiosk APK 安装授权与 `logcat` 抓取脚本已全部迁至独立仓库：[https://github.com/gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)**。
>
> **硬件安全红线（任何时候不可违反 · 尚未在 LX04 实机验证）**：
> 1. 先在 `lx04-flash` 中运行 `-DryRun` 演练，并亲眼确认机身底标严格为 **`LX04`**。
> 2. **绝对禁止**用任何 LX04 固件或刷机脚本去刷家里现有的 **X08E**（或任何非 LX04 设备）。
> 3. 务必先记录固件并备份，再刷 **社区官改 SP5.5**（不等于安装或复用闭源 Nabu APK）。
> 4. `Goldloli/xiaoai-deepseek-lx04` 仅在原厂 `2.42.118` 验证过；**绝不提前编造 SP5.5 `logcat` 正则**。

---

## 1. 与 `lx04-flash` 的分工

| 步骤 | 所在仓库 | 说明 |
| :--- | :--- | :--- |
| 设备底标确认、刷前备份、SP5.5 刷机指南、ROM 风险表 | **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** | 含 `scripts/01`、`02`、`04`、`05` 与 `docs/03-flash-sp55-guide.md`、`docs/hardware-notes.md` |
| Kiosk APK 源码构建（`device/android-webview-kiosk/`） | 本仓库 **`lx04-onebot`** | 本机 Android SDK 构建 Debug APK（不提交 `*.apk` 与 `gradle-wrapper.jar`） |
| 音箱主体逻辑、Web UI (`/phonebox/orb` `/phonebox/settings` `/orb` `/settings` `/status`)、OneBot、TTS、logcat 解析器契约 | 本仓库 **`lx04-onebot`** | 刷好 SP5.5 并装上 Kiosk APK 后，使用电脑局域网 IP `:8875`（避开 PhoneBox `:8765`），推荐在 PhoneBox 注册 `http://<电脑局域网IP>:8875/phonebox/orb` 页面 |
| AstrBot 伴随插件 | **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)** | 安装到 AstrBot 的 `data/plugins/` 或由 `lx04-onebot` 按路径加载 |

---

## 2. 刷完 SP5.5 后面向 `lx04-onebot` 的实机核对项（尚未实机验证）

使用 [`lx04-flash`](https://github.com/gundamff/lx04-flash) 的 `scripts/05-capture-logcat-sp55.ps1` 采集并脱敏日志样本后，在本仓库逐项核对：

- [ ] **核对多设备唤醒与仲裁日志**：区分「附近其他小爱获选（仅本机听到唤醒，应忽略）」与「本机 LX04 获选」，避免未经核对直接沿用原厂 `2.42.118` 假设；
- [ ] **校准原厂 ASR 最终文本正则**：确认真实日志字段后填入本机未提交的 `config/config.local.toml` 中 `[device.logcat_patterns]` 的 `asr_final_regex`，并用 `WakeLogcatParser` / `AsrLogcatParser` 离线回放验证；
- [ ] **核对三种对话模式边界**：
  - 模式 1（官方原版小爱）：不接管问答，且 **米家控制完整可用**；
  - 模式 2（OneBot）：确认避免原厂云端播报与本项目 TTS 抢话时不破坏原厂 ASR；
  - 模式 3（双向实时语音）：记录 SP5.5 下的麦克风录音焦点与扬声器通道行为；
- [ ] **核对 4 寸屏（`800×480`）与老 WebView 降级**：在 LX04 上实测 `/orb`、`/settings`、`/status` 与 [`webview-compat.md`](webview-compat.md) 的降级表现、触摸、亮度与保活；
- [ ] **核对音频播报通道**：对比本机 TTS 与电脑下发音频在 LX04 扬声器上的延迟、音量与打断表现。

---

## 3. 临时备用验通路

若 SP5.5 上 Goldloli `logcat` 路径核对耗时超出预期，可临时用 [`yihong0618/xiaogpt`](https://github.com/yihong0618/xiaogpt)（免 root、走小米云接口；LX04 通常需加 `--use_command`）先跑通一次端到端发声验证，但它仅作临时备用，不是本项目主架构。
