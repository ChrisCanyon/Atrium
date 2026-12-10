param(
    [switch]$SkipInstall,
    [switch]$SkipClient
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$VenvName = '.venv-cluster'
$VenvPath = Join-Path $Root $VenvName
$RequirementsFile = Join-Path $Root 'requirements-cluster.txt'

. (Join-Path $PSScriptRoot 'python-common.ps1')

$PythonExecutable = Get-ProjectPython -Root $Root -VenvName $VenvName

if (-not $PythonExecutable) {
    throw "No Python 3.12+ interpreter discovered"
}


if ($SkipInstall) {
    if (-not (Test-Path (Join-Path $VenvPath 'Scripts/python.exe') -PathType Leaf)) {
        throw "Virtual environment not found: $VenvPath"
    }
    return
}

if (-not (Test-Path (Join-Path $VenvPath 'Scripts/python.exe') -PathType Leaf)) {
    & $PythonExecutable -m venv $VenvPath
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to create virtual environment"
    }
}

$VenvPython = Get-ProjectPython -Root $Root -VenvName $VenvName
$env:PIP_DISABLE_PIP_VERSION_CHECK = '1'
& $VenvPython -m pip install --no-warn-script-location -r $RequirementsFile
if ($LASTEXITCODE -ne 0) {
    throw "Failed to install requirements"
}
if (-not $SkipClient) {
    $clientSource = Join-Path $Root 'client'
    if (-not (Test-Path -LiteralPath (Join-Path $clientSource 'pyproject.toml') -PathType Leaf)) {
        if (-not (Test-Path -LiteralPath (Join-Path $Root '.git'))) {
            throw 'Client source is missing from this source archive. Clone recursively, or use -SkipClient for a model-only node.'
        }
        # Git reports progress on stderr, which Windows PowerShell treats as an error under redirection.
        $previousPreference = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        git -C $Root submodule update --init client 2>&1 | Out-Host
        $ErrorActionPreference = $previousPreference
        if ($LASTEXITCODE -ne 0) { throw 'Failed to initialize the client submodule' }
    }
    & $VenvPython -m pip install --no-warn-script-location -e $clientSource
    if ($LASTEXITCODE -ne 0) { throw 'Failed to install the Atrium client' }
}
