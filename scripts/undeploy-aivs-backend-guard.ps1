param(
  [Parameter(Mandatory = $true)]
  [string]$Serial,
  [string]$StateFile = (Join-Path $env:TEMP "lx04-aivs-guard-prev-state.json")
)

$ErrorActionPreference = "Stop"
$adb = if ($env:LX04_ADB -and (Test-Path $env:LX04_ADB)) {
  $env:LX04_ADB
} else {
  Join-Path $env:LOCALAPPDATA "Android\Sdk\platform-tools\adb.exe"
}
if (-not (Test-Path $adb)) { throw "adb not found: $adb" }

function Invoke-AdbShell([string]$Command) {
  (& $adb -s $Serial shell $Command) | Out-String
}

Write-Host "=== LX04 aivs backend guard undeploy ==="
$deviceDir = "/data/local/lx04-onebot/aivs-backend-guard"
$rcRemote = "/vendor/etc/init/lx04-aivs-backend-guard.rc"

Invoke-AdbShell "sh ${deviceDir}/stop-guard-daemon.sh 2>/dev/null" | Out-Null
Invoke-AdbShell "setprop persist.lx04.onebot.aivs_guard.enabled ''" | Out-Null

Invoke-AdbShell "mount -o remount,rw /vendor 2>/dev/null" | Out-Null
Invoke-AdbShell "rm -f ${rcRemote}" | Out-Null
Invoke-AdbShell "mount -o remount,ro /vendor 2>/dev/null" | Out-Null

if (Test-Path $StateFile) {
  $prev = Get-Content -Raw -Path $StateFile | ConvertFrom-Json
  $aivs = [string]$prev.persist_mi_aivs_ip
  Write-Host "Restoring persist.mi.aivs.ip from snapshot -> [$aivs]"
  if ($aivs) {
    Invoke-AdbShell "setprop persist.mi.aivs.ip $aivs" | Out-Null
  } else {
    Invoke-AdbShell "setprop persist.mi.aivs.ip ''" | Out-Null
  }
} else {
  Write-Warning "State file missing ($StateFile); leaving aivs unchanged. Set manually or run mode3-realtime-enable.ps1."
}

Invoke-AdbShell "am force-stop com.xiaomi.micolauncher" | Out-Null
Start-Sleep -Seconds 1
Invoke-AdbShell "am start -n com.xiaomi.micolauncher/.Launcher" | Out-Null
Invoke-AdbShell "rm -rf ${deviceDir}" | Out-Null

Write-Host "aivs=[$(Invoke-AdbShell 'getprop persist.mi.aivs.ip').Trim()]"
Write-Host "guard_enabled=[$(Invoke-AdbShell 'getprop persist.lx04.onebot.aivs_guard.enabled').Trim()]"
Write-Host "Undeploy complete."