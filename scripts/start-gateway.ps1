$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot 'python-common.ps1')
$python = Get-ProjectPython -Root $root
$ports = Get-ServicePorts -Root $root -Python $python
New-Item -ItemType Directory -Force (Join-Path $root 'logs'), (Join-Path $root 'state') | Out-Null
$pidFile = Join-Path $root 'state/gateway.pid'
if (Test-Path $pidFile) {
    $old = Get-Process -Id ([int](Get-Content $pidFile)) -ErrorAction SilentlyContinue
    if ($old -and @(Get-NetTCPConnection -LocalPort $ports.gateway -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -eq $old.Id }).Count -eq 1) {
        Write-Output "Gateway already running at http://127.0.0.1:$($ports.gateway)"
        exit 0
    }
    if ($old) { throw 'Gateway PID belongs to a live process without its listener; inspect before restarting.' }
    Remove-Item -LiteralPath $pidFile
}
if (Get-NetTCPConnection -LocalPort $ports.gateway -State Listen -ErrorAction SilentlyContinue) { throw "Port $($ports.gateway) is already in use." }
$process = Start-Process -FilePath $python -ArgumentList '-m gateway' -WorkingDirectory $root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $root 'logs/gateway.stdout.log') -RedirectStandardError (Join-Path $root 'logs/gateway.stderr.log')
for ($attempt=0; $attempt -lt 20; $attempt++) {
    Start-Sleep -Milliseconds 500
    $listeners = @(Get-NetTCPConnection -LocalPort $ports.gateway -State Listen -ErrorAction SilentlyContinue)
    foreach ($listener in $listeners) {
        $server = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)" -ErrorAction SilentlyContinue
        if ($server -and $server.CommandLine -match ' -m gateway(\s|$)' -and
            ($server.ProcessId -eq $process.Id -or $server.ParentProcessId -eq $process.Id)) {
            $server.ProcessId | Set-Content $pidFile
            Write-Output "Gateway: http://127.0.0.1:$($ports.gateway)"
            exit 0
        }
    }
    if ($process.HasExited) { break }
}
if (-not $process.HasExited) { $process.Kill() }
Remove-Item -LiteralPath $pidFile -ErrorAction SilentlyContinue
throw 'Gateway did not start; inspect logs.'
