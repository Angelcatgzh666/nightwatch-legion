# 守夜人 · 安装（需以管理员身份运行）
# 注册计划任务：登录时以最高权限自动启动托盘程序（之后不再弹 UAC）
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$pyw = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python315\pythonw.exe'
if (-not (Test-Path $pyw)) { throw "找不到 pythonw.exe：$pyw" }
$helper = Join-Path $root 'bin\nw_helper.exe'
if (-not (Test-Path $helper)) { & (Join-Path $root 'scripts\build.ps1') }
$src = Join-Path $root 'src'
$taskName = 'NightWatch-守夜人'

$action = New-ScheduledTaskAction -Execute $pyw -Argument '-m nightwatch' -WorkingDirectory $src
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Write-Host "已注册计划任务：$taskName（登录后自动以最高权限启动）"

if ($args -contains '-StartNow') {
    Start-ScheduledTask -TaskName $taskName
    Write-Host "已立即启动守夜人"
}