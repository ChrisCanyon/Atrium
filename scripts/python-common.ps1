# Returns one verified interpreter path; importing this file has no side effects.
function Get-ProjectPython {
    param([Parameter(Mandatory=$true)][string]$Root, [string]$VenvName='.venv-cluster')
    $candidates = @()
    $venvPython = Join-Path (Join-Path $Root $VenvName) 'Scripts/python.exe'
    if (Test-Path -LiteralPath $venvPython -PathType Leaf) { $candidates += $venvPython }
    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher -and $launcher.Source -notmatch 'WindowsApps') {
        try {
            $found = & $launcher.Source -3 -c 'import sys; print(sys.executable)' 2>$null
            if ($LASTEXITCODE -eq 0 -and $found) { $candidates += ([string]$found).Trim() }
        } catch { }
    }
    $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if ($pythonCommand -and $pythonCommand.Source -notmatch 'WindowsApps') { $candidates += $pythonCommand.Source }
    foreach ($candidate in $candidates) {
        if ($candidate -match 'WindowsApps' -or -not (Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
        try {
            $version = & $candidate -c 'import sys; print(int(sys.version_info >= (3,12)))' 2>$null
            if ($LASTEXITCODE -eq 0 -and ([string]$version).Trim() -eq '1') { return $candidate }
        } catch { }
    }
    throw 'Python 3.12+ was not found. Install Python from python.org, then rerun setup.'
}

# Returns this installation's dashboard, gateway and control ports from gateway/service_ports.py.
function Get-ServicePorts {
    param([Parameter(Mandatory=$true)][string]$Root, [string]$Python)
    if (-not $Python) { $Python = Get-ProjectPython -Root $Root }
    $json = & $Python (Join-Path (Split-Path $PSScriptRoot -Parent) 'gateway/service_ports.py') $Root
    if ($LASTEXITCODE -ne 0) { throw 'Invalid service_ports in config.json; see the error above.' }
    return ($json | ConvertFrom-Json)
}
