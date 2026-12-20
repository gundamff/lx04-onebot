# LX04 root 守护：PC 后端离线时恢复原生小爱云端

在 Mode 3 已设置 `persist.mi.aivs.ip=127.0.0.1` 时，三方 APK（`u:r:untrusted_app`）无法在音箱上自行清空该属性。本守护进程以 **root / adb shell** 身份周期探测 PC 后端 `GET /api/orb`，在主机离线时清空 `persist.mi.aivs.ip` 并仅在属性变化时重启 `MicoLauncher`；主机恢复后写回 `127.0.0.1`，与现有实时模式原生抑制一致。

仓库内实现：

| 路径 | 说明 |
|------|------|
| `scripts/device/aivs-backend-guard/` | 设备端 shell 守护（持久目录在 `/data/local/lx04-onebot/aivs-backend-guard/`） |
| `scripts/deploy-aivs-backend-guard.ps1` | 部署（推送脚本、写 `config.env`、启守护、安装开机钩子） |
| `scripts/undeploy-aivs-backend-guard.ps1` | 回退（停守护、删 vendor init、恢复部署前 aivs 快照） |
| `src/lx04_onebot/device/aivs_backend_guard.py` | 与 APK 对齐的探活 / 抖动逻辑（pytest） |

APK 在 `persist.lx04.onebot.aivs_guard.enabled=1` 时 **不再** 尝试 `setprop` / `AivsLoopbackRelay` 改 aivs，避免与守护进程抢写；仍负责本地唤醒停用、静音释放、拉起 MicoLauncher 等会话逻辑。

## 部署前记录（只读）

在音箱上执行并保存输出（不要打印密钥）：

```text
getprop persist.mi.aivs.ip
getprop persist.lx04.onebot.aivs_guard.enabled
cmd appops get com.xiaomi.micolauncher PLAY_AUDIO
cmd appops get com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW
cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME
pm list packages | grep -E 'lx04onebot|micolauncher|herald|phonebox'
pidof com.xiaomi.micolauncher; pidof io.github.gundamff.lx04onebot
ls -l /vendor/etc/init/lx04-aivs-backend-guard.rc 2>/dev/null
```

确认 `host_origin`（与音箱 `GET /v1/config` 中一致，无密钥）：

```text
# PC 侧仅验证 /api/orb 可达（示例）
curl -s -m 3 http://<pc-lan>:8875/api/orb
```

## 开机自启依据（无 Magisk、未改 boot 分区）

- **不修改** `/system` 或 boot 镜像；守护程序与配置落在 **`/data/local/lx04-onebot/`**（可写、可整目录删除回退）。
- **首选：`/vendor/etc/init` rc**（`BOOT_AUTOSTART=VENDOR_INIT`）  
  在 **`adb root` 且 `/vendor` 可 remount rw** 时，部署推送 `vendor-init/lx04-aivs-backend-guard.rc`。AOSP 8.x `init` 在启动时 `import /vendor/etc/init/*.rc`，在 `sys.boot_completed=1` 且 `persist.lx04.onebot.aivs_guard.enabled=1` 时 **oneshot** 以 root 执行 `start-guard-daemon.sh`。  
  **dm-verity enforcing** 通常校验 **boot/system**，vendor 分区在 userdebug 上常可临时 rw；**不写 boot**，`undeploy` 删 rc 即可回退。  
  **SELinux**：该 service 由 `init` 以 root 启动，执行 `/data/local/lx04-onebot/...` 下脚本在实机 LX04 上为惯例做法（与 adb shell root 同类）；若 ROM 拒绝，会体现在 `guard.log` 无 `guard-loop started`。
- **回退：`BOOT_AUTOSTART=APK_BOOT_FALLBACK`**（vendor 写失败时自动设置 `persist.lx04.onebot.aivs_guard.boot_hook=apk_boot`）  
  `io.github.gundamff.lx04onebot` 的 `BootReceiver` 拉起 `KioskKeepAliveService` 后，通过 **`su 0 sh .../start-guard-daemon.sh`** 再次启动守护（幂等）。依赖 APK 能收 `BOOT_COMPLETED` / 包更新广播；**不改 vendor**，仅多一条 persist 属性，清 guard 属性即停。
