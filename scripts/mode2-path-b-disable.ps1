param(
  [string]$Serial = $env:LX04_SERIAL,
  [string]$AivsIp = "127.0.0.1"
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

Write-Host "=== LX04 Mode 2 Path B Disable -> Reverting to Mode 2 Takeover (aivs=$AivsIp) ==="
Write-Host "Safety: Does NOT install Nabu. Does NOT change HOME (keeps MicoLauncher)."

# Re-apply Mode 2 takeover (aivs loopback + micolauncher PLAY_AUDIO/SAW ignore)
& $adb -s $Serial shell cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore
& $adb -s $Serial shell cmd appops set com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW ignore
& $adb -s $Serial shell setprop persist.mi.aivs.ip $AivsIp
& $adb -s $Serial shell cmd appops set io.github.gundamff.lx04onebot SYSTEM_ALERT_WINDOW allow
& $adb -s $Serial shell pm grant io.github.gundamff.lx04onebot android.permission.RECORD_AUDIO
& $adb -s $Serial shell pm grant io.github.gundamff.lx04onebot android.permission.READ_LOGS

& $adb -s $Serial shell am force-stop com.xiaomi.micolauncher
Start-Sleep 1
& $adb -s $Serial shell am start -n com.xiaomi.micolauncher/.Launcher

Write-Host ""
Write-Host "=== Mode 2 Takeover (Path A) State Restored ==="
Write-Host "aivs=[$((& $adb -s $Serial shell getprop persist.mi.aivs.ip | Out-String).Trim())]"
Write-Host "PLAY=$((& $adb -s $Serial shell cmd appops get com.xiaomi.micolauncher PLAY_AUDIO | Out-String).Trim())"
Write-Host "MICO_SAW=$((& $adb -s $Serial shell cmd appops get com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW | Out-String).Trim())"
Write-Host "LX04_SAW=$((& $adb -s $Serial shell cmd appops get io.github.gundamff.lx04onebot SYSTEM_ALERT_WINDOW | Out-String).Trim())"
Write-Host "HOME=$((& $adb -s $Serial shell cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME | Out-String).Trim())"
Write-Host ""
Write-Host "Bridge Path A (default): unset LX04_ASR_MODE or set LX04_ASR_MODE=audiorecord"
Write-Host "Full rollback to stock Mode 1 XiaoAI: .\scripts\mode1-restore.ps1 -Serial $Serial"
