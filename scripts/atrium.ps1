param(
    [Parameter(Position=0, ValueFromRemainingArguments=$true)][string[]]$CliArgs,
    # Accepts piped prompt text; it is forwarded to the CLI's stdin below.
    [Parameter(ValueFromPipeline=$true)][object]$PipelineInput
)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot 'python-common.ps1')
$python = Get-ProjectPython -Root $root
# Forward piped input so `'text' | atrium.ps1 chat alias -` reaches the CLI's stdin.
if ($MyInvocation.ExpectingInput) { $input | & $python (Join-Path $PSScriptRoot 'atrium.py') @CliArgs }
else { & $python (Join-Path $PSScriptRoot 'atrium.py') @CliArgs }
exit $LASTEXITCODE
