# 老爱桌面 · 入口与待机说明（SP5.5）

## 产品边界（第一版）

- **不把「老爱桌面」设为系统 HOME。** 原厂 MicoLauncher 继续作为 HOME，保留底层音频与就近唤醒仲裁（与公开 Nabu LX04 文档一致）。
- **待机观感**：打开后全屏表情球/看板；对话结束后回到这里。
- **备用入口**：MAIN+LAUNCHER 图标为「老爱桌面」。MicoLauncher 精选网格不一定列出第三方应用；常见可在「英语绘本」/开发工具第三方列表找到。
- HOME activity-alias 默认 enabled=false。

## 唤醒接管（架构；第一版只做设置说明/开关）

Nabu LX04 公开路径：保留 HOME；获选后接管；READ_LOGS 等权限；ignore micolauncher PLAY_AUDIO/SYSTEM_ALERT_WINDOW；setprop persist.mi.aivs.ip 127.0.0.1；force-stop 重开；撤回按基线恢复。

本仓库第一版不在设备上执行 app-op/setprop。

## 待机与唤醒（产品口径）

- 默认待机：PhoneBox 风格**卡片桌面**（非整页表情球/整页看板）。
- 语音唤醒（及本版「语音唤醒预览」按钮）：切换到 Aora Bot 表情球；结束后回卡片待机。
- 三种链路不变：模式1原厂唤醒 / 模式2 OneBot+TTS / 模式3实时语音。
