param([switch]$ProbeOnly)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot 'python-common.ps1')
$python = Get-ProjectPython -Root $root
$manifest = Get-Content -LiteralPath (Join-Path $root 'manifests/rtx2060-starter.json') -Raw | ConvertFrom-Json
$profile = Get-Content -LiteralPath (Join-Path $root 'profiles/rtx2060-starter.json') -Raw | ConvertFrom-Json
$hardware = & $python -c 'import json,psutil; print(json.dumps({"physical_cores":psutil.cpu_count(logical=False),"ram_total":psutil.virtual_memory().total,"ram_available":psutil.virtual_memory().available}))'
if ($LASTEXITCODE -ne 0) { throw 'Hardware probe failed; run setup-python.ps1 first.' }
$hardware = $hardware | ConvertFrom-Json
$gpuRows = & nvidia-smi --query-gpu=index,name,driver_version,compute_cap,memory.total,memory.free --format=csv,noheader,nounits
if ($LASTEXITCODE -ne 0) { throw 'NVIDIA driver probe failed; install a supported NVIDIA driver first.' }
$gpus = @($gpuRows | ConvertFrom-Csv -Header index,name,driver,compute,total_mb,free_mb)
if ($gpus.Count -ne 1) { throw 'Starter profile requires one NVIDIA GPU; choose GPU explicitly for multi-GPU machines.' }
$gpu = $gpus[0]
if ([version]$gpu.driver.Trim() -lt [version]$manifest.minimum_windows_driver) { throw 'Driver is older than the pinned CUDA12.4 profile requires.' }
if ([double]$gpu.compute.Trim() -lt 7.5) { throw 'Starter requires compute capability >=7.5; select another compatible runtime for older GPUs.' }
if ([long]$gpu.free_mb.Trim() -lt 4096) { throw 'Starter needs at least4GiB currently free VRAM; close GPU-heavy programs first.' }
if ([long]$hardware.ram_available -lt 4GB) { throw 'Starter requires at least4GiB available RAM.' }
if (-not $hardware.physical_cores) { throw 'Physical CPU core count unknown.' }
$profile.threads = [Math]::Min(4,[int]$hardware.physical_cores)
Write-Output ('GPU={0}, driver={1}, cores={2}, availableRAMGiB={3:N1}' -f $gpu.name.Trim(),$gpu.driver.Trim(),$hardware.physical_cores,($hardware.ram_available/1GB))
if ($ProbeOnly) { return }
$state = Join-Path $root 'state'
New-Item -ItemType Directory -Path $state -Force | Out-Null
$idPath = Join-Path $state 'node-id.txt'
if (Test-Path -LiteralPath $idPath) { $nodeId = (Get-Content -LiteralPath $idPath -Raw).Trim() }
else { $nodeId = 'node-' + [Guid]::NewGuid().ToString('N'); $nodeId | Set-Content -LiteralPath $idPath -Encoding ascii }
if ($nodeId -notmatch '^node-[a-f0-9]{32}$') { throw 'Invalid local node identity; review state/node-id.txt.' }
$profile.node_id = $nodeId
$configPath = Join-Path $state 'node-config.json'
if (Test-Path -LiteralPath $configPath) { throw 'Node profile already exists; edit it deliberately rather than resetting it.' }
$profile | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $configPath -Encoding UTF8
Write-Output "Node profile saved to state/node-config.json; identity $nodeId"
