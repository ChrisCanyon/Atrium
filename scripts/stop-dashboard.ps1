$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot 'python-common.ps1')
$ports = Get-ServicePorts -Root $root
$pidFile = Join-Path $root 'state/gallery.pid'
if (!(Test-Path $pidFile)) { Write-Output 'Dashboard is not running.'; exit 0 }
$process = Get-Process -Id ([int](Get-Content $pidFile)) -ErrorAction SilentlyContinue
if ($process) {
    $command = Get-CimInstance Win32_Process -Filter "ProcessId=$($process.Id)" -ErrorAction SilentlyContinue
    if (-not $command -or $command.CommandLine -notmatch ' -m dashboard(\s|$)') { throw 'PID belongs to another service.' }
    $listener = @(Get-NetTCPConnection -LocalPort $ports.dashboard -State Listen -ErrorAction SilentlyContinue)
    if ($listener.Count -and @($listener | Where-Object { $_.OwningProcess -eq $process.Id }).Count -ne 1) {
        throw "Gallery PID $($process.Id) does not own port $($ports.dashboard); inspect the listener before stopping."
    }
    $process.Kill()
    $null = $process.WaitForExit(5000)
}
Remove-Item -LiteralPath $pidFile
Write-Output 'Dashboard stopped.'
