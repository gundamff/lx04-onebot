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
$BootHookProp = "persist.lx04.onebot.aivs_guard.boot_hook"
$exitCode = 0

function Resolve-AdbPath {
  if ($env:LX04_ADB -and (Test-Path -LiteralPath $env:LX04_ADB)) {
    return $env:LX04_ADB
  }
  $candidates = @(
    (Join-Path $env:LOCALAPPDATA "Android\Sdk\platform-tools\adb.exe"),
    (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages\Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe\platform-tools\adb.exe")
  )
  $tried = @()
  foreach ($c in $candidates) {
    $tried += $c
    if (Test-Path -LiteralPath $c) { return $c }
  }
  $msg = @(
    "adb not found. Set environment variable LX04_ADB to the full path of adb.exe.",
    "Example (WinGet Platform Tools):",
    '  $env:LX04_ADB = "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe\platform-tools\adb.exe"',
    "Tried:`n  - $($tried -join "`n  - ")"
  ) -join "`n"
  throw $msg
}

function Convert-ToUnixLf([string]$Text) {
  return ($Text -replace "`r`n", "`n") -replace "`r", "`n"
}

function Push-GuardTextFile([string]$LocalPath, [string]$RemotePath) {
  $raw = [System.IO.File]::ReadAllText($LocalPath)
  $lf = Convert-ToUnixLf $raw
  if ($lf -match "`r") {
    throw "LF normalization failed for $LocalPath"
  }
  $tmp = Join-Path $env:TEMP ("lx04-guard-push-" + [Guid]::NewGuid().ToString("n") + (Split-Path -Leaf $LocalPath))
  $utf8NoBom = New-Object System.Text.UTF8Encoding $false
  [System.IO.File]::WriteAllText($tmp, $lf, $utf8NoBom)
  & $adb -s $Serial push $tmp $RemotePath | Out-Host
  Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
}

$adb = Resolve-AdbPath

$HostOrigin = $HostOrigin.Trim().TrimEnd("/")
if ($HostOrigin -notmatch '^https?://') { throw "HostOrigin must be http(s)://host:port" }

function Invoke-AdbShell([string]$Command) {
  (& $adb -s $Serial shell $Command) | Out-String
}

Write-Host "=== LX04 aivs backend guard deploy ==="
Write-Host "adb: $adb"
Write-Host "serial: $Serial"
Write-Host "Safety: does NOT change HOME; does NOT uninstall packages; does NOT touch Nabu."

# --- Pre-state snapshot (rollback aid) ---
$guardPidSnap = (Invoke-AdbShell "cat /data/local/lx04-onebot/aivs-backend-guard/guard.pid 2>/dev/null").Trim()
$guardRunning = "unknown"
if ($guardPidSnap -match '^\d+$') {
  $alive = (Invoke-AdbShell "kill -0 $guardPidSnap 2>/dev/null && echo alive || echo dead").Trim()
  $guardRunning = if ($alive -eq "alive") { "running_pid_$guardPidSnap" } else { "stale_pid_$guardPidSnap" }
} elseif ($guardPidSnap) {
  $guardRunning = "pid_file_invalid"
} else {
  $guardRunning = "not_running"
}

$prevState = [ordered]@{
  captured_at               = (Get-Date -Format "yyyy-MM-dd HH:mm:ss zzz")
  serial                    = $Serial
  persist_mi_aivs_ip        = (Invoke-AdbShell "getprop persist.mi.aivs.ip").Trim()
  guard_enabled             = (Invoke-AdbShell "getprop persist.lx04.onebot.aivs_guard.enabled").Trim()
  boot_hook                 = (Invoke-AdbShell "getprop $BootHookProp").Trim()
  micolauncher_play         = (Invoke-AdbShell "cmd appops get com.xiaomi.micolauncher PLAY_AUDIO").Trim()
  micolauncher_saw          = (Invoke-AdbShell "cmd appops get com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW").Trim()
  guard_daemon              = $guardRunning
  guard_pid_file            = $guardPidSnap
  vendor_init_rc            = (Invoke-AdbShell "ls -l /vendor/etc/init/lx04-aivs-backend-guard.rc 2>/dev/null").Trim()
  home                      = (Invoke-AdbShell "cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME").Trim()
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
  if (-not (Test-Path -LiteralPath $local)) { throw "missing $local" }
  Push-GuardTextFile -LocalPath $local -RemotePath "${deviceDir}/${f}"
}
Invoke-AdbShell "chmod 0755 ${deviceDir}/guard-loop.sh ${deviceDir}/start-guard-daemon.sh ${deviceDir}/stop-guard-daemon.sh ${deviceDir}/lib/common.sh" | Out-Null

$shSyntax = (Invoke-AdbShell "sh -n ${deviceDir}/guard-loop.sh 2>&1").Trim()
if ($shSyntax) {
  throw "device sh -n guard-loop.sh failed: $shSyntax"
}
$shCommon = (Invoke-AdbShell "sh -n ${deviceDir}/lib/common.sh 2>&1").Trim()
if ($shCommon) {
  throw "device sh -n common.sh failed: $shCommon"
}

$configBody = Convert-ToUnixLf (@(
  "HOST_ORIGIN=$HostOrigin"
  "PROBE_INTERVAL_SEC=$ProbeIntervalSec"
  "FAIL_THRESHOLD=$FailThreshold"
  "OK_THRESHOLD=$OkThreshold"
  "MICO_RESTART_SLEEP_SEC=2"
) -join "`n")
$configLocal = Join-Path $env:TEMP "lx04-aivs-guard-config.env"
$utf8NoBom = New-Object System.Text.UTF8Encoding $false
[System.IO.File]::WriteAllText($configLocal, $configBody + "`n", $utf8NoBom)
& $adb -s $Serial push $configLocal "${deviceDir}/config.env" | Out-Host

Invoke-AdbShell "setprop persist.lx04.onebot.aivs_guard.enabled 1" | Out-Null
Invoke-AdbShell "sh ${deviceDir}/stop-guard-daemon.sh" | Out-Null
Invoke-AdbShell "sh ${deviceDir}/start-guard-daemon.sh" | Out-Null

$bootAutostart = "NOT_CONFIGURED"
if (-not $SkipBootHook) {
  $rcLocal = Join-Path $GuardSrc "vendor-init\lx04-aivs-backend-guard.rc"
  $rcRemote = "/vendor/etc/init/lx04-aivs-backend-guard.rc"
  $rootUid = (Invoke-AdbShell "id -u 2>/dev/null").Trim()
  if ($rootUid -ne "0") {
    Write-Warning "adb shell is not root (id -u=$rootUid); cannot install vendor init RC."
  } else {
    $remount = (Invoke-AdbShell "mount -o remount,rw /vendor 2>&1").Trim()
    Write-Host "vendor remount: $remount"
    Push-GuardTextFile -LocalPath $rcLocal -RemotePath $rcRemote
    Invoke-AdbShell "chmod 0644 ${rcRemote}" | Out-Null
    Invoke-AdbShell "chown root:root ${rcRemote} 2>/dev/null; mount -o remount,ro /vendor 2>/dev/null" | Out-Null
    $rcCheck = (Invoke-AdbShell "ls -l ${rcRemote} 2>/dev/null").Trim()
    $rcGrep = (Invoke-AdbShell "grep -c lx04_aivs_guard ${rcRemote} 2>/dev/null || echo 0").Trim()
    if ($rcCheck -and $rcGrep -ne "0") {
      Invoke-AdbShell "setprop $BootHookProp vendor_init" | Out-Null
      $bootAutostart = "VENDOR_INIT"
      Write-Host "Boot autostart: VENDOR_INIT (${rcRemote})"
    } else {
      Write-Warning "Vendor init RC push failed or file missing after remount."
    }
  }
  if ($bootAutostart -eq "NOT_CONFIGURED") {
    Invoke-AdbShell "setprop $BootHookProp apk_boot" | Out-Null
    $bootAutostart = "APK_BOOT_FALLBACK"
    Write-Warning @(
      "Boot autostart: APK_BOOT_FALLBACK (io.github.gundamff.lx04onebot BootReceiver -> su -> start-guard-daemon.sh).",
      "Requires the lx04onebot APK installed and allowed to receive BOOT_COMPLETED.",
      "Vendor path was not installed; reboot will NOT start the guard unless the APK starts."
    )
  }
} else {
  Invoke-AdbShell "setprop $BootHookProp disabled" | Out-Null
  $bootAutostart = "SKIPPED"
  Write-Host "Boot autostart: SKIPPED (-SkipBootHook)"
}

Write-Host ""
Write-Host "=== Post-deploy state ==="
Write-Host "BOOT_AUTOSTART=$bootAutostart"
Write-Host "boot_hook_prop=[$(Invoke-AdbShell "getprop $BootHookProp").Trim()]"
Write-Host "aivs=[$(Invoke-AdbShell 'getprop persist.mi.aivs.ip').Trim()]"
Write-Host "guard_enabled=[$(Invoke-AdbShell 'getprop persist.lx04.onebot.aivs_guard.enabled').Trim()]"
Write-Host "guard_pid=[$(Invoke-AdbShell "cat ${deviceDir}/guard.pid 2>/dev/null").Trim()]"
Write-Host "Rollback: .\scripts\undeploy-aivs-backend-guard.ps1 -Serial '$Serial'"

$pidVal = (Invoke-AdbShell "cat ${deviceDir}/guard.pid 2>/dev/null").Trim()
if (-not $pidVal) {
  Write-Warning "guard.pid empty after start; daemon may have failed (check guard.log on device)."
  $exitCode = 1
}
exit $exitCode