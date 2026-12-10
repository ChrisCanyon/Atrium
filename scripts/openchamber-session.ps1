param([Parameter(ValueFromRemainingArguments = $true)][string[]]$SessionArgs)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'openchamber-path.ps1')
$lab = if (Test-Path -LiteralPath (Join-Path $PSScriptRoot '.openchamber')) {
    $PSScriptRoot
} else { Get-OpenChamberHome -Root (Split-Path $PSScriptRoot -Parent) }
$env:OPENCHAMBER_DATA_DIR = Join-Path $lab '.openchamber'
$env:OPENCHAMBER_UI_PASSWORD = (Get-Content -LiteralPath (Join-Path $lab '.openchamber/ui-password.txt') -Raw).Trim()
& node (Join-Path $lab 'node_modules/@openchamber/web/bin/cli.js') session @SessionArgs
exit $LASTEXITCODE
