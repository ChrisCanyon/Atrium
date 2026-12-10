$ErrorActionPreference='Stop'
$repositoryRoot=(Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$buildDirectory=Join-Path $repositoryRoot 'state/build/rpc-cache'
$runtimeDirectory=Join-Path $repositoryRoot 'runtime/rpc-cache'
$cmake=Get-Command cmake.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source
if(!$cmake){
    $cmake='C:\Program Files\Microsoft Visual Studio\2022\Community\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe'
}
if(!(Test-Path -LiteralPath $cmake)){throw 'Install CMake and Visual Studio C++ build tools, or put cmake.exe on PATH.'}
& $cmake -S $PSScriptRoot -B $buildDirectory -A x64
if($LASTEXITCODE -ne 0){throw 'Cache helper configuration failed.'}
& $cmake --build $buildDirectory --config Release
if($LASTEXITCODE -ne 0){throw 'Cache helper compilation failed.'}
New-Item -ItemType Directory -Force -Path $runtimeDirectory | Out-Null
Copy-Item -LiteralPath (Join-Path $buildDirectory 'Release/seed_rpc_cache.exe') -Destination $runtimeDirectory -Force
Write-Output (Join-Path $runtimeDirectory 'seed_rpc_cache.exe')
