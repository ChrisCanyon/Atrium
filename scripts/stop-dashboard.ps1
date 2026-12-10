$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$pidFile = Join-Path $root 'state/gallery.pid'
if (!(Test-Path $pidFile)) { exit 0 }
$process = Get-Process -Id ([int](Get-Content $pidFile)) -ErrorAction SilentlyContinue
if ($process) {
    $command = Get-CimInstance Win32_Process -Filter "ProcessId=$($process.Id)" -ErrorAction SilentlyContinue
    if (-not $command -or $command.CommandLine -notmatch ' -m dashboard(\s|$)') { throw 'PID belongs to another service.' }
    $listener = @(Get-NetTCPConnection -LocalPort 8020 -State Listen -ErrorAction SilentlyContinue)
    if ($listener.Count -and @($listener | Where-Object { $_.OwningProcess -eq $process.Id }).Count -ne 1) {
        throw "Gallery PID $($process.Id) does not own port 8020; inspect the listener before stopping."
    }
    $process.Kill()
    $null = $process.WaitForExit(5000)
}
Remove-Item -LiteralPath $pidFile
