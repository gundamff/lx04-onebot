# LX04 小爱音箱 · DSH 接手入口

整理时间：2026-12-15 17:30 左右（香港时间）。用途：接下来几天由家里台式上的 DSH 暂时接手小爱音箱 LX04 的调试与维护。本文只记录现状和做法，不代表要开始修未完成项。

**先读本文，再按需看：**

| 文档 | 内容 |
|---|---|
| [current-state.md](current-state.md) | 当前运行状态、配置要点、已落地结论、未完成问题 |
| [debug-guide.md](debug-guide.md) | adb、日志、时间线、唤醒后链路怎么看、启停命令、装 APK 注意 |
| [materials.md](materials.md) | 本次归档的报告、分析、提示词清单，以及没入库的过程文件和原因 |
| [`../../scripts/handoff/`](../../scripts/handoff/) | 可复用的过程脚本：只读状态检查、调用 Cursor CLI |

本目录下的 `reports/`、`analysis/`、`prompts/` 是从单位机开发仓里未跟踪的过程文件复制过来的原文，保留当时写法。里面提到的机器、路径、提交号以写作当时为准；与本文或 current-state.md 冲突时，以本文和实机核对为准。

## 1. 硬约束（接手期间一直有效）

- **不要改 HOME。** HOME 仍是原厂 `com.xiaomi.micolauncher`。
- **不要卸载绕过签名。** 音箱上已装的 debug 包是家里 X1 的 debug keystore 签的；单位机的 debug 签名与之不同，单位机编出的 APK 不能直接 `adb install -r`。
- **不要对家里 X1 的 `D:\gits\lx04-onebot-path-b` 做 `git reset` / `git checkout` 覆盖。** 那里有本地改动。
- **不要 force push。**
- `persist.mi.aivs.ip` 保持 `127.0.0.1`（aivs 回环，用来压住官方云端出声）。不要卸载 Nabu（`dev.herald.lx04`）。
- 公开仓库：`config/config.local.toml`、`config/secrets.local.json`、DSH 网页 token、API key、Cookie 都不要提交，也不要写进文档。可以写文件路径和变量名。
- 方向性的产品或实现方向问题，先跟张鹏对一下再动手。未完成项（一直收音/不会自动停止、连续拾音、抢话等）目前**只记录，不开始修**。

## 2. 版本

- 代码：`origin/main` 在整理前是 `b242246`（`docs: report commit hash`）。其前一笔 `0d1f831` 是「配置入口改向导，删除废弃旧页与额度看板入口」。
- 音箱已装 APK：包名 `io.github.gundamff.lx04onebot`，`versionName 0.2.0`（`versionCode 3`），`lastUpdateTime 2026-12-14 20:26:13`。音箱上 `base.apk` 的 SHA256 为 `39ba45a133f14cf71425591517a1ad4b8ab1e3db30ca13c6c93cf4f9b873c0c7`，与家里 X1 `D:\gits\lx04-onebot-path-b\device\android-webview-kiosk\app\build\outputs\apk\debug\app-debug.apk`（2026-12-14 20:26 生成）一致。也就是 12-14 20:24 的 `ae1f98d` 之后、在 X1 Path B 上重编安装的包；`0d1f831` 只改了网页和测试，没有改 APK。
- 音箱上另外装着：`io.github.gundamff.lx04onebot.reopen`（0.1.0-unverified，早期遗留）、`dev.herald.lx04`（Nabu 0.11.1-skill，保留未卸载）、`net.oxog.phonebox.deskpanel`（官方 PhoneBox 0.11.4）。

## 3. 运行位置

后端已从家里 X1（`192.168.31.161`）迁到**家里台式 `192.168.31.232`**。音箱局域网 IP 是 `192.168.31.80`，USB 序列号 `21065/A9NJ92919`，现在接在家里台式上。

| 组件 | 位置 | 说明 |
|---|---|---|
| 主机服务 | 家里台式 `192.168.31.232:8875` | `.venv\Scripts\python.exe -m lx04_onebot --serve --host 0.0.0.0 --port 8875`，工作目录 `D:\gits\lx04-onebot` |
| 音箱端服务 | 音箱 `:8876` | 配置同步 `/v1/config/sync`、状态 `/v1/config`、实时停止 `/v1/realtime-duplex/stop`。台式已有 `adb forward tcp:18876 tcp:8876`，本机可用 `http://127.0.0.1:18876/v1/config` 查看（不含密钥明文） |
| PhoneBox PC Agent | 家里台式 `127.0.0.1:8765` | 只监听本机回环。音箱侧同步到的 `phonebox_agent_url` 是 `http://192.168.31.232:8875`，由主机代理转发到 `8765` |
| 对话后端 | 单纯 DSH（不是 DSH Tavern） | 桥 `D:\gits\lx04-dsh-plugin\python\onebot_dsh_bridge.py --host 127.0.0.1 --port 6203 --reply-port 6204`，主机以 OneBot 反向 WS 连 `ws://127.0.0.1:6203/ws` |
| DSH 网页 | `127.0.0.1:3080` | 启停：`D:\bots\scripts\start-dsh-web.ps1`、`D:\bots\scripts\stop-dsh-web.ps1`。网页 token 每次重启会变，启动脚本会从 `D:\bots\logs\out\dsh-web.out.log` 读出带 token 的地址；**不要把 token 写进仓库** |
| 唤醒桥 | `scripts/device_wake_bridge.py` | 整理时台式上**没有**运行唤醒桥。实时对话唤醒由音箱本地完成（见 current-state） |

