<#
.SYNOPSIS
安装 Windows PowerShell `dash` 快捷函数（支持 `dash` 进入远端 TUI 与 `dash -Web` 打开远端 Web 工作台）。

.DESCRIPTION
- 自动备份已有 PowerShell Profile（如存在）
- 使用标记块幂等写入，支持 `-Uninstall` 安全卸载
- 屏蔽 SSH 与 tmux 细节，不覆盖 Linux `/bin/dash`
#>
param(
    [string]$RemoteHost = "user@your-linux-host",
    [int]$WebPort = 18799,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$StartMarker = "# >>> CCDASH POWERSELL LAUNCHER START >>>"
$EndMarker   = "# <<< CCDASH POWERSELL LAUNCHER END <<<"

$FunctionBlock = @"
$StartMarker
function dash {
    [CmdletBinding()]
    param(
        [switch]`$Web,
        [switch]`$Doctor,
        [ValidateSet("", "claude", "codex")]
        [string]`$Start = "",
        [string]`$HostTarget = "$RemoteHost",
        [int]`$Port = $WebPort,
        [Parameter(ValueFromRemainingArguments = `$true)]
        [string[]]`$ExtraArgs
    )

    if (`$Web) {
        # 确保远端 Web 服务在线
        ssh -o BatchMode=yes `$HostTarget "bash -lc '~/ccdash/scripts/ccdash-service.sh start'" | Out-Null

        # 检查本地端口转发是否已建立
        `$listening = `$false
        try {
            `$client = New-Object System.Net.Sockets.TcpClient
            `$iar = `$client.BeginConnect("127.0.0.1", `$Port, `$null, `$null)
            if (`$iar.AsyncWaitHandle.WaitOne(250, `$false)) {
                `$client.EndConnect(`$iar)
                `$listening = `$true
            }
            `$client.Close()
        } catch {
            `$listening = `$false
        }

        if (-not `$listening) {
            Start-Process -FilePath "ssh" -ArgumentList @("-N", "-L", "`${Port}:127.0.0.1:`${Port}", "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30", `$HostTarget) -WindowStyle Hidden
            for (`$i = 0; `$i -lt 25; `$i++) {
                Start-Sleep -Milliseconds 150
                try {
                    `$c2 = New-Object System.Net.Sockets.TcpClient
                    `$iar2 = `$c2.BeginConnect("127.0.0.1", `$Port, `$null, `$null)
                    if (`$iar2.AsyncWaitHandle.WaitOne(150, `$false)) {
                        `$c2.EndConnect(`$iar2)
                        `$c2.Close()
                        `$listening = `$true
                        break
                    }
                    `$c2.Close()
                } catch {}
            }
        }

        `$url = "http://127.0.0.1:`$Port"
        Write-Host "[CCDash] 打开 Web 总控工作台: `$url (SSH 隧道 -> `$HostTarget)" -ForegroundColor Green
        Start-Process `$url
        return
    }

    if (`$Doctor) {
        ssh `$HostTarget '~/.local/bin/ccdash doctor'
        return
    }

    if (`$Start) {
        `$joined = if (`$ExtraArgs) { (`$ExtraArgs -join " ") } else { "" }
        ssh -t `$HostTarget "~/.local/bin/ccdash start `$Start `$joined"
        return
    }

    # 默认直连共享 tmux DASH 终端总控工作台
    ssh -t `$HostTarget '~/.local/bin/ccdash'
}
$EndMarker
"@

# 收集 Windows PowerShell 5.1 与 PowerShell 7 的 Profile 路径
$Profiles = @($PROFILE)
$Pwsh7Profile = Join-Path $env:USERPROFILE "Documents\PowerShell\Microsoft.PowerShell_profile.ps1"
$WinPsProfile = Join-Path $env:USERPROFILE "Documents\WindowsPowerShell\Microsoft.PowerShell_profile.ps1"
foreach ($p in @($WinPsProfile, $Pwsh7Profile)) {
    if ($Profiles -notcontains $p) { $Profiles += $p }
}

foreach ($profPath in $Profiles) {
    $dir = Split-Path -Parent $profPath
    if (-not (Test-Path $dir)) {
        if ($Uninstall) { continue }
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
    $content = ""
    if (Test-Path $profPath) {
        $content = Get-Content -Path $profPath -Raw -ErrorAction SilentlyContinue
        if ($null -eq $content) { $content = "" }
        $bakPath = "$profPath.ccdash.bak"
        if (-not (Test-Path $bakPath)) {
            Copy-Item -Path $profPath -Destination $bakPath -Force
        }
    }

    $pattern = [regex]::Escape($StartMarker) + "[\s\S]*?" + [regex]::Escape($EndMarker)
    $cleaned = [regex]::Replace($content, $pattern, "").TrimEnd()

    if ($Uninstall) {
        Set-Content -Path $profPath -Value ($cleaned + "`r`n") -Encoding UTF8
        Write-Host "[CCDash] 已从 $profPath 卸载 dash 快捷函数"
    } else {
        $updated = if ($cleaned) { "$cleaned`r`n`r`n$FunctionBlock`r`n" } else { "$FunctionBlock`r`n" }
        Set-Content -Path $profPath -Value $updated -Encoding UTF8
        Write-Host "[CCDash] 已安装 dash 快捷函数到 $profPath"
    }
}
