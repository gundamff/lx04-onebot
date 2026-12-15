# 我们的实时流程 vs Nabu —— 下午实机对照（HEAD 30c7f47）

分析日期：2026-12-10。只读；材料来自 `C:\Users\zhangpeng\nabu-flow-compare\` 副本与仓库 `D:\gits\lx04-onebot-src` 源码。

---

## 1. 结论先行

**下午屏幕被「原生界面盖住」，核心差异在「屏幕层」而不是唤醒词或是否另开 `VOICE_COMMUNICATION` 麦：**

1. **盖住你眼睛的主要不是日志里闪一下的 `Sys2038:…Launcher` 悬浮窗，而是小爱随后拉起的全屏 Activity `com.xiaomi.micolauncher/.common.player.view.ScrollTextActivity`**（普通 Activity 栈顶，夺 `resumed` + 输入焦点）。两次唤醒均在 PhoneBox 在前台后数秒启动 ScrollText，焦点停留约 **7s / 3s**（见设备 logcat）。
2. **Nabu 在通话时用自家进程的全屏 `TYPE_APPLICATION_OVERLAY`（2038）盖住整屏**（标题 `"Nabu LX04 Call"`），UI 与官方 ScrollText **叠层竞争**；**我们刻意不做等价全屏 overlay**（`ConversationOverlayHelper` 为 no-op），只靠 **把 PhoneBox `MainActivity` 拉到前台** + **`PLAY_AUDIO ignore`** + **logcat 里看到 ScrollText 后再 `_dismiss_official_speech_ui`**。
3. **`_dismiss_official_speech_ui` 不能阻止 ScrollText 成为 resumed Activity**；桥也 **明文不发 `KEYCODE_BACK`**（避免误杀会话）。下午两次里，桥日志里 **第一次 ScrollText 处置比 Activity 启动晚约 18s，第二次晚约 30s**，用户所述「被原生盖住」与 **14:43:07–14:43:14、14:45:25–14:45:28** 的焦点窗口一致。
4. **音频侧**：官方 ASR 两次均识别「讲个笑话」但被桥丢弃（实时 uplink 策略）；会话均以 **`no_speech_timeout` 结束**，设备端 `realtime_speaker` 多次 **Socket 超时**，**没有豆包下行可听回复**。`PLAY_AUDIO ignore` 减轻官方播报，**不消除 ScrollText 界面**。

**一句话：** 我们和 Nabu 差在 **有没有常驻全屏 2038 遮罩顶在最上**；我们用的是 **可被 ScrollText Activity 压过去的 PhoneBox 前台策略 + 滞后 logcat dismiss**，所以下午看到的是 **小爱官方滚动/卡片 UI 盖住 PhoneBox**，而不是 Nabu 那种 **自家 overlay 盖住原生**。

---

## 2. 下午两次唤醒 —— 合并时间线

**时钟对齐：** 设备 logcat 为 `12-10 HH:MM:SS.mmm`（音箱本地，与桥 `[HH:MM:SS]` 同为东八区现场采集）。唤醒点偏差约 **0–1s**（例：设备 14:42:57.988 焦点到 `Sys2038` Launcher，桥 14:42:58 `arbitration WON`），视为 **同一日钟，无系统性时区偏移**。

**说明：** 存档 `logcat-1447-screen.utf8.log` 以 `WindowManager` / `ActivityManager` 为主，**不含**桥消费的 `MICO.speech`/`MICO.cap` 行；下列「桥」列以 `bridge-30c7f47-20261210-124614.out.log` 为准。

### 第一次唤醒（epoch 36）

| 时间（设备） | 来源 | 行号 | 事件 |
|-------------|------|------|------|
| 14:42:57.988 | logcat | 106 | 焦点 PhoneBox → `Sys2038:com.xiaomi.micolauncher/…/Launcher`（`addWindow`） |
| 14:42:58.205 | logcat | 113–116 | 焦点回到 PhoneBox `MainActivity`（约 0.22s） |
| 14:42:58 | bridge | 154 | `arbitration WON -> orb (epoch=36 … wake_ack=allow_short)` |
| 14:42:58 | bridge | 155 | `phonebox goto ok page=laoai-dsh-pet` |
| 14:42:59 | bridge | 160–163 | `call_route` 1.6s 后放行；`realtime session handoff active (epoch=36)` |
| 14:43:00 | bridge | 167–169 | wake-ack 1.5s 结束 → `PLAY_AUDIO ignore`；`call_route allowed=True` |
| 14:43:06.361 | logcat | 141 | **START `ScrollTextActivity`** uid 10033 |
| 14:43:07.145 | logcat | 162–163 | ScrollText **获焦**（Gaining focus） |
| 14:43:14.016 | logcat | 191 | `AutofillManagerService: onBackKeyPressed()` |
| 14:43:14.207 | logcat | 197–198 | 焦点回 PhoneBox |
| 14:43:22 | bridge | 172–188 | `native_tts_wakeup_ack`；设备 `AudioRecord` VOICE_COMMUNICATION 打开 |
| 14:43:23 | bridge | 192–194 | 官方 ASR final **ignored**：讲个笑话（mico_cap / mico_speech） |
| 14:43:24 | bridge | 195 | **`native ScrollText during our TTS -> dismiss UI without master_mute`** |
| 14:43:25.730 | logcat | 226 | `am start … phonebox…/MainActivity` from uid 0（与 dismiss 一致） |
| 14:44:57 | bridge | 377 | `realtime session ended (no_speech_timeout) -> hangup_to_standby` |

**ScrollText 时延：** 设备 START **14:43:06.361** → 桥首次 ScrollText 处置 **14:43:24** ≈ **+17.6s**（且发生在用户 **14:43:14** 已 back 回 PhoneBox 之后）。

### 第二次唤醒（epoch 37→38，连触）

| 时间（设备） | 来源 | 行号 | 事件 |
|-------------|------|------|------|
| 14:45:11.287 | logcat | 309–312 | `Sys2038` Launcher 抢焦点（第二次唤醒前奏） |
| 14:45:11.474 | logcat | 316–319 | 焦点回 PhoneBox |
| 14:45:12 | bridge | 390–391 | `arbitration WON (epoch=37)` + phonebox goto |
| 14:45:18.312 | logcat | 353–356 | 又一次 `Sys2038` Launcher 抢焦点 |
| 14:45:18.493 | logcat | 360–363 | 焦点回 PhoneBox |
| 14:45:32 | bridge | 423–424 | **epoch=38**（距 37 仅 20s，第二次 arb） |
| 14:45:24.651 | logcat | 370 | **START ScrollTextActivity**（与 epoch 38 交错） |
| 14:45:25.594 | logcat | 407 | ScrollText 获焦 |
| 14:45:28.417 | logcat | 419 | `onBackKeyPressed()` |
| 14:45:28.580 | logcat | 425–426 | 焦点回 PhoneBox |
| 14:45:53–54 | bridge | 450–453 | 官方 ASR ignored；**`native ScrollText during realtime -> park call_route … (epoch=38)`** |
| 14:46:29 | bridge | 587 | `no_speech_timeout` 挂断 |

**ScrollText 时延：** START **14:45:24.651** → 桥处置 **14:45:54** ≈ **+29.3s**（焦点覆盖 **14:45:25–14:45:28** 与用户观感一致）。

### `onBackKeyPressed` 是谁触发？

| 证据 | 分级 |
|------|------|
| logcat 仅 `AutofillManagerService.onBackKeyPressed()`，前有 `MiPointerEventListener`（14:45:28.252） | **日志事实** |
| `device_wake_bridge.py` 注释：**不发送 `KEYCODE_BACK`**（约 1816 行）；测试亦断言无 `KEYCODE_BACK` adb | **代码证实** |
| 桥在 14:43:25 / 14:45:54 才 `phonebox`/`dismiss`，均 **晚于** 14:43:14 / 14:45:28 的焦点恢复 | **日志事实** |

**推断（中等把握）：** 14:43:14 / 14:45:28 的返回是 **本机物理返回/手势或系统处理**，不是桥的 inject back；桥的 dismiss 是 **另一条滞后链路**。

### `Sys2038: micolauncher/Launcher` 与 Nabu 2038 的关系

| 项 | 进程/标题 | 分级 |
|----|-----------|------|
| 日志 `Sys2038:com.xiaomi.micolauncher/…/Launcher` | 小爱 Launcher 进程的 **2038 悬浮窗**，闪抢焦点约 0.2s | **日志证实** |
| Nabu `WindowManager.LayoutParams(…, 2038, …)`，`setTitle("Nabu LX04 Call")` | `dev.herald.lx04` 自家全屏 overlay（`br0.java` 187–192，`lq0.java` 247–252） | **反编译证实** |
| 我们将 `micolauncher` 的 `SYSTEM_ALERT_WINDOW` 设为 **ignore**（`_base_takeover_ops_cmd`） | 旨在削弱小爱悬浮窗；**日志仍见 micolauncher addWindow 2038** | **代码 + 日志** |

**推断：** `appops ignore` **未消掉** 下午日志里的 `Sys2038` Launcher 闪窗；但真正 **盖住 PhoneBox 数秒** 的是 **ScrollText Activity**，不是这层短 overlay。

---

## 3. 端到端流程对照表

| 阶段 | Nabu（共存 / 接管） | 我们（Path B + realtime handoff，30c7f47） |
|------|---------------------|---------------------------------------------|
| **唤醒** | 共存：sherpa「你好问问」+ 自开源 6；接管：logcat `VpmService`/`TtsCard`（`pq0.java`） | 官方「小爱同学」；桥读 logcat `arbitration WON` → `on_arbitration_won` |
| **抢 UI / 前台** | 有 overlay 权限则 **全屏 2038** `"Nabu LX04 Call"`；否则 `CallActivity` | PhoneBox `goto laoai-dsh-pet` + `am start` PhoneBox；**无**全屏 SAW WebView |
| **压制小爱悬浮窗** | Nabu overlay **Z 序在上**（自有 2038） | `SYSTEM_ALERT_WINDOW ignore`（micolauncher）；**不保证**不闪 2038 Launcher |
| **压制官方语音 UI** | 同一全屏 overlay 挡视线 + 通话态 | 等 logcat 匹配 `ScrollTextActivity` / `Speak` → `_dismiss_official_speech_ui`；**不发 BACK** |
| **官方 ScrollText** | 理论上被 Nabu 2038 **盖住**（仍会启动，用户看 Nabu 层） | Activity **resumed + 焦点**；PhoneBox **被压到后台**直至 back 或 dismiss |
| **上行音频** | 豆包档 `new AudioRecord(7)` + `MODE_IN_COMMUNICATION`（见 `nabu-audio-chain.md`） | 同样 `VOICE_COMMUNICATION`；另加 **`call_route` 闸门**（wake_ack 1.6s 放行） |
| **官方 ASR** | 接管版不依赖官方 final 进豆包（读唤醒日志） | 识别到文本但 **`official ASR final ignored`**（连续麦为 uplink） |
| **下行播放** | `AudioTrack` 24k 或 WebRTC | HTTP pull `realtime_speaker`；下午 **timeout / 无有效豆包音频** |
| **官方播报抑制** | 通话态 + 自家播放 | `PLAY_AUDIO ignore`、`master_mute`（wake_ack 后）、`LocalAudioGate` |
| **会话结束** | APK 内状态机 | `no_speech_timeout` → `hangup_to_standby`（14:44:57 / 14:46:29） |

---

## 4. Mermaid 流程图（两边对照）

```mermaid
flowchart TB
  subgraph Nabu["Nabu（豆包实时）"]
    NW["唤醒: 你好问问 / logcat 小爱"]
    NO["全屏 2038 overlay<br/>title: Nabu LX04 Call<br/>br0/lq0 ~190行"]
    NA["AudioRecord(7)<br/>MODE_IN_COMMUNICATION"]
    ND["AudioTrack 24k 下行"]
    NX["结束: APK 状态机"]
    NW --> NO
    NO --> NA
    NA --> ND
    ND --> NX
  end

  subgraph Ours["我们 Path B + handoff"]
    OW["唤醒: 小爱 arbitration WON<br/>device_wake_bridge.py:3159"]
    OP["PhoneBox goto + MainActivity 前台<br/>无 ConversationOverlay"]
    OA["VOICE_COMMUNICATION + call_route 闸<br/>wake_ack 1.6s"]
    OS["PLAY_AUDIO ignore / mute"]
    OD["HTTP realtime_speaker"]
    OX["no_speech_timeout 挂断"]
    OW --> OP
    OP --> OA
    OA --> OS
    OS --> OD
    OD --> OX
  end

  subgraph Native["小爱原生（两次下午均插入）"]
    NS["MiVpm + 云 NLP"]
    ST["ScrollTextActivity<br/>全屏 Activity 夺焦点"]
    S8["Sys2038 Launcher 闪窗<br/>~0.2s"]
    NS --> S8
    NS --> ST
  end

  ST -.->|"盖住 PhoneBox<br/>14:43:07 / 14:45:25"| OP
  NO -.->|"视觉上挡住原生 ScrollText"| ST
  ST -.->|"logcat 触发 dismiss<br/>滞后 17~30s"| OP
