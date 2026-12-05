# 老爱桌面 · 入口与待机说明（SP5.5）

## 产品边界（第一版）

- **不把「老爱桌面」设为系统 HOME。** 原厂 MicoLauncher 继续作为 HOME，保留底层音频与就近唤醒仲裁（与公开 Nabu LX04 文档一致）。
- **待机观感**：打开后全屏表情球/看板；对话结束后回到这里。
- **备用入口**：MAIN+LAUNCHER 图标为「老爱桌面」。MicoLauncher 精选网格不一定列出第三方应用；常见可在「英语绘本」/开发工具第三方列表找到。
- HOME activity-alias 默认 enabled=false。

## 唤醒接管（架构；第一版只做设置说明/开关）

Nabu LX04 公开路径：保留 HOME；获选后接管；READ_LOGS 等权限；ignore micolauncher PLAY_AUDIO/SYSTEM_ALERT_WINDOW；setprop persist.mi.aivs.ip 127.0.0.1；force-stop 重开；撤回按基线恢复。

本仓库第一版不在设备上执行 app-op/setprop。

## 待机与唤醒（产品口径 · WebView 138 升级后）

- **默认待机目标（阶段 A→B→C 完成后）**：官方 **PhoneBox** 卡片桌面（**最终额度卡走 PhoneBox**）。用户态安装官方 PhoneBox APK（默认实机包名 `net.oxog.phonebox.deskpanel`，部分构建为 `com.ersinkoc.phonebox`，均在设置与壳内可配置），待机态由老爱桌面壳通过用户态 `Intent`（`startPhoneBoxStandby`）拉起。
- **降级兜底**：WebView 未升至 138 或尚未安装官方 PhoneBox APK 时，自动降级为老爱桌面自带卡片待机桌面（`#standbyHome`）。
- **语音唤醒**：通过 `returnToOrb`（或 `ACTION_RETURN_TO_ORB` / 悬浮返回入口）切换到 **Aora / 黑白表情球**；对话结束后回到 PhoneBox 待机卡片（未装则回降级卡片待机）。
- **三种链路不变**：模式 1 原厂唤醒 / 模式 2 OneBot+TTS / 模式 3 实时语音。
- **红线不变**：不设默认 HOME；不装 Nabu；不改 app-op；不整仓合并 PhoneBox 源码，不提交 APK。
