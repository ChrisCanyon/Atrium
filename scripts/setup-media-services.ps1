param([switch]$VerifyOnly, [string]$ManifestFile='manifests/media-assets.json')
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$models = Join-Path $root 'models'
$runtime = Join-Path $root 'runtime'
$manifest = Get-Content -LiteralPath (Join-Path $root $ManifestFile) -Raw -Encoding UTF8 | ConvertFrom-Json
if ($manifest.schema_version -ne 1 -or -not $manifest.assets) { throw 'Invalid media manifest' }
foreach ($asset in $manifest.assets) {
    if ($asset.filename -match '[/\\:]' -or $asset.filename -in @('.', '..') -or -not $asset.filename -or
        $asset.sha256 -notmatch '^[a-f0-9]{64}$' -or $asset.size_bytes -is [bool] -or $asset.size_bytes -is [string] -or $asset.size_bytes -le 0 -or
        $asset.url -notmatch '^https://huggingface\.co/[^/]+/[^/]+/resolve/[a-f0-9]{40}/[^?#]+$') { throw 'Invalid pinned media asset' }
}
function Test-MediaAsset($path, $asset) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return $false }
    if ((Get-Item -LiteralPath $path).Length -ne $asset.size_bytes) { throw 'Media asset size mismatch' }
    $stream = [IO.File]::OpenRead($path)
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try { $hash = ([BitConverter]::ToString($algorithm.ComputeHash($stream))).Replace('-', '').ToLowerInvariant() }
    finally { $stream.Dispose(); $algorithm.Dispose() }
    if ($hash -ne $asset.sha256) { throw 'Media asset SHA256 mismatch' }
    return $true
}
if ($VerifyOnly) {
    foreach ($asset in $manifest.assets) {
        if (-not (Test-MediaAsset (Join-Path $models $asset.filename) $asset)) { throw 'Missing pinned media asset' }
    }
    Write-Output 'All pinned media assets verified; no changes made.'
    return
}
. (Join-Path $PSScriptRoot 'python-common.ps1')
$python = Get-ProjectPython -Root $root
New-Item -ItemType Directory -Force -Path $models, $runtime | Out-Null
$env:PIP_DISABLE_PIP_VERSION_CHECK = '1'
& $python -m pip install -r (Join-Path $root 'requirements-media.txt')
if ($LASTEXITCODE -ne 0) { throw 'Python dependencies failed to install.' }
foreach ($asset in $manifest.assets) {
    $path = Join-Path $models $asset.filename
    if (Test-MediaAsset $path $asset) { continue }
    $partial = "$path.partial"
    & curl.exe -L --fail --retry 5 --retry-all-errors --output $partial $asset.url
    if ($LASTEXITCODE -ne 0) { throw 'Media asset download failed' }
    if (-not (Test-MediaAsset $partial $asset)) { throw 'Missing media download' }
    Move-Item -LiteralPath $partial -Destination $path
}

$source = Join-Path $runtime 'whisper-src'
$build = Join-Path $runtime 'whisper-build'
if (-not (Test-Path (Join-Path $source 'CMakeLists.txt'))) {
    & git clone https://github.com/ggml-org/whisper.cpp.git $source
    if ($LASTEXITCODE -ne 0) { throw 'whisper.cpp clone failed.' }
}
& git -C $source checkout --detach 60c0be6ac8fa71b1a2ae2dd938a31a34a508e774
if ($LASTEXITCODE -ne 0) { throw 'Pinned whisper.cpp revision is unavailable.' }
$cmake = (Get-Command cmake.exe -ErrorAction SilentlyContinue).Source
if (-not $cmake) { $cmake = 'C:\Program Files\Microsoft Visual Studio\2022\Community\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe' }
if (-not (Test-Path $cmake)) { throw 'CMake is required to build whisper-server.' }
& $cmake -S $source -B $build -G 'Visual Studio 17 2022' -A x64 -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_EXAMPLES=ON -DGGML_NATIVE=OFF
if ($LASTEXITCODE -ne 0) { throw 'Whisper configuration failed.' }
& $cmake --build $build --config Release --target whisper-server -j 8
if ($LASTEXITCODE -ne 0) { throw 'Whisper server build failed.' }

Write-Output 'Vision, speech synthesis, and transcription assets are ready.'
if (-not (Test-Path (Join-Path $models 'LCM_Dreamshaper_v7-f16.gguf')) -or
    -not (Test-Path (Join-Path $runtime 'bard-gpu/sd-server.exe'))) {
    Write-Warning 'The quick image model and sd-server runtime must be installed separately.'
}
