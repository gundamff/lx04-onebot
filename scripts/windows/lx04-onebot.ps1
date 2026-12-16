# 老爱桌面 Windows 启动脚本，随仓库分发。任何克隆都能用，不依赖某台机器的目录。
# 行为对齐 PhoneBox：无控制台窗口，通知区域托盘图标，可选登录自启。
#
# 在仓库根目录：
#   .\scripts\windows\lx04-onebot.ps1 -Action install
#   .\scripts\windows\lx04-onebot.ps1 -Action start
#   .\scripts\windows\lx04-onebot.ps1 -Action stop
#   .\scripts\windows\lx04-onebot.ps1 -Action uninstall
#
# 仓库位置：脚本所在目录的上两级。覆盖用 -RepoRoot，或环境变量 LX04_ONEBOT_HOME。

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
    foreach ($candidate in $candidates) {
        if (-not $candidate) { continue }
        $main = Join-Path $candidate "src\lx04_onebot\__main__.py"
        if (Test-Path -LiteralPath $main) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }
    throw "找不到 lx04-onebot 仓库。请在仓库里运行 scripts\windows\lx04-onebot.ps1，或传 -RepoRoot。"
}

function Resolve-Pythonw([string]$Repo) {
    $venv = Join-Path $Repo ".venv\Scripts\pythonw.exe"
    if (Test-Path -LiteralPath $venv) { return $venv }
    $python = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($python) {
        $sibling = Join-Path (Split-Path -Parent $python.Source) "pythonw.exe"
        if (Test-Path -LiteralPath $sibling) { return $sibling }
    }
    $pythonw = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($pythonw) { return $pythonw.Source }
    throw "找不到 pythonw.exe。安装 Python 3.11+ 并加入 PATH，或在仓库里创建 .venv。"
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
        Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "已退出 pid $($proc.ProcessId)"
    }
}

function Start-HostProcess([string]$Repo, [string]$Pythonw) {
    if (Test-Listening $Port) {
        Write-Host "老爱桌面已在运行： http://127.0.0.1:$Port/phonebox/settings （通知区域的托盘图标）"
        return
    }
    $src = Join-Path $Repo "src"
    if ($env:PYTHONPATH) {
        $env:PYTHONPATH = "$src;$($env:PYTHONPATH)"
    } else {
        $env:PYTHONPATH = $src
    }
    # 数组传参。单个字符串会被当成一个 argv，pythonw 看不到 --serve。
    $proc = Start-Process -FilePath $Pythonw -WorkingDirectory $Repo -WindowStyle Hidden -ArgumentList @(
        "-m", "lx04_onebot", "--serve", "--host", $ListenHost, "--port", "$Port"
    ) -PassThru
    $up = $false
    for ($i = 0; $i -lt 30 -and -not $up; $i++) {
        Start-Sleep -Milliseconds 300
        $up = Test-Listening $Port
    }
    if (-not $up) {
        $log = Join-Path $env:LOCALAPPDATA "lx04-onebot\agent.log"
        throw "服务没有在 $Port 上起来。日志：$log"
    }
    Start-Sleep -Milliseconds 800
    if ($proc.HasExited) {
        $log = Join-Path $env:LOCALAPPDATA "lx04-onebot\agent.log"
        throw "服务进程已退出，托盘可能没有初始化成功。日志：$log"
    }
    Write-Host "老爱桌面已启动。托盘图标在通知区域，双击打开 http://127.0.0.1:$Port/phonebox/settings"
}

function Set-Shortcut([string]$Path, [string]$Repo) {
    $powershell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    $script = Join-Path $Repo "scripts\windows\lx04-onebot.ps1"
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($Path)
    $link.TargetPath = $powershell
    $link.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`" -Action start -ListenHost $ListenHost -Port $Port"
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
        Set-Shortcut $startup $repo
        Set-Shortcut $programs $repo
        Write-Host "已加入登录启动和开始菜单：$startup"
        Write-Host "关掉这一项：任务管理器 > 启动应用 > 老爱桌面"
        if (-not $NoStart) { Start-HostProcess $repo $pythonw }
    }
}