```

---

## 5. 关键差异列表

1. **UI 哲学：** Nabu = **第三方全屏 2038**；我们 = **PhoneBox Activity 前台**， deliberately **无** overlay（`ConversationOverlayHelper.java` 6–15 行）。
2. **对 ScrollText：** Nabu **叠层遮挡**；我们 **Activity 栈竞争** + **事后** `am start` PhoneBox（`1568–1580`、`1007–1012` 行），**无法预防** resumed。
3. **触控返回：** 桥 **禁止** `KEYCODE_BACK`（`1816` 行）；Nabu 不依赖小米 ScrollText 卡片逻辑。
4. **检测滞后：** ScrollText 处置日志比 Activity START **晚 17s / 29s**；用户在被盖住窗口内 **未必** 见到桥的 dismiss。
5. **2038 同名不同物：** 日志 `Sys2038:micolauncher/Launcher` ≠ Nabu `"Nabu LX04 Call"`（不同包名、不同策略）。
6. **ASR 策略：** 我们 **丢弃** 官方 final（实时 uplink）；下午 **无豆包语音回复**，仅官方 UI（ScrollText）+ 静音/抑制播报。
7. **音频上行：** 与 Nabu 豆包档同为 **自开源 7**；我们多 **`call_route` 定时闸门**（`wake_ack` / `native_tts_wakeup_ack` / ScrollText 时 `park call_route`）。
8. **epoch 38：** 14:45:32 二次 `arbitration WON` 与 ScrollText 时间交叠，状态机更乱，第二次 dismiss 更晚。

---

## 6. 证据分级汇总

| 结论 | 等级 | 依据 |
|------|------|------|
| ScrollText 夺焦点盖住 PhoneBox | **证实** | `logcat-1447-screen.utf8.log` 141–163、370–407 |
| 桥 epoch 36/37/38 与 wake_ack、handoff | **证实** | `bridge-…out.log` 154–195、390–453 |
| 官方 ASR「讲个笑话」被 ignore | **证实** | bridge 192–194、450–452 |
| 会话 no_speech_timeout、无豆包下行 | **证实** | bridge 377、587；speaker SocketTimeout 198+ |
| Nabu 全屏 2038 overlay | **证实** | `br0.java` 187–192、`lq0.java` 247–252 |
| 我们无等价 overlay | **证实** | `ConversationOverlayHelper.java` 全文 |
| dismiss 实现为 PhoneBox 前台 | **证实** | `device_wake_bridge.py` 1568–1580、1007–1012 |
| 不发 KEYCODE_BACK | **证实** | `device_wake_bridge.py` 1814–1816 |
| onBackKeyPressed 来自用户/系统而非桥 | **强推断** | logcat 191、419 + 代码无 BACK + 时序 |
| Nabu overlay 能挡住 ScrollText 用户观感 | **推断** | 架构对比；**无当天下午 Nabu 同机 log** |
| 桥 ScrollText 检测相对 START 滞后原因 | **部分推断** | 时延实测 + 存档 logcat 标签不全；可能含 logcat 背压 / 分支 `our_tts_playing` |

---

## 7. 源码与日志索引

- 桥：`scripts/device_wake_bridge.py` — `1104–1110`（takeover ops）、`1568–1584`（dismiss）、`1811–1826`（handoff 说明）、`2009–2044`（native 时 park route）、`3159–3233`（arb won）、`4415–4508`（ScrollText/Speak）
- 设备 APK：`device/android-webview-kiosk/.../ConversationOverlayHelper.java`
- Nabu：`C:\Users\zhangpeng\nabu-flow-compare\nabu-apk\decompiled-coexist\sources\defpackage\br0.java`；`decompiled-takeover\...\lq0.java`
- 音频链笔记：`C:\Users\zhangpeng\nabu-flow-compare\docs\nabu-audio-chain.md`
- 日志：`logcat-1447-screen.utf8.log`、`bridge-30c7f47-20261210-124614.out.log`

---

*报告生成：只读分析任务，未改业务代码、未提交。*

---

## 8. 补充核对（执行侧复核 Cursor 报告后追加）

### 8.1 日志副本
本目录下三份日志与家里 X1 原件 SHA256 一致：
- `logcat-1447-screen.log` E00F7AAA…07E
- `logcat-1447-screen.utf8.log` 6C72F3DD…DAD0
- `bridge-30c7f47-20261210-124614.out.log` AA1654CC…496D

注意：这份 logcat 是 `adb logcat -d` 按缓冲区依次导出的（第 1 行 `beginning of crash`、第 5 行 `beginning of system`、第 545 行 `beginning of main`）。system 缓冲区覆盖 14:42–14:46 两次唤醒（窗口/Activity 事件都在这里）；main 缓冲区只从 14:46:32 开始，所以**这份 logcat 里没有两次唤醒期间的应用层日志**（MICO.speech / 官方 ASR 文本等）。应用层事件只能看桥日志里转发的 `device speech:` 行。

### 8.2 第二次唤醒：ScrollText 出现在 epoch 37 会话里，桥处理时已经是 epoch 38
按设备时间排序（第 2 节表格把桥 14:45:32 epoch=38 排在了设备 14:45:24 ScrollText 前面，容易误读）：

| 设备时间 | 来源 | 事件 |
|---|---|---|
| 14:45:11.29 | logcat | Sys2038 micolauncher/Launcher 抢焦点，约 0.2s 回 PhoneBox |
| 14:45:12 | bridge 390 | arbitration WON epoch=37 |
| 14:45:18.31 | logcat | 又一次 Sys2038 micolauncher/Launcher 抢焦点，约 0.2s 回 PhoneBox |
| 14:45:24.651 | logcat 370 | START ScrollTextActivity |
| 14:45:25.594 | logcat 407 | ScrollText 获焦 |
| 14:45:28.417 | logcat 419 | onBackKeyPressed |
| 14:45:28.580 | logcat 426 | 焦点回 PhoneBox |
| 14:45:32 | bridge 423 | arbitration WON epoch=38（再次唤醒） |
| 14:45:53–54 | bridge 450–453 | 官方 ASR「讲个笑话」ignored；`native ScrollText during realtime -> park call_route + suppress playback (epoch=38)` |
| 14:45:55.242 | logcat 494 | START PhoneBox MainActivity（uid 0） |

也就是说：第二次 ScrollText 是在 epoch 37 会话中弹出来的；等桥日志处理到这条 ScrollText 时（桥 14:45:54），会话已经因为 14:45:32 的再次唤醒变成 epoch 38，桥对 epoch 38 执行了 `park call_route`。**推断**：这次 ScrollText 处置不仅晚，而且作用到了新的 epoch 上。桥为什么晚 18s / 30s，日志里没有直接证据（可能是桥读 adb logcat 的处理积压，也可能是桥侧时钟），标为**未证实**。

### 8.3 屏幕回到 PhoneBox 是在 onBackKeyPressed 之后
两次都是：`onBackKeyPressed()` 之后约 0.1–0.2s，焦点从 ScrollText 回到 PhoneBox（14:43:14.016 → 14:43:14.207；14:45:28.417 → 14:45:28.580）。桥代码注释 `device_wake_bridge.py` 1816 行写明「KEYCODE_BACK is not sent」。设备上桥发起的 PhoneBox 拉起表现为 `START … phonebox… from uid 0`，第一次是 14:43:25.730，第二次是 14:45:32.841 / 14:45:55.242，都晚于焦点恢复。**推断（中等把握）**：返回是现场有人按了屏幕/返回，或 ScrollText 自己退出；不是桥做的。无法从日志确定是谁。

### 8.4 Nabu 的 2038 overlay 是什么
- 共存版 `br0.java` 187–192：拿到音频焦点后（170 行 `requestAudioFocus`，176 行「正在连接实时语音」），若 `Settings.canDrawOverlays`，`kb0.n()` 构造一个 LinearLayout，背景色 `-15460576` = `0xFF141720`，**alpha=0xFF 不透明**，里面是龙珠/唤醒球动画和两行字幕 TextView；`new WindowManager.LayoutParams(-1, -1, 2038, 2622856, -1)`，标题 `"Nabu LX04 Call"`，`addView`。
- flags `2622856 = 0x280588`，含 `FLAG_NOT_FOCUSABLE(0x8)`、`FLAG_KEEP_SCREEN_ON(0x80)`、`FLAG_LAYOUT_IN_SCREEN(0x100)`、`FLAG_FULLSCREEN(0x400)` 等。
- 没有悬浮窗权限时走 233–234 行 `startActivity(CallActivity)`。
- 通话结束时移除：286、305、824 行 `removeViewImmediate`。
- 接管版 `lq0.java` 247–252 同样的 2038 `"Nabu LX04 Call"` overlay。
- 结论：Nabu 的通话界面是**自己进程加的一个全屏、不透明、不抢焦点的系统悬浮窗（类型 2038 = TYPE_APPLICATION_OVERLAY）**，与 Activity 栈无关，所以底下原生再启动什么 Activity，屏幕上看到的仍是 Nabu 这一层（**推断**：Android 中 TYPE_APPLICATION_OVERLAY 位于普通应用 Activity 窗口之上；没有 Nabu 在这台音箱上的现场日志证明）。

### 8.5 我们这边的悬浮窗
- `device/android-webview-kiosk/app/.../ConversationOverlayHelper.java` 6–15 行：明确写「有意不加第二个全屏 SYSTEM_ALERT_WINDOW WebView」，Mode-2 靠把 MainActivity 拉到前台 + MicoLauncher PLAY_AUDIO / SYSTEM_ALERT_WINDOW ignore。
- 唯一的 overlay 是 `reopen/.../ReopenWatchdogService.java` 379–395 行的「打开老爱桌面」返回小气泡（WRAP_CONTENT，右下角），不是全屏遮罩。
- 桥 `_base_takeover_ops_cmd`（1104–1110 行）把 micolauncher 的 `SYSTEM_ALERT_WINDOW` 设为 ignore，针对的是**小爱自己的悬浮窗**；但 ScrollTextActivity 是 **Activity**，appops 管不到它。日志里 `AppOps … com.xiaomi.micolauncher code 24`（SYSTEM_ALERT_WINDOW）在 14:42:58.277、14:45:11.585、14:45:18.665 出现，紧跟 Sys2038 Launcher 闪窗之后。

### 8.6 左右对照流程图（补充）

```mermaid
flowchart LR
  subgraph NABU["Nabu（共存版 / 接管版）"]
    direction TB
    N1["唤醒<br/>共存版: 自家 sherpa 听「你好问问」<br/>接管版: 读 logcat VpmService/TtsCard"]
    N2["拿到音频焦点<br/>br0.java:170"]
    N3["加全屏不透明 2038 overlay<br/>「Nabu LX04 Call」<br/>br0.java:187-192 / lq0.java:247-252<br/>★ 盖住原生界面的位置"]
    N4["上行: 自家 new AudioRecord<br/>VOICE_COMMUNICATION(7)<br/>MODE_IN_COMMUNICATION"]
    N5["下行: 豆包音频 → AudioTrack"]
    N6["结束: removeViewImmediate 移除 overlay<br/>br0.java:286/824"]
    N1 --> N2 --> N3 --> N4 --> N5 --> N6
  end

  subgraph OURS["我们（桥 + PhoneBox，30c7f47）"]
    direction TB
    O1["唤醒: 官方「小爱同学」<br/>桥读 logcat arbitration WON<br/>14:42:58 / 14:45:12 / 14:45:32"]
    O2["phonebox goto laoai-dsh-pet<br/>+ am start PhoneBox（Activity 前台）<br/>无全屏 overlay"]
    O3["上行: 另开 VOICE_COMMUNICATION(7)<br/>+ 桥 call_route 闸门<br/>wake_ack=allow_short 约 1.6s"]
    O4["官方 ASR「讲个笑话」<br/>→ ignored（只认连续麦）"]
    O5["下行: realtime_speaker HTTP 拉流<br/>下午多次 SocketTimeout，无豆包回复"]
    O6["桥看到 ScrollText 日志后<br/>_dismiss_official_speech_ui<br/>★ 比设备上 ScrollText 启动晚 18s / 30s"]
    O7["no_speech_timeout → hangup_to_standby"]
    O1 --> O2 --> O3 --> O4 --> O5 --> O6 --> O7
  end

  subgraph NATIVE["小爱原生界面（下午两次都出现）"]
    direction TB
    S1["Sys2038 micolauncher/Launcher 闪窗<br/>约 0.2s（唤醒瞬间）"]
    S2["ScrollTextActivity 启动（Activity）<br/>14:43:06.36 / 14:45:24.65<br/>获焦 14:43:07.15 / 14:45:25.59"]
    S3["onBackKeyPressed<br/>14:43:14.02 / 14:45:28.42<br/>→ 焦点回 PhoneBox"]
    S1 --> S2 --> S3
  end

  S2 ==>|"★ 插入点：以 Activity 压到 PhoneBox 之上<br/>盖住约 7s / 3s"| O2
  N3 -.->|"Nabu 的 overlay 在 Activity 之上<br/>原生 ScrollText 即使启动也被遮住（推断）"| S2
```