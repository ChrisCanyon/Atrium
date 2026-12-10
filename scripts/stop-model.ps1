param([string]$ConfigFile='config.json', [string]$DeploymentId='')
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$config = Get-Content (Join-Path $root $ConfigFile) -Raw | ConvertFrom-Json
if ($DeploymentId -and $DeploymentId -notmatch '^[a-z][a-z0-9-]{1,63}$') { throw 'Invalid deployment ID.' }
$pidFile = if ($DeploymentId) { Join-Path $root "state/deployments/$DeploymentId/model.pid" } else { Join-Path $root 'state/model.pid' }
if (!(Test-Path $pidFile)) { Write-Output 'No recorded model process.'; exit 0 }
$modelProcess = Get-Process -Id ([int](Get-Content $pidFile)) -ErrorAction SilentlyContinue
if ($modelProcess) {
    $expected = Join-Path $root $config.runtime_path
    if ($modelProcess.Path -ne $expected) { throw 'PID belongs to another executable; refusing to stop it.' }
    $modelProcess.Kill()
    $null = $modelProcess.WaitForExit(10000)
}
Remove-Item -LiteralPath $pidFile
Write-Output 'Project model stopped.'
