param([switch]$VerifyOnly, [switch]$ModelOnly, [string]$ManifestFile='manifests/rtx2060-starter.json')
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Manifest = Get-Content -LiteralPath (Join-Path $Root $ManifestFile) -Raw -Encoding UTF8 | ConvertFrom-Json
if ($Manifest.schema_version -ne 1 -or $Manifest.runtime_directory -ne 'runtime-2060') { throw 'Invalid manifest schema/runtime directory.' }
function Test-Filename {
    param([string]$Name)
    if (-not $Name -or $Name -in @('.', '..') -or $Name -match '[/\\:]' -or [IO.Path]::GetFileName($Name) -ne $Name) { throw "Invalid filename: $Name" }
}
function Test-AssetMetadata {
    param($Asset, [string]$Kind)
    Test-Filename $Asset.filename
    if ($Asset.sha256 -notmatch '^[a-fA-F0-9]{64}$' -or $Asset.size_bytes -is [bool] -or $Asset.size_bytes -is [string] -or $Asset.size_bytes -le 0) { throw 'Invalid hash/size.' }
    $url = [Uri]$Asset.url
    if (-not $url.IsAbsoluteUri -or $url.Scheme -ne 'https' -or $url.UserInfo -or $url.Port -ne 443) { throw 'Invalid asset URL.' }
    if ($Kind -eq 'runtime_zip') {
        if ($Asset.kind -ne 'runtime_zip' -or $url.Host -ne 'github.com' -or -not $url.AbsolutePath.StartsWith('/ggml-org/llama.cpp/releases/download/b11146/')) { throw 'Invalid runtime source.' }
    } else {
        if ($Manifest.model.revision -notmatch '^[a-f0-9]{40}$' -or $url.Host -ne 'huggingface.co' -or -not $url.AbsolutePath.Contains('/resolve/' + $Manifest.model.revision + '/')) { throw 'Invalid pinned model source.' }
    }
}
function Get-FileHashHex {
    param([string]$Path)
    $stream=[IO.File]::OpenRead($Path)
    $algorithm=[Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($algorithm.ComputeHash($stream))).Replace('-','').ToLowerInvariant() }
    finally { $stream.Dispose(); $algorithm.Dispose() }
}
function Test-File-Integrity {
    param([string]$Path, [string]$ExpectedHash, [long]$ExpectedSize)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    if ((Get-Item -LiteralPath $Path).Length -ne $ExpectedSize) { throw "Size mismatch: $Path" }
    if ((Get-FileHashHex -Path $Path) -ne $ExpectedHash.ToLowerInvariant()) { throw "SHA256 mismatch: $Path" }
    return $true
}
function Download-Asset {
    param([string]$Url, [string]$DestPath, [string]$ExpectedHash, [long]$ExpectedSize, [string]$Name)
    $PartialPath = "$DestPath.partial"

    
    $CurlExe = (Get-Command curl.exe -ErrorAction Stop).Source
    & $CurlExe --silent --show-error -L --fail --retry 3 --output $PartialPath $Url
    $ExitCode = $LASTEXITCODE
    if ($ExitCode -ne 0) { throw "Curl failed for $Name (ExitCode: $ExitCode)" }
    
    # Verify Partial
    $ActualSize = (Get-Item -LiteralPath $PartialPath).Length
    if ($ActualSize -ne $ExpectedSize) { throw "Size mismatch for $Name. Expected: $ExpectedSize, Got: $ActualSize" }
    $ActualHash = Get-FileHashHex -Path $PartialPath
    if ($ActualHash -ne $ExpectedHash) { throw "Hash mismatch for $Name" }
    
    # Move to Final
    Move-Item -LiteralPath $PartialPath -Destination $DestPath
    Write-Host "Downloaded and verified: $Name"
}

$RuntimePath = Join-Path $Root 'runtime-2060'
$Downloads = Join-Path $RuntimePath 'downloads'
$Assets = @()
if (@($Manifest.sources).Count -ne 2) { throw 'Expected runtime binary ZIP and CUDA DLL ZIP.' }
foreach ($source in $Manifest.sources) {
    Test-AssetMetadata $source 'runtime_zip'
    $Assets += @{metadata=$source; path=(Join-Path $Downloads $source.filename); zip=$true}
}
Test-AssetMetadata $Manifest.model 'model'
$Assets += @{metadata=$Manifest.model; path=(Join-Path (Join-Path $Root 'models') $Manifest.model.filename); zip=$false}
$MissingBytes = 0L
foreach ($asset in $Assets) {
    if ($ModelOnly -and $asset.zip) { continue }
    $m=$asset.metadata
    $exists=Test-File-Integrity $asset.path $m.sha256 $m.size_bytes
    if (-not $exists) {
        if ($VerifyOnly) { throw "Missing asset: $($asset.path)" }
        $MissingBytes += [long]$m.size_bytes
    }
}
if ($VerifyOnly) { Write-Output 'All pinned assets verified; no changes made.'; return }
if (-not (Get-Command Expand-Archive -ErrorAction SilentlyContinue)) { throw 'Archive support unavailable; run installer in PowerShell7.' }
$drive=New-Object System.IO.DriveInfo ([IO.Path]::GetPathRoot($Root))
if ($drive.AvailableFreeSpace -lt ($MissingBytes + 2GB)) { throw 'Insufficient disk space.' }
foreach ($asset in $Assets) {
    if ($ModelOnly -and $asset.zip) { continue }
    $m=$asset.metadata
    if (-not (Test-File-Integrity $asset.path $m.sha256 $m.size_bytes)) {
        New-Item -ItemType Directory -Path (Split-Path $asset.path -Parent) -Force | Out-Null
        Download-Asset $m.url $asset.path $m.sha256 $m.size_bytes $m.filename
    }
    if ($asset.zip) { Expand-Archive -LiteralPath $asset.path -DestinationPath $RuntimePath -Force }
}
if (-not (Test-Path -LiteralPath (Join-Path $RuntimePath 'llama-server.exe'))) { throw 'Runtime archive layout unexpected; inspect verified release files.' }
Write-Output 'Pinned starter model and runtime installed. Run initialize-node.ps1 before starting.'
