#Requires -Version 5.1
<#
.SYNOPSIS
    Step 1: Verify bottom label is LX04, verify ADB identity (reject X08E / non-LX04),
    and inspect current firmware / Android version BEFORE any backup or flashing.

.NOTES
    STATUS: NOT VERIFIED ON REAL HARDWARE (LX04 arrives 2026-12-04).
    Firmware reference only (no bundled ROM): https://xiaoai.qgmzmy.me/lx04/rom
#>

param(
    [string]$Serial = "",
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "_guard_lx04.ps1")

Show-Lx04UnverifiedBanner -StepTitle "第 1 步：核对底标 LX04 与读取当前固件版本"
Confirm-Lx04BottomLabel -DryRun:$DryRun

if ($DryRun) {
    Write-Host ""
    Write-Host "[DryRun] 实机运行时将执行以下检查（本次未连接任何设备）：" -ForegroundColor Cyan
    Write-Host "  1. adb devices（仅允许单台设备或显式指定 -Serial，避免误碰 X08E）"
    Write-Host "  2. adb shell getprop 读取 ro.product.model / ro.product.device / ro.build.fingerprint 等属性"
    Write-Host "  3. 校验命中 LX04 且未命中 X08E 等非 LX04 型号；否则立即非零退出"
    Write-Host "  4. 打印当前固件版本（ro.build.display.id / ro.build.version.incremental / Android 版本）供刷前留档"
    Write-Host ""
    Write-Host "[下一步提示] 确认型号为 LX04 后，请先运行 02-backup-device.ps1 备份，再阅读 03-flash-sp55-guide.md。" -ForegroundColor Yellow
    exit 0
}

$dev = Assert-AdbLx04Device -Serial $Serial
$p = $dev.Props

Write-Host ""
Write-Host "================ 当前机内基础信息（请记录留档） ================" -ForegroundColor Cyan
Write-Host ("  ADB Serial           : {0}" -f $dev.Serial)
Write-Host ("  ro.product.model     : {0}" -f $p["ro.product.model"])
Write-Host ("  ro.product.device    : {0}" -f $p["ro.product.device"])
Write-Host ("  ro.product.name      : {0}" -f $p["ro.product.name"])
Write-Host ("  ro.build.product     : {0}" -f $p["ro.build.product"])
Write-Host ("  ro.mi.model          : {0}" -f $p["ro.mi.model"])
Write-Host ("  Android 版本         : {0}" -f $p["ro.build.version.release"])
Write-Host ("  构建号 (display.id)  : {0}" -f $p["ro.build.display.id"])
Write-Host ("  增量版本             : {0}" -f $p["ro.build.version.incremental"])
Write-Host ("  指纹 (fingerprint)   : {0}" -f $p["ro.build.fingerprint"])
Write-Host "================================================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "[提示] 若当前尚未刷入社区官改 SP5.5（刷完多为 2.99.99 开发版），" -ForegroundColor Yellow
Write-Host "       下一步请务必先运行 .\flash\02-backup-device.ps1 完成备份，切勿跳过备份直接刷机！" -ForegroundColor Yellow
