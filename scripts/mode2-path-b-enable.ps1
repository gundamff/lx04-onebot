param(
  [string]$Serial = $env:LX04_SERIAL,
  [string]$StateFile = (Join-Path $env:TEMP "lx04-path-b-prev-state.json"),
  [switch]$AllowMicoPlayAudio
)

if ([string]::IsNullOrWhiteSpace($Serial)) {
  Write-Error 'Pass -Serial <device-serial> or set env LX04_SERIAL (see adb devices).'
  exit 1
}
$ErrorActionPreference = "Stop"
$adb = if ($env:LX04_ADB -and (Test-Path $env:LX04_ADB)) {
  $env:LX04_ADB
} else {
  Join-Path $env:LOCALAPPDATA "Android\Sdk\platform-tools\adb.exe"
}
if (-not (Test-Path $adb)) { throw "adb not found: $adb" }

Write-Host "=== LX04 Mode 2 Path B Enable (Official ASR Intercept + LaoAi Orb) ==="
Write-Host "Safety: Does NOT install Nabu. Does NOT change HOME (keeps MicoLauncher)."

# 1. Capture pre-enable state so toggle is documented and cleanly reversible
$prevState = [ordered]@{
  captured_at        = (Get-Date -Format "yyyy-MM-dd HH:mm:ss zzz")
  serial             = $Serial
  persist_mi_aivs_ip = ((& $adb -s $Serial shell getprop persist.mi.aivs.ip) | Out-String).Trim()
  micolauncher_play  = ((& $adb -s $Serial shell cmd appops get com.xiaomi.micolauncher PLAY_AUDIO) | Out-String).Trim()
  micolauncher_saw   = ((& $adb -s $Serial shell cmd appops get com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW) | Out-String).Trim()
  lx04onebot_saw     = ((& $adb -s $Serial shell cmd appops get io.github.gundamff.lx04onebot SYSTEM_ALERT_WINDOW) | Out-String).Trim()
  home               = ((& $adb -s $Serial shell cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME) | Out-String).Trim()
}
$prevState | ConvertTo-Json -Depth 4 | Set-Content -Path $StateFile -Encoding UTF8
Write-Host "Saved pre-Path-B state to $StateFile (previous aivs=[$($prevState.persist_mi_aivs_ip)])"

# 2. Clear persist.mi.aivs.ip so official Xiaomi cloud ASR can emit final text to logcat
& $adb -s $Serial shell "setprop persist.mi.aivs.ip ''"

# 3. Keep only the orb/suppression pieces we need (keep HOME as MicoLauncher).
# Keep micolauncher PLAY_AUDIO=allow (or default) in idle so official alarms/reminders
# (AlarmBoomActivity / USAGE_ALARM) stay audible; device_wake_bridge.py toggles
# micolauncher PLAY_AUDIO=ignore ONLY during active dialogue windows.
if ($AllowMicoPlayAudio) {
  Write-Host "[INFO] -AllowMicoPlayAudio set: leaving micolauncher PLAY_AUDIO=default"
  & $adb -s $Serial shell cmd appops set com.xiaomi.micolauncher PLAY_AUDIO default
} else {
  & $adb -s $Serial shell cmd appops set com.xiaomi.micolauncher PLAY_AUDIO allow
}
& $adb -s $Serial shell cmd appops set net.oxog.phonebox.deskpanel PLAY_AUDIO ignore
& $adb -s $Serial shell cmd appops set com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW ignore
& $adb -s $Serial shell cmd appops set io.github.gundamff.lx04onebot SYSTEM_ALERT_WINDOW allow
& $adb -s $Serial shell pm grant io.github.gundamff.lx04onebot android.permission.RECORD_AUDIO
& $adb -s $Serial shell pm grant io.github.gundamff.lx04onebot android.permission.READ_LOGS

# 4. Restart MicoLauncher cleanly to pick up cleared persist.mi.aivs.ip
& $adb -s $Serial shell am force-stop com.xiaomi.micolauncher
Start-Sleep 1
& $adb -s $Serial shell am start -n com.xiaomi.micolauncher/.Launcher

Write-Host ""
Write-Host "=== Path B Device State ==="
Write-Host "aivs=[$((& $adb -s $Serial shell getprop persist.mi.aivs.ip | Out-String).Trim())]"
Write-Host "PLAY=$((& $adb -s $Serial shell cmd appops get com.xiaomi.micolauncher PLAY_AUDIO | Out-String).Trim())"
Write-Host "MICO_SAW=$((& $adb -s $Serial shell cmd appops get com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW | Out-String).Trim())"
Write-Host "LX04_SAW=$((& $adb -s $Serial shell cmd appops get io.github.gundamff.lx04onebot SYSTEM_ALERT_WINDOW | Out-String).Trim())"
Write-Host "HOME=$((& $adb -s $Serial shell cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME | Out-String).Trim())"
Write-Host ""
Write-Host "Next step (host bridge in Path B mode):"
Write-Host '  $env:LX04_ASR_MODE = "official_intercept"'
Write-Host "  python scripts/device_wake_bridge.py --asr-mode official_intercept"
Write-Host "Rollback to Mode 2 takeover (aivs=127.0.0.1): .\scripts\mode2-path-b-disable.ps1 -Serial $Serial"
Write-Host "Full rollback to stock Mode 1 XiaoAI:         .\scripts\mode1-restore.ps1 -Serial $Serial"
