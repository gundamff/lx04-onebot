param(
  [Parameter(Mandatory = $true)]
  [string]$Serial,
  [string]$StateFile = (Join-Path $env:TEMP "lx04-aivs-guard-prev-state.json")
)

$ErrorActionPreference = "Stop"

function Resolve-AdbPath {
  if ($env:LX04_ADB -and (Test-Path -LiteralPath $env:LX04_ADB)) {
    return $env:LX04_ADB
  }
  $candidates = @(
    (Join-Path $env:LOCALAPPDATA "Android\Sdk\platform-tools\adb.exe"),
    (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages\Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe\platform-tools\adb.exe")
  )
  foreach ($c in $candidates) {
    if (Test-Path -LiteralPath $c) { return $c }
  }
  throw "adb not found. Set LX04_ADB to the full path of adb.exe."
}

$adb = Resolve-AdbPath
$BootHookProp = "persist.lx04.onebot.aivs_guard.boot_hook"

function Invoke-AdbShell([string]$Command) {
  (& $adb -s $Serial shell $Command) | Out-String
}

Write-Host "=== LX04 aivs backend guard undeploy ==="
Write-Host "adb: $adb"
Write-Host "serial: $Serial"

$deviceDir = "/data/local/lx04-onebot/aivs-backend-guard"
$rcRemote = "/vendor/etc/init/lx04-aivs-backend-guard.rc"

Invoke-AdbShell "sh ${deviceDir}/stop-guard-daemon.sh 2>/dev/null" | Out-Null
Invoke-AdbShell "setprop persist.lx04.onebot.aivs_guard.enabled ''" | Out-Null
Invoke-AdbShell "setprop $BootHookProp ''" | Out-Null

Invoke-AdbShell "mount -o remount,rw /vendor 2>/dev/null" | Out-Null
Invoke-AdbShell "rm -f ${rcRemote}" | Out-Null
Invoke-AdbShell "mount -o remount,ro /vendor 2>/dev/null" | Out-Null

function Get-AppopModeFromSnapshot([string]$SnapshotValue) {
  $raw = (($SnapshotValue | Out-String).Trim() -replace "`r", "")
  if ($raw -in @("", "No operations.", "No operations")) {
    return "default"
  }
  if ($raw -match '^(?i)(allow|ignore|default|deny|foreground|background|errored)$') {
    return $Matches[1].ToLower()
  }
  if ($raw -match ':\s*([^;\s]+)') {
    $parsed = $Matches[1].ToLower()
    if ($parsed -in @("allow", "ignore", "default", "deny", "foreground", "background", "errored")) {
      return $parsed
    }
  }
  return $null
}

function Restore-MicoAppopFromSnapshot([string]$Op, [string]$SnapshotValue) {
  $raw = ($SnapshotValue | Out-String).Trim()
  $mode = Get-AppopModeFromSnapshot -SnapshotValue $SnapshotValue
  if (-not $mode) {
    $mode = "default"
    Write-Warning "Unrecognized snapshot for $Op [$raw]; using default"
  }
  Write-Host "Restoring com.xiaomi.micolauncher ${Op} from snapshot -> ${mode} (raw=[$raw])"
  Invoke-AdbShell "cmd appops set com.xiaomi.micolauncher ${Op} ${mode}" | Out-Null
}

if (Test-Path -LiteralPath $StateFile) {
  $prev = Get-Content -Raw -Path $StateFile | ConvertFrom-Json
  $aivs = [string]$prev.persist_mi_aivs_ip
  Write-Host "Restoring persist.mi.aivs.ip from snapshot -> [$aivs]"
  if ($aivs) {
    Invoke-AdbShell "setprop persist.mi.aivs.ip $aivs" | Out-Null
  } else {
    Invoke-AdbShell "setprop persist.mi.aivs.ip ''" | Out-Null
  }
  if ($null -ne $prev.PSObject.Properties['micolauncher_saw']) {
    Restore-MicoAppopFromSnapshot -Op "SYSTEM_ALERT_WINDOW" -SnapshotValue ([string]$prev.micolauncher_saw)
  } else {
    Write-Warning "Snapshot has no micolauncher_saw; run mode1-restore.ps1 if native overlay still wrong."
  }
  if ($null -ne $prev.PSObject.Properties['micolauncher_play']) {
    Restore-MicoAppopFromSnapshot -Op "PLAY_AUDIO" -SnapshotValue ([string]$prev.micolauncher_play)
  }
} else {
  Write-Warning "State file missing ($StateFile); leaving aivs/appops unchanged. Run mode1-restore.ps1 or mode3-realtime-enable.ps1."
}

Invoke-AdbShell "am force-stop com.xiaomi.micolauncher" | Out-Null
Start-Sleep -Seconds 1
Invoke-AdbShell "am start -n com.xiaomi.micolauncher/.Launcher" | Out-Null
Invoke-AdbShell "rm -rf ${deviceDir}" | Out-Null

Write-Host "aivs=[$(Invoke-AdbShell 'getprop persist.mi.aivs.ip').Trim()]"
Write-Host "guard_enabled=[$(Invoke-AdbShell 'getprop persist.lx04.onebot.aivs_guard.enabled').Trim()]"
Write-Host "boot_hook=[$(Invoke-AdbShell "getprop $BootHookProp").Trim()]"
Write-Host "Undeploy complete."