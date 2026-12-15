# Nabu LX04 实时拾音链路（只读反编译）

日期：2026-12-09。只看两个 APK 的拾音链路。没有改本仓库业务代码，没有提交，没有推送，没有安装到音箱，没有改 HOME。

## 材料

- 共存版：`_runtime-logs/nabu-apk/Nabu-LX04-coexist.apk`（约 21 MB）
- 接管版：`_runtime-logs/nabu-apk/Nabu-LX04.apk`（约 9 MB）
- jadx 1.5.1，Java 为 `D:\.jdks\corretto-18.0.2`
- Java 输出：`decompiled-coexist`、`decompiled-takeover`
- jadx 结束时分别报 18 和 14 个类失败。`r90` 的 Java（`decompiled-coexist/sources/defpackage/r90.java`）标了 “Code decompiled incorrectly”，下面关于这两只 `AudioRecord` 的顺序以 smali 为准：`smali-coexist/r90.smali`。WebRTC 是否再开录音，以 `smali-coexist/org/webrtc/audio/WebRtcAudioRecord.smali`、`JavaAudioDeviceModule.smali`、`d.smali` 为准。

两个包都只有 `classes.dex` 和 `armeabi-v7a`。对 so 做了 ASCII 扫描：没有 `mivpm`、`MiVpm`、`VpmService`、`/dev/snd`、`ashmem`、`pcmC`。`libjingle_peerconnection_so.so` 里有 `AudioRecord` 字样，这是 WebRTC 回调 Java 录音，不是另一套采集器。

Android 常量（构造参数对得上，不是从文档猜的）：

| 数值 | 含义 |
|---|---|
| 6 | `MediaRecorder.AudioSource.VOICE_RECOGNITION` |
| 7 | `MediaRecorder.AudioSource.VOICE_COMMUNICATION` |
| 12 | `AudioFormat.CHANNEL_IN_STEREO` |
| 16 | `AudioFormat.CHANNEL_IN_MONO` |
| 2 | `ENCODING_PCM_16BIT` |
| 16000 | 采样率（smali 里是 `0x3e80`） |
| AudioManager 模式 3 | `MODE_IN_COMMUNICATION` |

全包 `new AudioRecord(` 只有下面这些位置。没有第三种源。

## 直接回答

1. 共存版的「复用唤醒麦克风会话」不是去读小米 MiVpm 已经打开的那一路。待机录音是 Nabu 自己 `new` 出来的 `AudioRecord(VOICE_RECOGNITION, 16 kHz, 立体声)`，送给本进程里的 sherpa-onnx `KeywordSpotter`，词是「你好问问」。命中后这只对象被 `stop()` 再 `release()`。上行用的是随后新开的另一只 `AudioRecord(VOICE_COMMUNICATION, 16 kHz, 单声道)`。代码里真正复用的，是这只通话源对象：存进 `r90.d`，豆包直接 `read` 它，WebRTC 被关掉自建录音后也 `read` 它。
2. 接管版不录音等唤醒。它读的是 `logcat` 里 `VpmService` / `MICO.speech` 的文本。看到小爱唤醒行之后，豆包档自己 `new AudioRecord(VOICE_COMMUNICATION, 16 kHz, 单声道)`。这就是「通话录音源」，是 Nabu 进程里的新对象，不是 MiVpm 的 session。
3. 没有跨进程共享 PCM、没有 ashmem、没有读 `/dev/snd`、没有 `AudioPlaybackCapture`。原生库只有 WebRTC（`libjingle_peerconnection_so.so`）和共存版多出来的 `libsherpa-onnx-jni.so`。PCM 都是 Java 先从自己的 `AudioRecord` 读出来，再交给 JNI。
4. 和当前 `WakeSpeechHelper.startRealtimeMicUplink` 的差别：我们和 Nabu 豆包档一样，都是另开一只 `VOICE_COMMUNICATION`。Nabu 也没有接上 MiVpm 那路（源 6、3 声道、MiVpm 的 session）。共存版多做的一步是它自己先占着一只源 6 做唤醒，命中后拆掉，再把唯一剩下的源 7 交给上行，并禁止 WebRTC 再 `new` 一只。

