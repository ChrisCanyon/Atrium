$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot 'python-common.ps1')
$python = Get-ProjectPython -Root $root
$ports = Get-ServicePorts -Root $root -Python $python
New-Item -ItemType Directory -Force (Join-Path $root 'logs'), (Join-Path $root 'state') | Out-Null
$pidFile = Join-Path $root 'state/gallery.pid'
if (Test-Path $pidFile) {
    $old = Get-Process -Id ([int](Get-Content $pidFile)) -ErrorAction SilentlyContinue
    if ($old) {
        $owned = @(Get-NetTCPConnection -LocalPort $ports.dashboard -State Listen -ErrorAction SilentlyContinue |
            Where-Object { $_.OwningProcess -eq $old.Id })
        $command = Get-CimInstance Win32_Process -Filter "ProcessId=$($old.Id)" -ErrorAction SilentlyContinue
        if ($owned.Count -eq 1 -and $command.CommandLine -match ' -m dashboard(\s|$)') { Write-Output "Dashboard already running at http://127.0.0.1:$($ports.dashboard)"; exit 0 }
        throw "Gallery PID $($old.Id) is running but does not own port $($ports.dashboard). Inspect the process before restarting."
    }
}
$listener = @(Get-NetTCPConnection -LocalPort $ports.dashboard -State Listen -ErrorAction SilentlyContinue)
if ($listener.Count) { throw "Port $($ports.dashboard) is already owned by PID $($listener[0].OwningProcess). Inspect it before starting another dashboard." }
$process = Start-Process -FilePath $python -ArgumentList '-m dashboard' -WorkingDirectory $root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $root 'logs/gallery.stdout.log') -RedirectStandardError (Join-Path $root 'logs/gallery.stderr.log')
for ($attempt = 0; $attempt -lt 20; $attempt++) {
    Start-Sleep -Milliseconds 500
    $listeners = @(Get-NetTCPConnection -LocalPort $ports.dashboard -State Listen -ErrorAction SilentlyContinue)
    foreach ($listener in $listeners) {
        $server = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)" -ErrorAction SilentlyContinue
        if ($server -and $server.CommandLine -match ' -m dashboard(\s|$)' -and
            ($server.ProcessId -eq $process.Id -or $server.ParentProcessId -eq $process.Id)) {
            $server.ProcessId | Set-Content $pidFile
            Write-Output "Dashboard: http://127.0.0.1:$($ports.dashboard)"
            exit 0
        }
    }
    if ($process.HasExited) { break }
}
if (-not $process.HasExited) { $process.Kill() }
Remove-Item -LiteralPath $pidFile -ErrorAction SilentlyContinue
throw "Gallery did not become the listener on port $($ports.dashboard); inspect logs and existing processes."
