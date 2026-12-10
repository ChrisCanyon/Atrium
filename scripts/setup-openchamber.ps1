param([string]$LabPath)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot 'openchamber-path.ps1')
if (-not $LabPath) { $LabPath = Get-OpenChamberHome -Root $root }
$template = Join-Path $root 'config/openchamber'
. (Join-Path $PSScriptRoot 'python-common.ps1')
$projectPython = Get-ProjectPython -Root $root
New-Item -ItemType Directory -Force $LabPath,(Join-Path $LabPath '.openchamber') | Out-Null

foreach ($name in @('package.json','package-lock.json')) {
    $destination = Join-Path $LabPath $name
    if (-not (Test-Path -LiteralPath $destination)) {
        Copy-Item -LiteralPath (Join-Path $template $name) -Destination $destination
    }
}
foreach ($name in @('openchamber-session.ps1', 'openchamber-path.ps1')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination (Join-Path $LabPath $name) -Force
}
& $projectPython -m gateway.openchamber_config (Join-Path $LabPath 'opencode.json')
if ($LASTEXITCODE -ne 0) { throw 'OpenChamber model configuration generation failed.' }
# Native primary agents provide per-session tool presets without custom UI/runtime tools.
$agentDir = Join-Path $LabPath '.config\opencode\agents'
New-Item -ItemType Directory -Force $agentDir | Out-Null
Get-ChildItem -LiteralPath (Join-Path $root 'config\openchamber\agents') -Filter 'tools-*.md' |
    ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $agentDir $_.Name) -Force }
$pluginDir = Join-Path $LabPath '.config\opencode\plugins'
New-Item -ItemType Directory -Force $pluginDir | Out-Null
Remove-Item -LiteralPath (Join-Path $pluginDir 'local-workers.js') -ErrorAction SilentlyContinue
Remove-Item -LiteralPath (Join-Path $pluginDir 'workers.js') -ErrorAction SilentlyContinue
Get-ChildItem -LiteralPath (Join-Path $root 'config\openchamber\plugins') -Filter '*.js' |
    Where-Object { $_.Name -ne 'workers.js' } |
    ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $pluginDir $_.Name) -Force }

function Ensure-Secret([string]$name) {
    $path = Join-Path (Join-Path $LabPath '.openchamber') $name
    if (Test-Path -LiteralPath $path) { return }
    $bytes = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+','-').Replace('/','_') |
        Set-Content -LiteralPath $path -NoNewline
}
Ensure-Secret 'ui-password.txt'
Ensure-Secret 'jwt-secret.txt'
Ensure-Secret 'opencode-password.txt'
$settingsPath = Join-Path $LabPath '.openchamber\settings.json'
$settings = if (Test-Path -LiteralPath $settingsPath) {
    Get-Content -LiteralPath $settingsPath -Raw | ConvertFrom-Json
} else {
    [pscustomobject]@{}
}
$settings | Add-Member -NotePropertyName agentControlToolEnabled -NotePropertyValue $false -Force
$settings | Add-Member -NotePropertyName allowPromptingSubagentSessions -NotePropertyValue $false -Force
[System.IO.File]::WriteAllText($settingsPath, ($settings | ConvertTo-Json -Depth 100), [System.Text.UTF8Encoding]::new($false))

Push-Location $LabPath
try {
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { throw 'Node.js npm is required for OpenChamber setup.' }
    & npm ci
    if ($LASTEXITCODE -ne 0) { throw 'OpenChamber package installation failed.' }
} finally { Pop-Location }
Write-Output "OpenChamber installed in $LabPath. Start it with scripts/start-atrium.ps1."
