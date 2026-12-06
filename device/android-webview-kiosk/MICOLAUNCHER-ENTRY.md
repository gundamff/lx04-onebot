# 老爱桌面 · 入口与待机说明（SP5.5）

## 产品边界（第一版）

- **不把「老爱桌面」设为系统 HOME。** 原厂 MicoLauncher 继续作为 HOME，保留底层音频与就近唤醒仲裁。
- **待机观感**：打开后全屏表情球/看板；对话结束后回到这里。
- **备用入口**：MAIN+LAUNCHER 图标为「老爱桌面」。MicoLauncher 精选网格不一定列出第三方应用；常见可在「英语绘本」/开发工具第三方列表找到。
- HOME activity-alias 默认 enabled=false。

## 唤醒接管（架构；第一版只做设置说明/开关）


本仓库第一版不在设备上执行 app-op/setprop。

## 待机与唤醒（产品口径 · WebView 138 升级后）

- **默认待机目标（阶段 A→B→C 完成后）**：官方 **PhoneBox** 卡片桌面（**最终额度卡走 PhoneBox**）。用户态安装官方 PhoneBox APK（默认实机包名 `net.oxog.phonebox.deskpanel`，部分构建为 `com.ersinkoc.phonebox`，均在设置与壳内可配置），待机态由老爱桌面壳通过用户态 `Intent`（`startPhoneBoxStandby`）拉起。
- **降级兜底**：WebView 未升至 138 或尚未安装官方 PhoneBox APK 时，自动降级为老爱桌面自带卡片待机桌面（`#standbyHome`）。
- **语音唤醒**：通过 `returnToOrb`（或 `ACTION_RETURN_TO_ORB` / 悬浮返回入口）切换到 **Aora / 黑白表情球**；对话结束后回到 PhoneBox 待机卡片（未装则回降级卡片待机）。
- **四轴配置口径一致**：默认交付路径为「原生唤醒 + 轮次对话 + OneBot + 主动播报 `:8876`」；兼容原版小爱透传（`stock_xiaoai`）并预留实时全双工（尚未交付）。
- **工程边界**：不设默认 HOME；不改 app-op；不整仓合并 PhoneBox 源码，不提交 APK。