- 部署结束必须查看 **`BOOT_AUTOSTART=`** 行：`VENDOR_INIT` / `APK_BOOT_FALLBACK` / `SKIPPED`（`-SkipBootHook`）。不会把「仅警告」当成已装 vendor 自启。
- **推送脚本一律 LF**：仓库 `scripts/device/aivs-backend-guard/**` 为 `eol=lf`；部署时再次做 CRLF→LF，并在设备上 `sh -n` 语法检查（CRLF 会导致 `syntax error: unmatched 'if'`）。

**故意不采用**：向 `/system/bin/install-recovery.sh` 写文件（实机缺失且需改 system）、Magisk `service.d`、一次性部署清空 aivs（后端在线时原生会抢话）。

## 部署步骤（PC 已 adb root，审查通过后）

```powershell
# 序列号含斜杠时请加引号，例如实机：'21065/A9NJ92919'
$env:LX04_ADB = "C:\Users\zhang\AppData\Local\Microsoft\WinGet\Packages\Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe\platform-tools\adb.exe"  # 可选
$serial = '21065/A9NJ92919'
$hostOrigin = "http://<pc-lan>:8875"   # 与 APK host_origin 一致，无密钥
.\scripts\deploy-aivs-backend-guard.ps1 -Serial $serial -HostOrigin $hostOrigin
```

未设置 `LX04_ADB` 时，脚本依次尝试 `%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe` 与 WinGet 版 Platform Tools；均不存在则报错并提示设置 `LX04_ADB`。

可选：`-SkipBootHook`（仅推送并启动，不装 vendor init）、`-FailThreshold` / `-OkThreshold` / `-ProbeIntervalSec` 调抖动。

部署会写入 `config.env`（仅 URL 与间隔阈值），设置 `persist.lx04.onebot.aivs_guard.enabled=1`，并在 `%TEMP%\lx04-aivs-guard-prev-state.json` 保存回退快照。

## 部署后验证

1. `getprop persist.lx04.onebot.aivs_guard.enabled` → `1`
2. `cat /data/local/lx04-onebot/aivs-backend-guard/guard.pid` 对应进程存在
3. PC 后端 **运行**：约 24s 内（默认 2 次成功探活）`getprop persist.mi.aivs.ip` → `127.0.0.1`
4. PC 后端 **停止**：约 36s 内（默认 3 次失败）`getprop persist.mi.aivs.ip` → 空；唤醒后 logcat 不应再长期卡在 `127.0.0.1:80` 连接失败
5. 重启音箱：若 vendor rc 已安装，守护应自动再起（新 `boot_id` 后 `guard.log` 有新 `guard-loop started`）
6. APK 日志：`aivsGuardManaged=true`，主机恢复时出现 `skipped=aivs_root_guard`

日志：`/data/local/lx04-onebot/aivs-backend-guard/guard.log`

## 完整回退

```powershell
.\scripts\undeploy-aivs-backend-guard.ps1 -Serial $serial -StateFile $env:TEMP\lx04-aivs-guard-prev-state.json
```

若快照丢失：用既有 `scripts\mode3-realtime-enable.ps1` 恢复 Mode 3 抑制，或 `mode1-restore.ps1` 回到原厂空 aivs。

## 与 APK 第五版分工

| 场景 | 守护进程 | APK |
|------|----------|-----|
| 后端离线 | 清空 aivs（达失败阈值）、按需重启 MicoLauncher | 停 local wake、释放播放抑制、拉起原生桌面 |
| 后端在线 | 写回 127.0.0.1、按需重启 MicoLauncher | 恢复 local wake、PhoneBox 前台；**不**写 aivs |
| 链路未就绪（无 IP / 无 wlan0 路由） | 不计入失败计数 | 静态 IP、无 default 路由但有 `dev wlan0` 子网路由时 **视为就绪** |

## 已知风险

- vendor 不可 remount 时无开机自启；仅依赖部署当场启动。
- 切换模式时重启 MicoLauncher 可能打断进行中的原生会话（仅在 `persist.mi.aivs.ip` **实际变化** 时重启）。
- 后端地址变更需重新部署或编辑设备上 `config.env` 并重启守护。
- 不修改 `PLAY_AUDIO`；后端在线时仍以 `persist.mi.aivs.ip=127.0.0.1` 为主抑制手段。