param([switch]$Restart, [string]$LabPath)

$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot 'openchamber-path.ps1')
if (-not $LabPath) { $LabPath = Get-OpenChamberHome -Root $repo }
$lab = $LabPath
. (Join-Path $PSScriptRoot 'python-common.ps1')
$projectPython = Get-ProjectPython -Root $repo
$pidFile = Join-Path $lab 'openchamber-server.pid'
$cli = Join-Path $lab 'node_modules\@openchamber\web\bin\cli.js'
$opencode = Join-Path $lab 'node_modules\@opencode\cli\bin\opencode.exe'

if (Test-Path $pidFile) {
    $oldId = [int](Get-Content $pidFile -Raw)
    $old = Get-CimInstance Win32_Process -Filter "ProcessId=$oldId" -ErrorAction SilentlyContinue
    if ($old -and $old.CommandLine -like '*@openchamber*cli.js*serve*') {
        if (-not $Restart) {
            Write-Output 'OpenChamber is already running.'
            exit 0
        }
        $allProcesses = @(Get-CimInstance Win32_Process)
        $children = @($allProcesses | Where-Object { $_.ParentProcessId -eq $oldId -and
            ($_.CommandLine -like '*@opencode*opencode.exe*serve*' -or $_.CommandLine -like '*openchamber-opencode*') })
        $frontier = @($children | ForEach-Object { $_.ProcessId })
        while ($frontier.Count) {
            $next = @($allProcesses | Where-Object { $_.ParentProcessId -in $frontier })
            $children += $next
            $frontier = @($next | ForEach-Object { $_.ProcessId })
        }
        Stop-Process -Id $oldId
        Start-Sleep -Seconds 1
        foreach ($child in $children) {
            if (Get-Process -Id $child.ProcessId -ErrorAction SilentlyContinue) {
                Stop-Process -Id $child.ProcessId
            }
        }
    }
}

$env:OPENCHAMBER_DATA_DIR = Join-Path $lab '.openchamber'
$settingsPath = Join-Path $env:OPENCHAMBER_DATA_DIR 'settings.json'
if (Test-Path -LiteralPath $settingsPath) {
    $settings = Get-Content -LiteralPath $settingsPath -Raw | ConvertFrom-Json
    $settings | Add-Member -NotePropertyName agentControlToolEnabled -NotePropertyValue $false -Force
    $settings | Add-Member -NotePropertyName allowPromptingSubagentSessions -NotePropertyValue $false -Force
    [System.IO.File]::WriteAllText($settingsPath, ($settings | ConvertTo-Json -Depth 100), [System.Text.UTF8Encoding]::new($false))
}
$env:OPENCHAMBER_UI_PASSWORD = (Get-Content (Join-Path $lab '.openchamber\ui-password.txt') -Raw).Trim()
$env:OPENCHAMBER_JWT_SECRET = (Get-Content (Join-Path $lab '.openchamber\jwt-secret.txt') -Raw).Trim()
$openCodePasswordPath = Join-Path $lab '.openchamber\opencode-password.txt'
if (-not (Test-Path $openCodePasswordPath)) {
    $randomBytes = [System.Security.Cryptography.RandomNumberGenerator]::GetBytes(32)
    $generatedPassword = [Convert]::ToBase64String($randomBytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
    Set-Content -LiteralPath $openCodePasswordPath -Value $generatedPassword -NoNewline
}
$env:OPENCODE_PASSWORD = (Get-Content -LiteralPath $openCodePasswordPath -Raw).Trim()
$env:OPENCODE_PORT = '4097'
$env:ATRIUM_OPENCODE_BINARY = $opencode
$env:OPENCODE_BINARY = Join-Path $repo 'scripts/openchamber-opencode.cmd'
$env:ATRIUM_ROOT = $repo
$pluginDir = Join-Path $lab '.config\opencode\plugins'
New-Item -ItemType Directory -Force $pluginDir | Out-Null
Remove-Item -LiteralPath (Join-Path $pluginDir 'local-workers.js') -ErrorAction SilentlyContinue
Remove-Item -LiteralPath (Join-Path $pluginDir 'workers.js') -ErrorAction SilentlyContinue
Get-ChildItem -LiteralPath (Join-Path $repo 'config\openchamber\plugins') -Filter '*.js' |
    Where-Object { $_.Name -ne 'workers.js' } |
    ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $pluginDir $_.Name) -Force }
# Native primary agents provide per-session tool presets without custom UI/runtime tools.
$agentDir = Join-Path $lab '.config\opencode\agents'
New-Item -ItemType Directory -Force $agentDir | Out-Null
Get-ChildItem -LiteralPath (Join-Path $repo 'config\openchamber\agents') -Filter 'tools-*.md' |
    ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $agentDir $_.Name) -Force }
& $projectPython -m gateway.openchamber_config (Join-Path $lab 'opencode.json')
if ($LASTEXITCODE -ne 0) { throw 'OpenChamber model configuration generation failed.' }
Set-Content -LiteralPath (Join-Path $repo 'state\openchamber-config-path.txt') -Value (Join-Path $lab 'opencode.json') -NoNewline
$env:OPENCODE_CONFIG = Join-Path $lab 'opencode.json'
$env:XDG_CONFIG_HOME = Join-Path $lab '.config'
$env:XDG_DATA_HOME = Join-Path $lab '.data'
$env:XDG_CACHE_HOME = Join-Path $lab '.cache'
$clientKeyPath = Join-Path $repo 'state\client-keys\openchamber.key'
if (-not (Test-Path -LiteralPath $clientKeyPath)) { $clientKeyPath = Join-Path $repo 'state\gateway-client-key.txt' }
$env:ATRIUM_GATEWAY_KEY = (Get-Content -LiteralPath $clientKeyPath -Raw).Trim()
Remove-Item Env:OPENCODE_HOST -ErrorAction SilentlyContinue
Remove-Item Env:OPENCODE_SKIP_START -ErrorAction SilentlyContinue

$argsLine = '"' + $cli + '" serve --foreground --port 3000 --host 127.0.0.1 --api-only'
$process = Start-Process -FilePath (Get-Command node).Source -ArgumentList $argsLine `
    -WorkingDirectory $lab -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $lab 'openchamber-managed.stdout.log') `
    -RedirectStandardError (Join-Path $lab 'openchamber-managed.stderr.log')
Set-Content $pidFile $process.Id

for ($attempt = 0; $attempt -lt 30; $attempt++) {
    Start-Sleep -Seconds 1
    try {
        $health = Invoke-RestMethod 'http://127.0.0.1:3000/health' -TimeoutSec 3
        if ($health.isOpenCodeReady) {
            Write-Output "OpenChamber ready on loopback; OpenCode port $($health.openCodePort)."
            exit 0
        }
    } catch {}
}
throw 'OpenChamber or its managed OpenCode process did not become ready.'
