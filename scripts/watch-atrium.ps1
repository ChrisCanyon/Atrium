param(
    [string]$OpenChamberLab,
    [ValidateRange(10, 300)][int]$IntervalSeconds = 30,
    [switch]$Once
)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot 'openchamber-path.ps1')
. (Join-Path $PSScriptRoot 'python-common.ps1')

function Test-ServiceReady($Service) {
    if (-not $Service.Url) { return [bool](Get-ServiceListener $Service) }
    try {
        $reply = Invoke-WebRequest -Uri $Service.Url -UseBasicParsing -TimeoutSec 4
        if ($reply.StatusCode -ne 200) { return $false }
        if ($Service.ReadyProperty) {
            return ($reply.Content | ConvertFrom-Json).($Service.ReadyProperty) -eq $true
        }
        return $true
    } catch { return $false }
}

function Get-ServiceListener($Service) {
    Get-NetTCPConnection -LocalPort $Service.Port -State Listen -ErrorAction SilentlyContinue |
        Where-Object { $_.LocalAddress -in @($Service.Address, '0.0.0.0', '::') }
}

function Invoke-ServiceLauncher($Service) {
    $shell = Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
    $arguments = '-NoProfile -NonInteractive -File "{0}"' -f $Service.Launcher
    if ($Service.Arguments) { $arguments += ' ' + $Service.Arguments }
    # A separate shell contains launcher exit statements and preserves failures.
    $process = Start-Process -FilePath $shell -ArgumentList $arguments -WorkingDirectory $root `
        -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $root "logs/startup-$($Service.Name).stdout.log") `
        -RedirectStandardError (Join-Path $root "logs/startup-$($Service.Name).stderr.log")
    $null = $process.Handle
    if (-not $process.WaitForExit(90000)) {
        $process.Kill()
        throw 'Launcher timed out; inspect its startup log.'
    }
    $process.Refresh()
    if ($process.ExitCode -ne 0) { throw "Launcher exited with code $($process.ExitCode); inspect its startup log." }
}

function Repair-Services($Services) {
    foreach ($service in $Services) {
        try {
            if (Test-ServiceReady $service) { continue }
            if (Get-ServiceListener $service) {
                # Do not kill an initializing server, active sessions, or an unknown port owner.
                Write-StartupEvent "$($service.Name): listener exists but is not ready; leaving it running."
                continue
            }
            Write-StartupEvent "$($service.Name): missing; starting."
            Invoke-ServiceLauncher $service
            if (-not (Test-ServiceReady $service)) { throw 'Not ready after startup.' }
            Write-StartupEvent "$($service.Name): ready."
        } catch {
            Write-StartupEvent "$($service.Name): $($_.Exception.Message) Retrying on the next check."
        }
    }
}

function Write-StartupEvent([string]$Message) {
    $log = Join-Path $root 'logs/startup-supervisor.log'
    if ((Test-Path $log) -and (Get-Item $log).Length -gt 1MB) {
        Move-Item -LiteralPath $log -Destination "$log.previous" -Force
    }
    Add-Content -LiteralPath $log -Value ("{0:o} {1}" -f (Get-Date), $Message)
}

# Dot-sourcing exposes the repair functions for isolated regression tests only.
if ($MyInvocation.InvocationName -ne '.') {
    New-Item -ItemType Directory -Force (Join-Path $root 'logs') | Out-Null
    $ports = Get-ServicePorts -Root $root
    # One supervisor per installation, so a second checkout can run its own.
    $rootHash = [Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($root.ToLowerInvariant()))
    $mutexName = 'Local\AtriumStartupSupervisor-' + [BitConverter]::ToString($rootHash, 0, 8).Replace('-', '')
    $mutex = New-Object System.Threading.Mutex($false, $mutexName)
    $ownsMutex = $false
    try {
        try { $ownsMutex = $mutex.WaitOne(0) }
        catch [System.Threading.AbandonedMutexException] { $ownsMutex = $true }
        if (-not $ownsMutex) { throw 'An Atrium startup supervisor is already running.' }
        if (-not $OpenChamberLab) {
            $OpenChamberLab = Get-OpenChamberHome -Root $root
        }
        $services = @(
            @{Name='control'; Port=$ports.control; Address='127.0.0.1'; Url="http://127.0.0.1:$($ports.control)/health"; Launcher=(Join-Path $PSScriptRoot 'start-control.ps1')},
            @{Name='gateway'; Port=$ports.gateway; Address='127.0.0.1'; Url="http://127.0.0.1:$($ports.gateway)/health"; Launcher=(Join-Path $PSScriptRoot 'start-gateway.ps1')},
            @{Name='dashboard'; Port=$ports.dashboard; Address='127.0.0.1'; Url="http://127.0.0.1:$($ports.dashboard)/health"; Launcher=(Join-Path $PSScriptRoot 'start-dashboard.ps1')},
            @{Name='openchamber'; Port=3000; Address='127.0.0.1'; Url='http://127.0.0.1:3000/health'; ReadyProperty='isOpenCodeReady'; Launcher=(Join-Path $PSScriptRoot 'start-openchamber.ps1'); Arguments=('-LabPath "{0}"' -f $OpenChamberLab)}
        )
        $workspace = Get-AtriumLanWorkspace -Root $root
        foreach ($name in @('dashboard', 'gateway')) {
            $config = Join-Path $workspace "state/$name-lan-auth.json"
            $launcher = Join-Path $workspace "tools/start-$name-lan.ps1"
            if ((Test-Path $config) -and (Test-Path $launcher)) {
                $bridge = Get-Content -LiteralPath $config -Raw | ConvertFrom-Json
                $services += @{Name="$name-lan"; Port=[int]$bridge.port; Address=[string]$bridge.bind_ip; Launcher=$launcher; Arguments=('-Workspace "{0}"' -f $workspace)}
            }
        }
        Write-StartupEvent 'Supervisor started; model loading remains on demand.'
        do {
            Repair-Services $services
            if (-not $Once) { Start-Sleep -Seconds $IntervalSeconds }
        } while (-not $Once)
    } finally {
        if ($ownsMutex) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}