## 1. 共存版

包内多了 `lib/armeabi-v7a/libsherpa-onnx-jni.so` 和 `assets/wake-kws/`（`encoder.int8.onnx`、`decoder.onnx`、`joiner.int8.onnx`、`tokens.txt`、`keywords.txt`）。`keywords.txt` 全文是：

```
n ǐ h ǎo w è n w è n @你好问问
```

没有小爱唤醒模型，Java 里也没有 `VpmService`、`MiVpm`、`logcat`。

### 待机：自己的源 6

类 `r90`（`smali-coexist/r90.smali`）。

构造函数用 assets 建 `KeywordSpotter`，模型路径就是上面的 `wake-kws/*`。

方法 `b`：

- `new AudioRecord(6, 16000, 12, 2, 16384)`
- `startRecording()`。录音状态不是 3 则抛 `"Microphone busy"`
- 循环 `read(short[640], 0, 640, READ_BLOCKING)`。640 个 short、立体声，是 320 帧，16 kHz 下 20 ms
- 左右声道合成单声道：`(s[2i] + s[2i+1]) / 65536.0f`
- `OnlineStream.acceptWaveform(float[], 16000)`，`KeywordSpotter.decode`
- `getKeyword()` 与字面量 `"你好问问"` 相等才算唤醒
- 命中后：`OnlineStream.release()`；若仍在录则 `AudioRecord.stop()`；然后无条件 `AudioRecord.release()`；返回
- 这只 `AudioRecord` 是方法局部变量，没有写入 `r90.d`

所以待机时录音的是 Nabu 进程里这一只源 6。它不是 MiVpm 的对象，也没有读取别人的 `audioSessionId`。

`SpeakerService` 在这条循环外面打日志 `"你好问问：本地唤醒"`（`decompiled-coexist/.../SpeakerService.java`），失败时是 `"麦克风暂不可用，等待本地唤醒"` / `"KWS capture unavailable"`。前台通知文案是 `"正在准备本地唤醒"`、`"等待「你好问问」"`。

### 唤醒之后：停掉源 6，新开源 7

方法 `c`（同一份 smali，控制流是直的）：

1. 调用 `b`，直到唤醒返回。此时源 6 已经 `stop` + `release`。
2. 读字段 `r90.d`。
3. 若 `d == null`：`new AudioRecord(7, 16000, 16, 2, 8192)`。`getState()==1` 就写入 `r90.d` 并返回这只对象；否则 `release` 并抛 `"Call microphone unavailable"`。
4. 若 `d != null`：直接返回 `d`，不再 `new`。

第 4 步是对象复用，复用的是上次留下的通话源，不是刚才那只唤醒录音。唤醒录音在 `b` 返回前已经释放，不可能是同一个对象。

`SpeakerService` 把 `c` 的返回值交给后续通话（`n4` 分支 20 → `q8` 分支 12 → `br0`）。`br0` 看偏好 `doubao`：

### 豆包档：读这只源 7，不再 new

`br0` 在 `doubao==true` 时调用 `rl.c(kl, audioRecord, ...)`。`rl` 把这只对象传给 `ql`。`ql` 里没有 `new AudioRecord`。

`ql`（`decompiled-coexist/.../ql.java`）：

- `AudioManager.setMode(3)`（通话模式）
- 检查这只对象已初始化且 `getSampleRate()==16000`，然后 `startRecording()`
- 状态文案 `"豆包实时语音已连接"`
- 下行是另一只 `AudioTrack(24000, 单声道, PCM16)`，只播放，不采集

`ll`（`decompiled-coexist/.../ll.java`）读的就是这只 `AudioRecord`：每次凑满 `byte[640]`（单声道 PCM16，20 ms），Base64 后写成

`{"type":"input_audio_buffer.append","audio":"..."}`。

队列超过 131072 字节则抛 `"实时音频上行阻塞"`。

### 标准档：同一只源 7 塞进 WebRTC，并禁止 WebRTC 再开一只

