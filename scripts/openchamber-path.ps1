# Resolve application state independently from benchmark/project workspaces.
function Get-OpenChamberHome([string]$Root) {
    if ($env:ATRIUM_OPENCHAMBER_HOME) { return $env:ATRIUM_OPENCHAMBER_HOME }
    $record = Join-Path $Root 'state/openchamber-config-path.txt'
    if (Test-Path -LiteralPath $record) {
        return Split-Path ((Get-Content -LiteralPath $record -Raw).Trim()) -Parent
    }
    return Join-Path $env:LOCALAPPDATA 'Atrium\OpenChamber'
}

function Get-AtriumLanWorkspace([string]$Root) {
    $record = Join-Path $Root 'state/lan-workspace-path.txt'
    if (Test-Path -LiteralPath $record) { return (Get-Content -LiteralPath $record -Raw).Trim() }
    return $Root
}
