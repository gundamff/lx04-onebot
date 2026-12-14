param(
  [string]$Serial = $env:LX04_SERIAL,
  [string]$StateFile = (Join-Path $env:TEMP "lx04-mode3-realtime-prev-state.json")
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

Write-Host "=== LX04 Mode 3 Realtime Voice Enable (Nabu-Parity Native Audio Suppression) ==="
Write-Host "Safety: Does NOT change HOME (keeps com.xiaomi.micolauncher). Does NOT touch Nabu."

# 1. Capture pre-enable state so toggle is cleanly reversible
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
Write-Host "Saved pre-Mode-3 state to $StateFile (previous aivs=[$($prevState.persist_mi_aivs_ip)])"

# 2. Match Nabu takeover deployment steps to prevent stock TtsPcmPlayer / cloud TTS overlap with MODE_IN_COMMUNICATION:
#    - Redirect persist.mi.aivs.ip to loopback so stock cloud TTS/media never starts after wake.
#    - Set micolauncher PLAY_AUDIO ignore so offline TtsPcmPlayer ('网络好像断开了' / '我在') cannot fire.
#    Note: Keep com.xiaomi.micolauncher RECORD_AUDIO allowed so MiVpm wake-word & arbitration keep working.
& $adb -s $Serial shell setprop persist.mi.aivs.ip 127.0.0.1
& $adb -s $Serial shell cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore
& $adb -s $Serial shell cmd appops set com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW ignore
& $adb -s $Serial shell cmd appops set net.oxog.phonebox.deskpanel PLAY_AUDIO ignore
& $adb -s $Serial shell cmd appops set io.github.gundamff.lx04onebot SYSTEM_ALERT_WINDOW allow
& $adb -s $Serial shell pm grant io.github.gundamff.lx04onebot android.permission.RECORD_AUDIO
& $adb -s $Serial shell pm grant io.github.gundamff.lx04onebot android.permission.READ_LOGS

# 3. Restart MicoLauncher cleanly to pick up persist.mi.aivs.ip=127.0.0.1
& $adb -s $Serial shell am force-stop com.xiaomi.micolauncher
Start-Sleep 1
& $adb -s $Serial shell am start -n com.xiaomi.micolauncher/.Launcher

Write-Host ""
Write-Host "=== Mode 3 Realtime Device State ==="
Write-Host "aivs=[$((& $adb -s $Serial shell getprop persist.mi.aivs.ip | Out-String).Trim())]"
Write-Host "PLAY=$((& $adb -s $Serial shell cmd appops get com.xiaomi.micolauncher PLAY_AUDIO | Out-String).Trim())"
Write-Host "MICO_SAW=$((& $adb -s $Serial shell cmd appops get com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW | Out-String).Trim())"
Write-Host "LX04_SAW=$((& $adb -s $Serial shell cmd appops get io.github.gundamff.lx04onebot SYSTEM_ALERT_WINDOW | Out-String).Trim())"
Write-Host "HOME=$((& $adb -s $Serial shell cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME | Out-String).Trim())"
Write-Host ""
Write-Host "Switch back to Mode 2 Path B (official_intercept): .\scripts\mode2-path-b-enable.ps1 -Serial $Serial"
Write-Host "Full rollback to stock Mode 1 XiaoAI:              .\scripts\mode1-restore.ps1 -Serial $Serial"
