# 只读检查家里台式 + 音箱的 LX04 运行状态。
# 不重启、不修改任何服务或配置；不打印密钥或 token。
# 用法：powershell -NoProfile -ExecutionPolicy Bypass -File scripts\handoff\check-home-desktop-status.ps1

param(
  [string]$Repo = 'D:\gits\lx04-onebot',
  [string]$Adb = 'C:\Users\zhang\AppData\Local\Microsoft\WinGet\Packages\Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe\platform-tools\adb.exe',
  [string]$HostBase = 'http://192.168.31.232:8875',
  [string]$SpeakerLocal = 'http://127.0.0.1:18876'
)

$ErrorActionPreference = 'Continue'
function Section($t) { Write-Output ''; Write-Output ('=== ' + $t) }

Section 'git'
if (Test-Path $Repo) {
  git -C $Repo log --oneline -1
  git -C $Repo status -sb | Select-Object -First 15
}

Section 'processes'
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'lx04_onebot|onebot_dsh_bridge|dsh\\lib\\bin\.js|PhoneBoxAgent|device_wake_bridge' } |
  ForEach-Object { '{0} {1}' -f $_.ProcessId, ($_.CommandLine -replace '(?i)token=\S+', 'token=<masked>') }

Section 'host routes'
foreach ($u in '/', '/settings', '/phonebox/settings', '/orb', '/status') {
  $o = curl.exe -s -o NUL -m 5 -w '%{http_code} %{redirect_url}' ($HostBase + $u)
  Write-Output ("$u $o")
}

Section 'speaker via adb forward 18876'
try {
  $c = Invoke-RestMethod -Uri ($SpeakerLocal + '/v1/config') -TimeoutSec 5
  $c.PSObject.Properties | Where-Object { $_.Name -notmatch '(?i)(api_?key|access_?key|token|secret|password)$' -or $_.Name -match '^has_' } |
    ForEach-Object { '{0} = {1}' -f $_.Name, $_.Value }
} catch { Write-Output ('speaker config unavailable: ' + $_.Exception.Message) }

Section 'adb'
if (Test-Path $Adb) {
  & $Adb devices -l
  & $Adb shell "cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME"
  'aivs=' + (& $Adb shell getprop persist.mi.aivs.ip)
  & $Adb shell "dumpsys package io.github.gundamff.lx04onebot | grep -e versionName -e lastUpdateTime"
  & $Adb shell "dumpsys activity activities | grep mResumedActivity"
} else { Write-Output ('adb not found: ' + $Adb) }

Section 'phonebox saved pages BASE'
try {
  $j = Invoke-RestMethod -Uri 'http://127.0.0.1:8765/api/settings' -TimeoutSec 5
  foreach ($p in $j.pages) {
    if ($p.id -like 'laoai-*') {
      $s = $p | ConvertTo-Json -Depth 20 -Compress
      $bases = [regex]::Matches($s, 'BASE = \\+"(http://[^"\\]+)') | ForEach-Object { $_.Groups[1].Value } | Sort-Object -Unique
      '{0}: BASE {1}' -f $p.id, ($bases -join ', ')
    }
  }
} catch { Write-Output ('phonebox settings unavailable: ' + $_.Exception.Message) }

Section 'host timeline (non-update events, last 15)'
$tl = Join-Path $Repo '_runtime-logs\host-realtime-timeline.log'
if (Test-Path $tl) {
  Get-Content $tl -Encoding UTF8 | Where-Object { $_ -notmatch 'event=telemetry_update' } | Select-Object -Last 15
}
