param([string]$Serial = $env:LX04_SERIAL)

if ([string]::IsNullOrWhiteSpace($Serial)) {
  Write-Error 'Pass -Serial <device-serial> or set env LX04_SERIAL (see adb devices).'
  exit 1
}
$ErrorActionPreference = "Stop"
$adb = Join-Path $env:LOCALAPPDATA "Android\Sdk\platform-tools\adb.exe"
if (-not (Test-Path $adb)) { throw "adb not found: $adb" }
Write-Host "Applying mode2 takeover (deploy-nabu-lx04 public recipe). HOME stays MicoLauncher."
& $adb -s $Serial shell cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore
& $adb -s $Serial shell cmd appops set com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW ignore
& $adb -s $Serial shell setprop persist.mi.aivs.ip 127.0.0.1
& $adb -s $Serial shell cmd appops set io.github.gundamff.lx04onebot SYSTEM_ALERT_WINDOW allow
& $adb -s $Serial shell pm grant io.github.gundamff.lx04onebot android.permission.RECORD_AUDIO
& $adb -s $Serial shell pm grant io.github.gundamff.lx04onebot android.permission.READ_LOGS
& $adb -s $Serial shell am force-stop com.xiaomi.micolauncher
Start-Sleep 1
& $adb -s $Serial shell am start -n com.xiaomi.micolauncher/.Launcher
Write-Host "aivs=$(& $adb -s $Serial shell getprop persist.mi.aivs.ip)"
Write-Host "PLAY=$(& $adb -s $Serial shell cmd appops get com.xiaomi.micolauncher PLAY_AUDIO)"
Write-Host "MICO_SAW=$(& $adb -s $Serial shell cmd appops get com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW)"
Write-Host "LX04_SAW=$(& $adb -s $Serial shell cmd appops get io.github.gundamff.lx04onebot SYSTEM_ALERT_WINDOW)"
Write-Host "HOME=$(& $adb -s $Serial shell cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME)"