`doubao==false` 时 `br0` 把同一只 `AudioRecord` 交给 `qq0`（字段 `E`）。`qq0` 执行 `new w1(context, audioRecord)`。`w1` 的字段 `a` 就是这只对象，构造函数不再录音。

`v1`（`decompiled-coexist/.../v1.java`）建通话时：

- `AudioManager.setMode(3)`
- `JavaAudioDeviceModule` 构建器：`g=false`、`h=false`。对应日志是关掉硬件 AEC、关掉硬件 NS，改走 WebRTC 软件处理
- 因为 `w1.a != null`：把输入采样率改成这只 `AudioRecord` 的采样率，并设置 `r1(w1, audioRecord)`
- 调用 `JavaAudioDeviceModule.c()`。smali 写明：打日志 `"setUseAudioRecord(false)"`，然后 `WebRtcAudioRecord.k = false`
- 对这只已有对象 `startRecording()`。状态不是 3 则抛 `"Call microphone unavailable"`
- `MediaConstraints` 加上 `googEchoCancellation`、`googNoiseSuppression`、`googAutoGainControl`、`googHighpassFilter`

`WebRtcAudioRecord` 构造时把默认源写成 7，但 `e()` 里只有 `k==true` 才调用 `d()`。`d()` 才是 `AudioRecord.Builder.setAudioSource(...)` 自建录音的地方。`k==false` 时这条不走。

采集线程 `org.webrtc.audio.d`：若 `WebRtcAudioRecord.t`（就是上面的 `r1`）非空，对 `r1.b` 做 `AudioRecord.read(ByteBuffer, ...)`，再 `nativeDataIsRecorded`。字节来自 Nabu 已经打开的那只源 7，不是 WebRTC 再 new 的一只。

这就是包里能对上「标准档使用 WebRTC 软件回声消除」的实现：硬件 AEC/NS 关掉，四个 `goog*` 约束打开，PCM 来自外面传进来的那只录音。

## 2. 接管版

没有 `libsherpa-onnx-jni.so`，没有 `assets/wake-kws/`。只有 `libjingle_peerconnection_so.so`。

### 唤醒：读 logcat 文本，不读 PCM

`SpeakerService` 前台文案是 `"正在连接小爱唤醒"`，失败文案是 `"需要本机原生唤醒事件读取权限"`。

`pq0`（`decompiled-takeover/.../pq0.java`）起进程：

`logcat -b main -v raw -T <当前时间> VpmService:I MICO.speech:D *:S`

同一轮读行里：

- 行等于 `notify, from(1)=MDSPPECH, msg(0)=WAKEUP_NORMAL`：记下 `elapsedRealtime`
- 之后 0 到 2000 ms 内，行包含 `[TtsCard]: onWakeup, isVoiceWakeup=true, mute=false`：启动 `oq0`
- 行等于 `notify, from(0)=VPM, msg(0)=WAKEUP_NORMAL`，或 `notify, from(1)=MDSPPECH, msg(19)=WAKEUP_CANCEL`，或包含 `postEventFromNative.msg=5009`：退出这次读取

`oq0` 打日志 `"原生唤醒"`，距上次不足 1800 ms 则丢掉。服务已启用才启动 `lq0`。

这里没有任何 `AudioRecord.read`。MiVpm / 小爱只被当成日志源。

### 豆包档：自己新开源 7

`lq0` 在 `doubao==true` 时走到 `fl` → `el`。`el`（`decompiled-takeover/.../el.java`）两处构造相同：

`new AudioRecord(7, 16000, 16, 2, max(3200, AudioRecord.getMinBufferSize(16000, 16, 2)))`

然后：

- `AudioManager.setMode(3)`
- 若 `AcousticEchoCanceler.isAvailable()`，对这只新对象的 `getAudioSessionId()` 做 `AcousticEchoCanceler.create`，并 `setEnabled(true)`。这是挂在 Nabu 自己这次 session 上的效果，不是 MiVpm 的 session
- 上行同样是 640 字节一块，Base64，`input_audio_buffer.append`（`zk.java`）

所以豆包档的「通话录音源」就是这只新的 `VOICE_COMMUNICATION`。是它自己开的。

