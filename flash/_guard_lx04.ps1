#Requires -Version 5.1
<#
.SYNOPSIS
    Shared LX04 hardware safety checks for lx04-onebot flash/install scripts.

.NOTES
    STATUS: NOT VERIFIED ON REAL HARDWARE (LX04 arrives 2026-12-04).
    - Step 1 MUST verify the physical bottom label reads "LX04".
    - Explicitly REFUSES Xiaomi X08E and any non-LX04 device (exits non-zero).
    - Does NOT bundle any firmware images. Firmware source: https://xiaoai.qgmzmy.me/lx04/rom
#>

Set-StrictMode -Version Latest

function Show-Lx04UnverifiedBanner {
    param(
        [Parameter(Mandatory = $true)]
        [string]$StepTitle
    )

    Write-Host "==================================================================" -ForegroundColor Yellow
    Write-Host "  lx04-onebot / flash/  -  $StepTitle" -ForegroundColor Yellow
    Write-Host "==================================================================" -ForegroundColor Yellow
    Write-Host "[警告] 尚未实机验证，机器 2026-12-04 才到手！" -ForegroundColor Red
    Write-Host "[红线] 仅适用于小米小爱触屏音箱 LX04；严禁用于家里现有的 X08E 或其他型号！" -ForegroundColor Red
    Write-Host "[声明] 本仓库不内置任何固件镜像，仅引用 https://xiaoai.qgmzmy.me/lx04/rom" -ForegroundColor Cyan
    Write-Host ""
}

function Confirm-Lx04BottomLabel {
    param(
        [switch]$DryRun
    )

    Write-Host "【第 1 步 · 人工核对机身底标】" -ForegroundColor Cyan
    Write-Host "请翻看面前音箱的底部铭牌，确认型号严格写明为：LX04"
    Write-Host "如果底标写着 X08E 或任何其他型号，请立即停止并拔掉数据线！" -ForegroundColor Red

    if ($DryRun) {
        Write-Host "[DryRun] 演练模式：跳过交互输入，实际运行必须手输 LX04 确认底标。" -ForegroundColor DarkYellow
        return
    }

    $answer = Read-Host "已亲眼核对机身底标为 LX04？请输入精确字符 LX04 继续（其他任意输入立即退出）"
    if ($null -eq $answer) {
        $answer = ""
    }
    $trimmed = $answer.Trim()

    if ($trimmed -match "(?i)x08") {
        Write-Error "[安全中止] 检测到输入包含 X08/X08E！绝对禁止将 LX04 流程用于 X08E，脚本已退出。"
        exit 10
    }

    if ($trimmed -cne "LX04") {
        Write-Error "[安全中止] 未收到精确确认 'LX04'（输入为 '$trimmed'），已安全退出。"
        exit 11
    }

    Write-Host "[通过] 已人工确认底标为 LX04。" -ForegroundColor Green
}

function Test-Lx04DeviceIdentity {
    <#
    .SYNOPSIS
        Pure validator for ADB getprop key/value map. Rejects X08E and any non-LX04 device.
    #>
    param(
        [Parameter(Mandatory = $true)]
        [hashtable]$Props
    )

    $inspectedKeys = @(
        "ro.product.model",
        "ro.product.device",
        "ro.product.name",
        "ro.build.product",
        "ro.build.fingerprint",
        "ro.mi.model",
        "ro.product.vendor.model",
        "ro.product.vendor.device"
    )

    $denyRegex = "(?i)(x08e|x08a|x08c|x08|x10a|l09|l05|s12|oh2)"
    $allowRegex = "(?i)(lx04)"

    $matchedLx04 = $false
    $summaryPairs = @()

    foreach ($key in $inspectedKeys) {
        if (-not $Props.ContainsKey($key)) {
            continue
        }
        $val = [string]$Props[$key]
        if ([string]::IsNullOrWhiteSpace($val)) {
            continue
        }
        $val = $val.Trim()
        $summaryPairs += "${key}=${val}"

        if ($val -match $denyRegex) {
            return [PSCustomObject]@{
                Allowed = $false
                Reason  = "检测到禁止机型标识（疑似 X08E 或其他非 LX04 设备）：${key}=${val}"
                Summary = ($summaryPairs -join "; ")
            }
        }

        if ($val -match $allowRegex) {
            $matchedLx04 = $true
        }
    }

    if (-not $matchedLx04) {
        return [PSCustomObject]@{
            Allowed = $false
            Reason  = "ADB 属性中未识别到 LX04 型号标识，拒绝继续！（注意：SP5.5/原厂实机 getprop 字段待 2026-12-04 真机核对；当前读到：$($summaryPairs -join '; ')）"
            Summary = ($summaryPairs -join "; ")
        }
    }

    return [PSCustomObject]@{
        Allowed = $true
        Reason  = "ADB 属性匹配 LX04 且未命中 X08E 等非 LX04 禁止项。"
        Summary = ($summaryPairs -join "; ")
    }
}

