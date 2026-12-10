$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$pidFile = Join-Path $root 'state/control.pid'
if (-not (Test-Path $pidFile)) { Write-Output 'Control service is not running.'; exit 0 }
$targetId = [int](Get-Content $pidFile)
$process = Get-CimInstance Win32_Process -Filter "ProcessId=$targetId" -ErrorAction SilentlyContinue
if (-not $process -or $process.CommandLine -notmatch ' -m control(\s|$)') {
    throw 'Control PID does not identify the control service; refusing to stop it.'
}
Stop-Process -Id $targetId
Remove-Item -LiteralPath $pidFile
Write-Output 'Control service stopped.'
