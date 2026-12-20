param(
  [Parameter(Mandatory = $true)]
  [string]$Serial,
  [Parameter(Mandatory = $true)]
  [string]$HostOrigin,
  [string]$StateFile = (Join-Path $env:TEMP "lx04-aivs-guard-prev-state.json"),
  [int]$FailThreshold = 3,
  [int]$OkThreshold = 2,
  [int]$ProbeIntervalSec = 12,
  [switch]$SkipBootHook
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$GuardSrc = Join-Path $RepoRoot "scripts\device\aivs-backend-guard"
$adb = if ($env:LX04_ADB -and (Test-Path $env:LX04_ADB)) {
  $env:LX04_ADB
} else {
  Join-Path $env:LOCALAPPDATA "Android\Sdk\platform-tools\adb.exe"
}
if (-not (Test-Path $adb)) { throw "adb not found: $adb" }

$HostOrigin = $HostOrigin.Trim().TrimEnd("/")
if ($HostOrigin -notmatch '^https?://') { throw "HostOrigin must be http(s)://host:port" }

function Invoke-AdbShell([string]$Command) {
  (& $adb -s $Serial shell $Command) | Out-String
}

Write-Host "=== LX04 aivs backend guard deploy ==="
Write-Host "Safety: does NOT change HOME; does NOT uninstall packages; does NOT touch Nabu."

# --- Pre-state snapshot (rollback aid) ---
$prevState = [ordered]@{
  captured_at        = (Get-Date -Format "yyyy-MM-dd HH:mm:ss zzz")
  serial             = $Serial
  persist_mi_aivs_ip = (Invoke-AdbShell "getprop persist.mi.aivs.ip").Trim()
  guard_enabled      = (Invoke-AdbShell "getprop persist.lx04.onebot.aivs_guard.enabled").Trim()
  micolauncher_play  = (Invoke-AdbShell "cmd appops get com.xiaomi.micolauncher PLAY_AUDIO").Trim()
  vendor_init_rc     = (Invoke-AdbShell "ls -l /vendor/etc/init/lx04-aivs-backend-guard.rc 2>/dev/null").Trim()
  home               = (Invoke-AdbShell "cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME").Trim()
}
$prevState | ConvertTo-Json -Depth 4 | Set-Content -Path $StateFile -Encoding UTF8
Write-Host "Saved pre-deploy snapshot -> $StateFile"

$deviceDir = "/data/local/lx04-onebot/aivs-backend-guard"
Invoke-AdbShell "mkdir -p ${deviceDir}/lib" | Out-Null

$files = @(
  "guard-loop.sh",
  "start-guard-daemon.sh",
  "stop-guard-daemon.sh",
  "lib/common.sh"
)
foreach ($f in $files) {
  $local = Join-Path $GuardSrc $f
  if (-not (Test-Path $local)) { throw "missing $local" }
  & $adb -s $Serial push $local "${deviceDir}/${f}" | Out-Host
}
Invoke-AdbShell "chmod 0755 ${deviceDir}/guard-loop.sh ${deviceDir}/start-guard-daemon.sh ${deviceDir}/stop-guard-daemon.sh ${deviceDir}/lib/common.sh" | Out-Null

$configBody = @(
  "HOST_ORIGIN=$HostOrigin"
  "PROBE_INTERVAL_SEC=$ProbeIntervalSec"
  "FAIL_THRESHOLD=$FailThreshold"
  "OK_THRESHOLD=$OkThreshold"
  "MICO_RESTART_SLEEP_SEC=2"
) -join "`n"
$configLocal = Join-Path $env:TEMP "lx04-aivs-guard-config.env"
Set-Content -Path $configLocal -Value $configBody -Encoding ASCII -NoNewline
& $adb -s $Serial push $configLocal "${deviceDir}/config.env" | Out-Host

Invoke-AdbShell "setprop persist.lx04.onebot.aivs_guard.enabled 1" | Out-Null
Invoke-AdbShell "sh ${deviceDir}/stop-guard-daemon.sh" | Out-Null
Invoke-AdbShell "sh ${deviceDir}/start-guard-daemon.sh" | Out-Null

if (-not $SkipBootHook) {
  $rcLocal = Join-Path $GuardSrc "vendor-init\lx04-aivs-backend-guard.rc"
  $rcRemote = "/vendor/etc/init/lx04-aivs-backend-guard.rc"
  $remount = (Invoke-AdbShell "mount -o remount,rw /vendor 2>&1").Trim()
  Write-Host "vendor remount: $remount"
  & $adb -s $Serial push $rcLocal $rcRemote | Out-Host
  Invoke-AdbShell "chmod 0644 ${rcRemote}" | Out-Null
  Invoke-AdbShell "chown root:root ${rcRemote} 2>/dev/null; mount -o remount,ro /vendor 2>/dev/null" | Out-Null
  $rcCheck = (Invoke-AdbShell "ls -l ${rcRemote} 2>/dev/null").Trim()
  if (-not $rcCheck) {
    Write-Warning "Boot hook not installed: /vendor remount failed or RC missing. Guard runs now but will NOT survive reboot until vendor init RC is installed."
  } else {
    Write-Host "Boot hook installed: ${rcRemote}"
  }
}

Write-Host ""
Write-Host "=== Post-deploy state ==="
Write-Host "aivs=[$(Invoke-AdbShell 'getprop persist.mi.aivs.ip').Trim()]"
Write-Host "guard_enabled=[$(Invoke-AdbShell 'getprop persist.lx04.onebot.aivs_guard.enabled').Trim()]"
Write-Host "guard_pid=[$(Invoke-AdbShell "cat ${deviceDir}/guard.pid 2>/dev/null").Trim()]"
Write-Host "Rollback: .\scripts\undeploy-aivs-backend-guard.ps1 -Serial $Serial"