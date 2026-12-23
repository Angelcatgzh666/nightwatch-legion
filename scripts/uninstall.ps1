# 守夜人 · 卸载（需以管理员身份运行）
# 还原顺序：移除计划任务 -> 尽量通过运行中实例 /restore 完整还原 -> state.json 兜底 -> 结束进程 -> 写回基线/电池普通充电
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$taskName = 'NightWatch-守夜人'
$dataDir = Join-Path $env:APPDATA 'NightWatch'
$ipcFile = Join-Path $dataDir 'ipc.json'
$stateFile = Join-Path $dataDir 'state.json'
$helper = Join-Path $root 'bin\nw_helper.exe'

Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue | Out-Null
Write-Host "已移除计划任务：$taskName"

# 1) 先让运行中的实例自己还原：功耗基线 + 热模式 + CPU 频率/睿频/核心设置
$ipcRestore = $false
if (Test-Path -LiteralPath $ipcFile) {
    try {
        $ipc = Get-Content -LiteralPath $ipcFile -Raw -Encoding UTF8 | ConvertFrom-Json
        $url = [string]$ipc.url
        if ($url -match '^http://(127\.0\.0\.1|localhost):\d+/?$') {
            $resp = Invoke-RestMethod -Method Post -Uri ($url.TrimEnd('/') + '/restore') -ContentType 'application/json' -Body '{}' -TimeoutSec 25
            if ($resp.ok) {
                $ipcRestore = $true
                Start-Sleep -Milliseconds 700
            }
        }
    } catch {
        Write-Host "IPC 还原不可用，将使用 state.json 兜底：$($_.Exception.Message)"
    }
}

# 2) state.json 兜底：应用已退出/端口不可达时，按上次快照还原热模式和 CPU 电源计划
$state = $null
if (Test-Path -LiteralPath $stateFile) {
    try { $state = Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json } catch { $state = $null }
}
$fallbackOk = $true
if (-not $ipcRestore -and $null -ne $state) {
    if ($state.orig_fan_mode -in 1, 2, 3) {
        try {
            & $helper smartfan ([int]$state.orig_fan_mode) | Out-Null
            Write-Host "已按 state.json 还原热模式：$($state.orig_fan_mode)"
        } catch {
            $fallbackOk = $false
            Write-Host "还原热模式失败：$($_.Exception.Message)"
        }
    }
    if ($null -ne $state.orig_cpu_power -and $state.orig_cpu_power.scheme) {
        try {
            $cpu = $state.orig_cpu_power
            $sch = [string]$cpu.scheme
            $sub = '54533251-82be-4824-96c1-47b60b740d00'
            $pairs = @(
                @('75b0ae3f-bce0-45a7-8c89-c9611c25e100', 'freq_ac', 'freq_dc'),
                @('be337238-0d82-4146-a960-4f3749d470c7', 'boost_ac', 'boost_dc'),
                @('ea062031-0e34-4ff1-9b6d-eb1059334028', 'cores_ac', 'cores_dc'),
                @('ea062031-0e34-4ff1-9b6d-eb1059334029', 'cores1_ac', 'cores1_dc')
            )
            foreach ($p in $pairs) {
                $ac = $cpu.PSObject.Properties[$p[1]].Value
                $dc = $cpu.PSObject.Properties[$p[2]].Value
                if ($null -ne $ac) { & powercfg /setacvalueindex $sch $sub $p[0] ([string][int]$ac) | Out-Null }
                if ($null -ne $dc) { & powercfg /setdcvalueindex $sch $sub $p[0] ([string][int]$dc) | Out-Null }
            }
            $active = (& powercfg /getactivescheme 2>$null | Out-String)
            if ($active -match [regex]::Escape($sch)) { & powercfg /setactive $sch | Out-Null }
            Write-Host "已按 state.json 还原 CPU 最大频率/睿频/最大核心数"
        } catch {
            $fallbackOk = $false
            Write-Host "还原 CPU 电源计划失败：$($_.Exception.Message)"
        }
    }
}

# 3) 结束剩余进程
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" | Where-Object { $_.CommandLine -match 'nightwatch' } | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Milliseconds 300

# 4) 写回 11 项出厂功耗基线，并恢复普通充电模式
$base = @{ '0x01020000'=65; '0x01010000'=80; '0x01030000'=266; '0x01060000'=55; '0x01070000'=56; '0x01040000'=103; '0x02010000'=15; '0x02020000'=60; '0x02030000'=87; '0x02040000'=45; '0x020B0000'=10 }
foreach ($k in $base.Keys) { & $helper set $k $base[$k] | Out-Null }
try {
    & $helper battmode normal | Out-Null
    Write-Host "已恢复电池普通充电模式"
} catch {
    Write-Host "恢复电池普通充电模式失败，请自行在 Legion Zone 中改回：$($_.Exception.Message)"
}

# 5) 还原成功后清理 state.json 的待还原快照（先备份，避免下次启动重复补还原）
if (($ipcRestore -or $fallbackOk) -and (Test-Path -LiteralPath $stateFile)) {
    try {
        Copy-Item -LiteralPath $stateFile -Destination (Join-Path $dataDir 'state.before-uninstall.bak.json') -Force
        $clean = @{
            engaged = $false
            tier = $null
            orig_fan_mode = $null
            orig_cpu_power = $null
            updated = (Get-Date).ToString('s')
        }
        $clean | ConvertTo-Json | Set-Content -LiteralPath $stateFile -Encoding UTF8
    } catch {
        Write-Host "清理 state.json 失败（不影响硬件已还原）：$($_.Exception.Message)"
    }
}

Write-Host "已停止守夜人并恢复出厂功耗基线、热模式、CPU 电源计划与电池普通充电模式"
Write-Host "保留用户配置目录：$dataDir（如需彻底删除请手动删除）"