### 标准档：WebRTC 自己再开一只源 7

`doubao==false` 时 `lq0` 进 `eq0`，`new v1(context)`。接管版的 `v1` 没有 `AudioRecord` 字段。

`u1` 建 `JavaAudioDeviceModule` 时把硬件 AEC、硬件 NS 都设成 false，并加上同样的四个 `goog*` 约束。它没有调用 `setUseAudioRecord(false)`。

`WebRtcAudioRecord` 构造仍是源字节 `7`，`k` 默认 `true`。`k==true` 才会走自建 `AudioRecord`。接管版标准档的上行是 WebRTC 内部这只新的源 7，加上软件回声消除。也不是 MiVpm 的缓冲。

## 3. 共享缓冲、回环、跨进程

查过两侧 Java，以及上面的 so 字符串：

| 做法 | 结果 |
|---|---|
| 共享一块给别的进程读的 PCM | 没找到。`MemoryFile`、ashmem、`/dev/snd`、`pcmC` 都没有 |
| 回环设备 | `new AudioRecord` 没有用 `REMOTE_SUBMIX`。`TYPE_REMOTE_SUBMIX` 只出现在 WebRTC 设备类型名字里 |
| 从 MiVpm 拿已打开的 session | 没找到 `getAudioSessionId` 以外的用法；唯一 `getAudioSessionId` 用在接管版豆包给自己刚 new 的对象挂 AEC |
| native 自己采麦 | sherpa 只收 Java 已经读好的 float；WebRTC 只收 Java `read` 进直接 `ByteBuffer` 的字节 |
| 别的进程 | 只有接管版用 `ProcessBuilder` 读 logcat 文本 |

共存版 WebRTC 那条「外部 AudioRecord」是同进程对象引用：`r90.d` → `w1.a` → `r1.b` → `AudioRecord.read`。不是跨进程映射。

## 4. 和我们现在的差别

当前实现在 `device/android-webview-kiosk/app/src/main/java/io/github/gundamff/lx04onebot/WakeSpeechHelper.java`：

- `REALTIME_CALL_AUDIO_SOURCES` 只有 `VOICE_COMMUNICATION`
- `startRealtimeMicUplink` 用这个源 `new AudioRecord`
- 这个文件里没有 `mivpm`、没有 `SIGSTOP`

这一步和 Nabu 豆包档相同：通话源，新对象，16 kHz 单声道 PCM16。接管版豆包也是这样，而且小爱 / MiVpm 继续跑，Nabu 只是多看了一行 logcat。

和共存版不同的地方只有这一截：

1. 共存版的唤醒麦是它自己的源 6 立体声，不是小米那路源 6、3 声道。
2. 命中「你好问问」后它把源 6 停掉并释放，再开源 7。
3. 标准档把这只源 7 交给 WebRTC，并用 `setUseAudioRecord(false)` 禁止 WebRTC 再开一只。豆包档则直接 `read` 这只源 7。

它没有提供「在 MiVpm 仍占着唤醒 session 时，读到同一路 PCM」的类、方法或设备节点。公开文档那句「共存版复用唤醒麦克风会话」，在这两个 APK 里对不上「接着 MiVpm 已打开的 AudioRecord 往下送」。对得上的实现是：Nabu 自己的唤醒录音用完即弃，之后全程只用它新开的那一只通话源。

## 看不清、因此不补的部分

- `r90.b` 的 jadx Java 控制流是坏的，不能当依据。`stop` / `release` / 再 `new` 源 7 以 `r90.smali` 为准，这段是完整的。
- `pq0` 的 logcat 循环没有再反汇编成 smali。上面三条匹配串和 2000 ms 窗口写在反编译出的该方法里，字符串本身没有歧义。循环若在别的异常路径上提前退出，这份 Java 没把每种退出都展开。
- 两个 APK 的 `AudioRecord` 最终在 AudioFlinger 里会不会和 MiVpm 共一个 HAL 输入，APK 里没有这段逻辑。应用侧能确定的只有：两边都是 `new AudioRecord`，没有接手别人的 session。
