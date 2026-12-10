$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot 'python-common.ps1')
$ports = Get-ServicePorts -Root $root
$pidFile = Join-Path $root 'state/gateway.pid'
if (-not (Test-Path $pidFile)) { Write-Output 'Gateway is not running.'; exit 0 }
$process = Get-Process -Id ([int](Get-Content $pidFile)) -ErrorAction SilentlyContinue
if ($process) {
    $listener = @(Get-NetTCPConnection -LocalPort $ports.gateway -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -eq $process.Id })
    if ($listener.Count -ne 1) { throw "Gateway PID does not own port $($ports.gateway); refusing stop." }
    $process.Kill()
    $null = $process.WaitForExit(5000)
}
Remove-Item -LiteralPath $pidFile
Write-Output 'Gateway stopped.'
