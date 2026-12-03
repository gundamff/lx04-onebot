#Requires -Version 5.1
<#
.SYNOPSIS
    Step 5: Capture SP5.5 logcat samples on a verified LX04 into local gitignored captures/
    to verify Goldloli wake/arbitration/ASR log paths on SP5.5.

.NOTES
    STATUS: NOT VERIFIED ON REAL HARDWARE (LX04 arrives 2026-12-04).
    - CRITICAL: Goldloli/xiaoai-deepseek-lx04 was ONLY verified on stock 2.42.118!
      SP5.5 (2.99.99 dev) log tags, arbitration fields, and ASR paths MUST be verified on real hardware.
    - Explicitly refuses X08E and any non-LX04 device.
    - Output goes to captures/ (gitignored). Sanitize SN/tokens/cookies before sharing.
#>

param(
    [string]$Serial = "",
    [ValidateSet("arbitration_lost", "arbitration_won", "stock_mode_mijia", "general")]
    [string]$Scenario = "arbitration_won",
    [switch]$ClearBuffer,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "_guard_lx04.ps1")

Show-Lx04UnverifiedBanner -StepTitle "第 5 步：SP5.5 实机 logcat 抓取（核对 Goldloli 旁路路径）"
Confirm-Lx04BottomLabel -DryRun:$DryRun

Write-Host "[关键提醒] Goldloli/xiaoai-deepseek-lx04 仅在原厂 2.42.118 上验证过！" -ForegroundColor Yellow
Write-Host "          刷到社区官改 SP5.5 后，必须实机核对以下三类日志：" -ForegroundColor Yellow
Write-Host "            1. 附近其他小爱获选（仅本机听到唤醒，应忽略）"
Write-Host "            2. 本机 LX04 获选并完成语音识别（提取原厂 ASR 最终文本）"
Write-Host "            3. 模式 1（官方原版小爱）下米家控制正常、不被误拦截"
Write-Host ""

$repoRoot = Split-Path -Parent $PSScriptRoot
$capturesDir = Join-Path $repoRoot "captures"
$timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$outFile = Join-Path $capturesDir "sp55-${Scenario}-${timestamp}.log"

if ($DryRun) {
    Write-Host "[DryRun] 实机运行时将执行：" -ForegroundColor Cyan
    if ($ClearBuffer) {
        Write-Host "  - adb logcat -c"
    }
    Write-Host "  - adb logcat -v threadtime > $outFile"
    Write-Host "  - 按 Ctrl+C 结束抓取后，请先脱敏（去除账号/Cookie/SN/内网密钥）再对照 config/config.local.toml 校准正则。"
    exit 0
}

$dev = Assert-AdbLx04Device -Serial $Serial
New-Item -ItemType Directory -Path $capturesDir -Force | Out-Null

if ($ClearBuffer) {
    $null = Invoke-AdbCommand -Serial $dev.Serial -Arguments @("logcat", "-c")
    Write-Host "[已清空] 现有 logcat 缓冲区已清理。" -ForegroundColor DarkCyan
}

Write-Host "[开始抓取] 场景=$Scenario -> $outFile" -ForegroundColor Green
Write-Host "请对着 LX04 说出「小爱同学」并完成测试，结束后按 Ctrl+C 停止抓取。" -ForegroundColor Cyan

$adbCmd = (Get-Command "adb" -ErrorAction Stop).Source
& $adbCmd -s $dev.Serial logcat -v threadtime | Tee-Object -FilePath $outFile

Write-Host ""
Write-Host "[已保存] $outFile（captures/ 已被 .gitignore 忽略，严禁提交未脱敏日志到公开仓库）" -ForegroundColor Yellow