当前对话模式是实时对话：`conversation.mode = "realtime_voice"`，`realtime.provider = "doubao_seeduplex"`。轮次对话才走 OneBot → DSH 桥；实时对话的语音直接在音箱与豆包之间。

## 4. 配置入口

- `/` 和 `/settings` 现在 **302** 到 `/phonebox/settings`（「老爱桌面 · 配置向导」）：<http://192.168.31.232:8875/phonebox/settings>
- `/orb`：电脑端表情球 / OneBot 联调预览，不再带旧的配置顶栏。
- `/status`：额度与编码看板直链，属于额外能力，不属于基础配置，也不在配置入口里。
- 之前在 `/` 看到的「额度与编码看板」旧预览页已在 `0d1f831` 删除，不是历史版本或别的分支。

## 5. 机器分工

- 开发主要在**单位机** `zhangpeng-work`，开发仓 `D:\gits\lx04-onebot-src`。
- 运行与音箱在**家里台式** `zhangpeng-home`，运行仓 `D:\gits\lx04-onebot`。注意该仓当前是 detached HEAD（`origin/main` 的 `b242246`），本地 `main` 分支还停在 `ae1f98d`。更新时用 `git fetch origin` 后对齐 `origin/main`，不要覆盖本地 `config/config.local.toml` 和 `config/secrets.local.json`。
- 家里 X1 的 `D:\gits\lx04-onebot-path-b` 有本地改动（整理时显示落后 `github/main` 8 个提交且有多处修改），音箱 debug 签名来自 X1。不要 reset。
- 家里台式上**没有** `%USERPROFILE%\.android\debug.keystore`，所以台式直接编 debug 包会生成新签名，装不上音箱。需要重装 APK 时，仍在 X1 用它的 debug keystore 编。

## 6. 开发习惯

- 具体开发优先交给编码工具。此前顺序是先 agy（Antigravity CLI），后因 agy 额度，张鹏改为用**单位机 Cursor**（Cursor CLI `cursor-agent`）做后续修改；助手负责审查。
- 改完并通过测试后直接提交并推送到 `origin/main`，不要 force push；只提交本次相关文件，不带 `_*.md`、`_run-*`、`_runtime-logs/`、`uv.lock`、`.gradle` 等本地过程文件。
- 改了 APK 才需要重装音箱；只改主机/网页时重启主机服务即可（由接手方按需要决定）。
- 复杂问题可把材料和已有结论同时交给多个工具对照分析。

## 7. 桌宠页地址：此前现象与现在核对

此前记录：当前唤醒页是 `laoai-dsh-pet`；PhoneBox 从 X1 拷来的内嵌桌宠 HTML 里 `BASE` 仍是 `http://192.168.31.161:8875`，当时 X1 的 8875 没开，音箱显示白色圆脸和「WebView 视频降级占位」。

本次整理时（2026-12-15 17:2x，香港时间）核对结果：

- 读取台式 PhoneBox Agent `GET http://127.0.0.1:8765/api/settings`，`laoai-dsh-pet`、`laoai-orb`、`laoai-settings` 三个页面里已经**没有** `192.168.31.161`，`BASE` 都是 `http://192.168.31.232:8875`。
- 音箱 `/v1/config` 显示 `host_origin` 与 `phonebox_agent_url` 都是 `http://192.168.31.232:8875`，`phonebox_orb_page = "laoai-dsh-pet"`。
- 17:19 的 epoch 12 唤醒日志 `local_ui_switch_done targetPage=laoai-dsh-pet directPbOk=true`。
- 17:22 与 17:26 截屏/前台检查时，音箱停在原厂锁屏时钟页，没能直接看到桌宠画面。

所以「BASE 仍指向 X1」这一点在 PhoneBox 当前保存的页面里已经不成立，何时、由谁改过来的本次没有追查。桌宠视频在音箱上是否正常显示，本次**没有实机确认**。接手后如再看到白色圆脸或降级占位，先按 debug-guide 重新核对 PhoneBox 页面里的 `BASE`、`/static/dsh-pet-assets/webm/` 是否可访问，再判断原因。