function Invoke-AdbCommand {
    param(
        [string]$Serial,
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments
    )

    $adbCmd = Get-Command "adb" -ErrorAction SilentlyContinue
    if ($null -eq $adbCmd) {
        Write-Error "[环境缺失] 未在 PATH 中找到 adb。请安装 Android Platform-Tools 后重试。"
        exit 20
    }

    $fullArgs = @()
    if (-not [string]::IsNullOrWhiteSpace($Serial)) {
        $fullArgs += "-s"
        $fullArgs += $Serial
    }
    $fullArgs += $Arguments

    $output = & $adbCmd.Source @fullArgs 2>&1
    $code = $LASTEXITCODE
    return [PSCustomObject]@{
        ExitCode = $code
        Output   = ($output -join "`n").Trim()
    }
}

function Get-AdbConnectedSerials {
    $res = Invoke-AdbCommand -Arguments @("devices")
    if ($res.ExitCode -ne 0) {
        Write-Error "[ADB 失败] 执行 adb devices 失败：$($res.Output)"
        exit 21
    }

    $serials = @()
    foreach ($line in ($res.Output -split "`r?`n")) {
        $trimmed = $line.Trim()
        if ([string]::IsNullOrWhiteSpace($trimmed) -or $trimmed.StartsWith("List of devices")) {
            continue
        }
        if ($trimmed -match "^([^\s]+)\s+device$") {
            $serials += $Matches[1]
        }
    }
    return ,$serials
}

function Assert-AdbLx04Device {
    param(
        [string]$Serial = ""
    )

    $serials = Get-AdbConnectedSerials
    if ($serials.Count -eq 0) {
        Write-Error "[未检测到设备] 未发现已授权的 ADB 设备。请勿假设今晚能读取机内版本；待 2026-12-04 拿到 LX04 并开启 ADB 后再运行。"
        exit 22
    }

    if ([string]::IsNullOrWhiteSpace($Serial)) {
        if ($serials.Count -gt 1) {
            Write-Error "[安全中止] 检测到多台 ADB 设备（$($serials -join ', ')）！为防止误操作其他设备（如 X08E），请拔掉无关设备或显式传入 -Serial <LX04序列号>。"
            exit 23
        }
        $Serial = $serials[0]
    }
    elseif ($serials -notcontains $Serial) {
        Write-Error "[设备不匹配] 指定的序列号 '$Serial' 不在当前已连接 ADB 设备列表中（$($serials -join ', ')）。"
        exit 24
    }

    $keys = @(
        "ro.product.model",
        "ro.product.device",
        "ro.product.name",
        "ro.build.product",
        "ro.build.fingerprint",
        "ro.mi.model",
        "ro.product.vendor.model",
        "ro.product.vendor.device",
        "ro.build.version.release",
        "ro.build.version.incremental",
        "ro.build.display.id"
    )

    $props = @{}
    foreach ($k in $keys) {
        $r = Invoke-AdbCommand -Serial $Serial -Arguments @("shell", "getprop", $k)
        if ($r.ExitCode -eq 0) {
            $props[$k] = $r.Output.Trim()
        }
        else {
            $props[$k] = ""
        }
    }

    $check = Test-Lx04DeviceIdentity -Props $props
    if (-not $check.Allowed) {
        Write-Host "[安全中止] 设备型号校验未通过！" -ForegroundColor Red
        Write-Host "原因：$($check.Reason)" -ForegroundColor Red
        Write-Host "已拒绝继续执行，绝不触碰 X08E 或未确认型号的设备。" -ForegroundColor Red
        exit 30
    }

    Write-Host "[通过] ADB 设备型号校验通过（serial=$Serial）：$($check.Summary)" -ForegroundColor Green
    return [PSCustomObject]@{
        Serial = $Serial
        Props  = $props
    }
}
