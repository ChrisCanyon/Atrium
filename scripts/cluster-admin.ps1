param([Parameter(ValueFromRemainingArguments=$true)][string[]]$CliArgs)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot 'python-common.ps1')
$python = Get-ProjectPython -Root $root
& $python (Join-Path $PSScriptRoot 'cluster-admin.py') @CliArgs
exit $LASTEXITCODE
