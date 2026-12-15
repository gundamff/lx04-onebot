# 在单位机上用 Cursor CLI 非交互执行一个任务提示词（历史做法整理）。
# 用法示例：
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\handoff\run-cursor-agent.ps1 -PromptFile docs\handoff\prompts\2026-12-15-cursor-settings-wizard-cleanup-prompt.md -Name settings-cleanup
# 日志写到 _runtime-logs\handoff-runs\<Name>-<时间>.log（本地过程文件，不要提交）。
# 不在脚本里写任何 API key；运行前清掉 CURSOR_API_KEY，使用本机已登录状态。

param(
  [Parameter(Mandatory = $true)][string]$PromptFile,
  [string]$Name = 'task',
  [string]$Repo = 'D:\gits\lx04-onebot-src',
  [string]$Agent = 'C:\Users\zhangpeng\AppData\Local\cursor-agent\cursor-agent.ps1',
  [switch]$AskOnly
)

$ErrorActionPreference = 'Continue'
Remove-Item Env:CURSOR_API_KEY -ErrorAction SilentlyContinue
Set-Location $Repo
$logDir = Join-Path $Repo '_runtime-logs\handoff-runs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir ('{0}-{1}.log' -f $Name, (Get-Date -Format 'yyyyMMdd-HHmmss'))
$prompt = Get-Content -Raw -Encoding UTF8 $PromptFile

$args = @('-p', '--trust', '--workspace', $Repo, '--output-format', 'text')
if ($AskOnly) { $args += @('--mode', 'ask') } else { $args += @('--force', '--sandbox', 'disabled') }

('START ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')) | Tee-Object -FilePath $log
& $Agent @args $prompt 2>&1 | Tee-Object -FilePath $log -Append
$code = $LASTEXITCODE
('END ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' EXIT=' + $code) | Tee-Object -FilePath $log -Append
exit $code
