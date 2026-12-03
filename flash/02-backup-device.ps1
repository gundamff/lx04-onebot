#Requires -Version 5.1
<#
.SYNOPSIS
    Step 2: Capture current LX04 firmware metadata, system properties, installed package list,
    and partition layout into local gitignored dumps/ BEFORE flashing SP5.5.

.NOTES
    STATUS: NOT VERIFIED ON REAL HARDWARE (LX04 arrives 2026-12-04).
    - Requires Step 1 bottom-label confirmation ("LX04") and ADB LX04 identity verification.
    - Explicitly refuses X08E and any non-LX04 device.
    - Backup outputs go to local dumps/ (gitignored). NEVER commit dumps or secrets to git.
#>

param(
    [string]$Serial = "",
    [string]$BackupRoot = "",
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "_guard_lx04.ps1")

Show-Lx04UnverifiedBanner -StepTitle "第 2 步：记录当前固件并备份关键信息（刷 SP5.5 前必做）"
Confirm-Lx04BottomLabel -DryRun:$DryRun

$repoRoot = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($BackupRoot)) {
    $BackupRoot = Join-Path $repoRoot "dumps"
}
$timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$targetDir = Join-Path $BackupRoot "lx04-pre-flash-$timestamp"

if ($DryRun) {
    Write-Host ""
    Write-Host "[DryRun] 实机运行时将把刷前快照写入被 .gitignore 忽略的本机目录：" -ForegroundColor Cyan
    Write-Host "  $targetDir"
    Write-Host "  计划采集内容："
    Write-Host "    - getprop.txt        : 完整系统属性（用于留存原厂固件版本、屏幕批次线索）"
    Write-Host "    - packages.txt       : 已安装系统与用户包清单（pm list packages -f）"
    Write-Host "    - partitions.txt     : /proc/partitions 与 by-name 分区映射（只读探测）"
    Write-Host "    - mount.txt          : 当前挂载点（只读探测）"
    Write-Host "  注意：如刷机工具（如联发科/全志/高通对应线刷备份流程）提供关键分区镜像回读，"
    Write-Host "        请按社区流程额外把分区镜像备份到本机安全目录后再进入 03-flash-sp55-guide.md。"
    exit 0
}

$dev = Assert-AdbLx04Device -Serial $Serial
New-Item -ItemType Directory -Path $targetDir -Force | Out-Null

Write-Host "[执行] 正在采集只读系统快照到 $targetDir ..." -ForegroundColor Cyan

$tasks = @(
    @{ Name = "getprop.txt";    Args = @("shell", "getprop") },
    @{ Name = "packages.txt";   Args = @("shell", "pm", "list", "packages", "-f") },
    @{ Name = "partitions.txt"; Args = @("shell", "cat /proc/partitions; echo '--- by-name ---'; ls -la /dev/block/by-name 2>/dev/null; ls -la /dev/block/platform/*/by-name 2>/dev/null") },
    @{ Name = "mount.txt";      Args = @("shell", "mount") }
)

foreach ($task in $tasks) {
    $outFile = Join-Path $targetDir $task.Name
    $res = Invoke-AdbCommand -Serial $dev.Serial -Arguments $task.Args
    $res.Output | Out-File -FilePath $outFile -Encoding UTF8
    Write-Host ("  已写入：{0}（exit={1}）" -f $outFile, $res.ExitCode)
}

Write-Host ""
Write-Host "[完成] 只读系统信息快照已保存到本机：$targetDir" -ForegroundColor Green
Write-Host "[重要提醒]" -ForegroundColor Yellow
Write-Host "  1. dumps/ 已被 .gitignore 忽略，严禁将任何设备快照、SN、分区镜像提交到公开仓库。"
Write-Host "  2. 以上为 ADB 只读系统信息备份；进入社区官改 SP5.5 线刷前，请同时按社区流程确认是否需要底层分区备份。"
Write-Host "  3. 备份核对无误后，再阅读 .\flash\03-flash-sp55-guide.md。"
