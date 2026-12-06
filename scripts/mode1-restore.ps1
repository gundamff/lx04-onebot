param(
  [string]$Serial = $env:LX04_SERIAL,
  [string]$BaselineJson = "C:\Users\zhang\_lx04-webview-staging\nabu-takeover-baseline\baseline-latest.json"
)

if ([string]::IsNullOrWhiteSpace($Serial)) {
  Write-Error 'Pass -Serial <device-serial> or set env LX04_SERIAL (see adb devices).'
  exit 1
}
$ErrorActionPreference = "Stop"
$adb = Join-Path $env:LOCALAPPDATA "Android\Sdk\platform-tools\adb.exe"
if (-not (Test-Path $BaselineJson)) { throw "baseline missing: $BaselineJson" }
$j = Get-Content $BaselineJson -Raw | ConvertFrom-Json
Write-Host "Restoring mode1 from baseline captured $($j.captured_at)"
# Baseline PLAY_AUDIO was "No operations." => default
& $adb -s $Serial shell cmd appops set com.xiaomi.micolauncher PLAY_AUDIO default
# Baseline SYSTEM_ALERT_WINDOW was default
& $adb -s $Serial shell cmd appops set com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW default
# Baseline persist.mi.aivs.ip was empty
& $adb -s $Serial shell "setprop persist.mi.aivs.ip ''"
# Hide our conversation overlay capability on stock mode
& $adb -s $Serial shell cmd appops set io.github.gundamff.lx04onebot SYSTEM_ALERT_WINDOW ignore
& $adb -s $Serial shell am force-stop com.xiaomi.micolauncher
Start-Sleep 1
& $adb -s $Serial shell am start -n com.xiaomi.micolauncher/.Launcher
Write-Host "aivs=[$(& $adb -s $Serial shell getprop persist.mi.aivs.ip)]"
Write-Host "PLAY=$(& $adb -s $Serial shell cmd appops get com.xiaomi.micolauncher PLAY_AUDIO)"
Write-Host "MICO_SAW=$(& $adb -s $Serial shell cmd appops get com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW)"
Write-Host "HOME=$(& $adb -s $Serial shell cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME)"
Write-Host "mode1 restore done"