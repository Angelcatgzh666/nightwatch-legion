# 守夜人 · 编译硬件助手 nw_helper.exe（无需管理员）
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$csc = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
New-Item -ItemType Directory -Force -Path (Join-Path $root 'bin') | Out-Null
& $csc /nologo /optimize+ /target:exe "/out:$(Join-Path $root 'bin\nw_helper.exe')" /r:System.Management.dll (Join-Path $root 'src\nw_helper.cs')
if ($LASTEXITCODE -ne 0) { throw "csc failed: $LASTEXITCODE" }
Write-Host "OK: $(Join-Path $root 'bin\nw_helper.exe')"