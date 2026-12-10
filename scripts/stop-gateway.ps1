$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$pidFile = Join-Path $root 'state/gateway.pid'
if (-not (Test-Path $pidFile)) { exit 0 }
$process = Get-Process -Id ([int](Get-Content $pidFile)) -ErrorAction SilentlyContinue
if ($process) {
    $listener = @(Get-NetTCPConnection -LocalPort 8021 -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -eq $process.Id })
    if ($listener.Count -ne 1) { throw 'Gateway PID does not own port 8021; refusing stop.' }
    $process.Kill()
    $null = $process.WaitForExit(5000)
}
Remove-Item -LiteralPath $pidFile
