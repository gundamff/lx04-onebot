# PhoneBox-style start for the Laoai host: no console window, tray icon, login shortcut.
# Replaces a blocking `python -m lx04_onebot --serve` from D:\bots\scripts.
#
#   .\scripts\windows\lx04-onebot.ps1 -Action install    # Startup folder + Start Menu, then start
#   .\scripts\windows\lx04-onebot.ps1 -Action start      # start now (tray only)
#   .\scripts\windows\lx04-onebot.ps1 -Action stop
#   .\scripts\windows\lx04-onebot.ps1 -Action uninstall  # remove the shortcuts, leave the process
#
# From D:\bots\scripts, point at the repo copy:
#   & D:\gits\lx04-onebot\scripts\windows\lx04-onebot.ps1 -Action start
# Repo discovery: -RepoRoot, else $env:LX04_ONEBOT_HOME, else this repo, else D:\gits\lx04-onebot.

param(
    [ValidateSet("start", "stop", "install", "uninstall")]
    [string]$Action = "start",
    [string]$RepoRoot = "",
    [string]$ListenHost = "0.0.0.0",
    [int]$Port = 8875,
    [switch]$NoStart
)

$ErrorActionPreference = "Stop"
$LinkName = "老爱桌面.lnk"

function Resolve-RepoRoot {
    $candidates = @()
    if ($RepoRoot) { $candidates += $RepoRoot }
    if ($env:LX04_ONEBOT_HOME) { $candidates += $env:LX04_ONEBOT_HOME }
    $candidates += (Join-Path $PSScriptRoot "..\..")
    $candidates += "D:\gits\lx04-onebot"
    $candidates += "D:\gits\lx04-onebot-path-b"
    foreach ($candidate in $candidates) {
        if (-not $candidate) { continue }
        $main = Join-Path $candidate "src\lx04_onebot\__main__.py"
        if (Test-Path -LiteralPath $main) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }
    throw "找不到 lx04-onebot 仓库。传 -RepoRoot，或设置 LX04_ONEBOT_HOME。"
}

function Resolve-Pythonw([string]$Repo) {
    $venv = Join-Path $Repo ".venv\Scripts\pythonw.exe"
    if (Test-Path -LiteralPath $venv) { return $venv }
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw "找不到 pythonw.exe。先在仓库里建 .venv，或把 Python 的 pythonw.exe 放到 PATH。"
}

function Test-Listening([int]$LocalPort) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $client.Connect("127.0.0.1", $LocalPort)
        return $true
    } catch {
        return $false
    } finally {
        $client.Dispose()
    }
}

function Stop-HostProcess {
    $procs = Get-CimInstance Win32_Process | Where-Object { $_.Name -in @("python.exe", "pythonw.exe") }
    $matched = @($procs | Where-Object {
        $_.CommandLine -and $_.CommandLine -match 'lx04_onebot' -and $_.CommandLine -match '--serve'
    })
    if ($matched.Count -eq 0) {
        Write-Host "老爱桌面没有在运行。"
        return
    }
    foreach ($proc in $matched) {
        Stop-Process -Id $proc.ProcessId -Force
        Write-Host "已退出 pid $($proc.ProcessId)"
    }
}

function Start-HostProcess([string]$Repo, [string]$Pythonw) {
    if (Test-Listening $Port) {
        Write-Host "老爱桌面已在运行： http://127.0.0.1:$Port/phonebox/settings （通知区域的托盘图标）"
        return
    }
    # Pass an array. A single string is one argv element, and pythonw then will not see --serve.
    Start-Process -FilePath $Pythonw -WorkingDirectory $Repo -WindowStyle Hidden -ArgumentList @(
        "-m", "lx04_onebot", "--serve", "--host", $ListenHost, "--port", "$Port"
    )
    $up = $false
    for ($i = 0; $i -lt 30 -and -not $up; $i++) {
        Start-Sleep -Milliseconds 300
        $up = Test-Listening $Port
    }
    if (-not $up) {
        $log = Join-Path $env:LOCALAPPDATA "lx04-onebot\agent.log"
        throw "服务没有在 $Port 上起来。日志：$log"
    }
    Write-Host "老爱桌面已启动。托盘图标在通知区域，双击打开 http://127.0.0.1:$Port/phonebox/settings"
}

function Set-Shortcut([string]$Path, [string]$Pythonw, [string]$Repo) {
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($Path)
    $link.TargetPath = $Pythonw
    $link.Arguments = "-m lx04_onebot --serve --host $ListenHost --port $Port"
    $link.WorkingDirectory = $Repo
    $link.WindowStyle = 7
    $link.Description = "老爱桌面"
    $link.Save()
}

$repo = Resolve-RepoRoot
$pythonw = Resolve-Pythonw $repo

switch ($Action) {
    "stop" { Stop-HostProcess }
    "start" { Start-HostProcess $repo $pythonw }
    "uninstall" {
        $startup = Join-Path ([Environment]::GetFolderPath("Startup")) $LinkName
        $programs = Join-Path ([Environment]::GetFolderPath("Programs")) $LinkName
        foreach ($path in @($startup, $programs)) {
            if (Test-Path -LiteralPath $path) {
                Remove-Item -LiteralPath $path -Force
                Write-Host "已删除 $path"
            }
        }
    }
    "install" {
        $startup = Join-Path ([Environment]::GetFolderPath("Startup")) $LinkName
        $programs = Join-Path ([Environment]::GetFolderPath("Programs")) $LinkName
        Set-Shortcut $startup $pythonw $repo
        Set-Shortcut $programs $pythonw $repo
        Write-Host "已加入登录启动和开始菜单：$startup"
        Write-Host "关掉这一项：任务管理器 > 启动应用 > 老爱桌面"
        if (-not $NoStart) { Start-HostProcess $repo $pythonw }
    }
}
