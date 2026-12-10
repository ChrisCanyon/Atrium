param([string]$ConfigFile='config.json', [string]$DeploymentId='')
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$config = Get-Content (Join-Path $root $ConfigFile) -Raw | ConvertFrom-Json
$cacheArgs = @()
if ($config.PSObject.Properties.Name -contains 'lazy_mode') {
    if ($config.lazy_mode -isnot [string] -or $config.lazy_mode -notin @('auto','on','off')) { throw 'Invalid lazy_mode.' }
    $cacheArgs += @('--lazy-mode', $config.lazy_mode)
}
if ($config.PSObject.Properties.Name -contains 'moe_cache_mib') {
    if (($config.moe_cache_mib -isnot [int] -and $config.moe_cache_mib -isnot [long]) -or $config.moe_cache_mib -lt 0) { throw 'Invalid moe_cache_mib.' }
    $cacheArgs += @('--moe-cache-mib', $config.moe_cache_mib)
}
if ($config.PSObject.Properties.Name -contains 'cpu_tensor_patterns') {
    if ($config.cpu_tensor_patterns -isnot [array] -or $config.cpu_tensor_patterns.Count -gt 32) { throw 'Invalid cpu_tensor_patterns.' }
    foreach ($pattern in $config.cpu_tensor_patterns) {
        if ($pattern -isnot [string] -or $pattern -cnotmatch '^[A-Za-z][A-Za-z0-9_.]{0,127}$') { throw 'Invalid CPU tensor pattern.' }
    }
    if ($config.cpu_tensor_patterns.Count) { $cacheArgs += @('-ot', (($config.cpu_tensor_patterns | ForEach-Object { $_ + '=CPU' }) -join ',')) }
}
if ($config.host -ne '127.0.0.1') { throw 'This bootstrap only permits loopback binding.' }
. (Join-Path $PSScriptRoot 'python-common.ps1')
$python = Get-ProjectPython -Root $root
if ($config.runtime_kind -eq "questwend") {
    & $python (Join-Path $PSScriptRoot "start-questwend.py") $ConfigFile $DeploymentId
    if ($LASTEXITCODE -ne 0) { throw "QuestWend launch failed." }
    exit 0
}
$availableMB = & $python -c 'import psutil; print(psutil.virtual_memory().available // 1048576)'
if ($LASTEXITCODE -ne 0) { throw 'RAM preflight failed. Run setup-python.ps1 first.' }
$minimumMB = if($config.min_available_ram_mb){[int]$config.min_available_ram_mb}else{4096}
if ([long]$availableMB -lt $minimumMB) { throw 'Insufficient available RAM; model remains stopped.' }
New-Item -ItemType Directory -Force (Join-Path $root 'state'),(Join-Path $root 'logs') | Out-Null
$exe = Join-Path $root $config.runtime_path
$env:PATH = "$(Split-Path $exe -Parent);$(Split-Path (Split-Path $exe -Parent) -Parent);$env:PATH"
if ($DeploymentId -and $DeploymentId -notmatch '^[a-z][a-z0-9-]{1,63}$') { throw 'Invalid deployment ID.' }
$stateDir = if ($DeploymentId) { Join-Path $root "state/deployments/$DeploymentId" } else { Join-Path $root 'state' }
$logDir = if ($DeploymentId) { Join-Path $root "logs/deployments/$DeploymentId" } else { Join-Path $root 'logs' }
New-Item -ItemType Directory -Force $stateDir,$logDir | Out-Null
$pidFile = Join-Path $stateDir 'model.pid'
if (Test-Path $pidFile) {
    $oldProcess = Get-Process -Id ([int](Get-Content $pidFile)) -ErrorAction SilentlyContinue
    if ($oldProcess -and $oldProcess.Path -eq $exe) { throw 'Project model is already running.' }
}
$model = Join-Path $root $config.model_path
$keyFile = Join-Path $root 'state/model-api-key.txt'
if (!(Test-Path $keyFile)) {
    $keyBytes = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($keyBytes) } finally { $rng.Dispose() }
    ([BitConverter]::ToString($keyBytes)).Replace('-','') | Set-Content $keyFile
}
if (!(Test-Path -LiteralPath $exe)) { throw 'Runtime missing. Install the selected node assets first.' }
if (!(Test-Path $model)) { throw 'Selected model is missing. Install the matching profile assets first.' }
$projector = $null
if ($config.mmproj_path) {
    $projector = Join-Path $root $config.mmproj_path
    if (!(Test-Path -LiteralPath $projector -PathType Leaf)) { throw 'Vision projector is missing.' }
}
$servedModel = [System.IO.Path]::GetFileNameWithoutExtension($model)
$kvType = if ($config.kv_cache_type) { [string]$config.kv_cache_type } else { 'q8_0' }
if ($kvType -notin @('f16', 'q8_0', 'q4_0')) { throw 'Unsupported KV cache type.' }
$argsList = @('-m', ('"' + $model + '"'), '--host', $config.host, '--port', $config.port,
    '-c', $config.context_size, '-ngl', $config.gpu_layers, '-np', $(if($config.parallel){$config.parallel}else{1}),
    '--fit', 'off', '-fa', 'on', '-ctk', $kvType, '-ctv', $kvType, '--alias', $servedModel, '--jinja',
    '--api-key-file', ('"' + $keyFile + '"'), '--cors-origins', 'http://127.0.0.1', '--no-agent', '--reasoning-budget', $(if($null -ne $config.reasoning_budget){$config.reasoning_budget}else{2048}),
    '--load-mode', $config.load_mode, '--cache-ram', $config.cache_ram_mb, '--ctx-checkpoints', $(if($null -ne $config.ctx_checkpoints){$config.ctx_checkpoints}else{1}),
    '-t', $config.threads, '-tb', $config.threads)
if ($null -ne $config.batch_size) { $argsList += @('--batch-size', $config.batch_size) }
if ($null -ne $config.ubatch_size) { $argsList += @('--ubatch-size', $config.ubatch_size) }
$argsList += $cacheArgs
if ($projector) { $argsList += @('--mmproj', ('"' + $projector + '"')) }
if ($null -ne $config.kv_use_unified) { $argsList += $(if ($config.kv_use_unified) { '-kvu' } else { '-no-kvu' }) }
if ($config.kv_use_unified -and $config.kv_unified_per_slot) { $argsList += @('--kv-unified-per-slot', $config.kv_unified_per_slot) }
if ($null -ne $config.kv_offload) { $argsList += $(if ($config.kv_offload) { '-kvo' } else { '-nkvo' }) }
if ($config.backend -eq 'cpu') { $argsList += @('--device', 'none') }
if ($null -ne $config.n_cpu_moe) { $argsList += @('--n-cpu-moe', $config.n_cpu_moe) }
if ($null -ne $config.spec_type) {
    if ($config.spec_type -notin @('none', 'draft-mtp')) { throw 'Unsupported profile speculative decoding mode.' }
    $argsList += @('--spec-type', $config.spec_type)
}
if ($null -ne $config.spec_draft_n_max) {
    if ($config.spec_type -ne 'draft-mtp' -or [int]$config.spec_draft_n_max -lt 1 -or [int]$config.spec_draft_n_max -gt 16) {
        throw 'MTP draft length requires draft-mtp and must be from 1 to 16.'
    }
    $argsList += @('--spec-draft-n-max', [int]$config.spec_draft_n_max)
}
if ($null -ne $config.mmproj_offload -and !$config.mmproj_offload) { $argsList += '--no-mmproj-offload' }
if ($null -ne $config.mmap_prefetch) {
    if ($config.mmap_prefetch -isnot [bool]) { throw 'mmap_prefetch must be a boolean.' }
    $env:LLAMA_MMAP_NO_PREFETCH = $(if ($config.mmap_prefetch) { '0' } else { '1' })
}
if ($null -ne $config.working_set_limit_mib) {
    if ($config.load_mode -ne 'mmap' -or
        ($config.working_set_limit_mib -isnot [long] -and $config.working_set_limit_mib -isnot [int]) -or
        [long]$config.working_set_limit_mib -lt 1) {
        throw 'Working-set limit requires positive MiB and mmap loading.'
    }
}
if ($config.no_content_logging) {
    if ($config.no_content_logging -isnot [bool]) { throw 'no_content_logging must be a boolean.' }
    # Disable native logging AND discard both OS streams, including diagnostics
    # written outside the native logger. Do not create a per-request log filter.
    $argsList += @('--log-disable', '--offline')
    $launch = @{ exe = $exe; root = $root; args = @($argsList | ForEach-Object {
        $arg = [string]$_
        if ($arg.StartsWith('"') -and $arg.EndsWith('"')) { $arg.Substring(1, $arg.Length - 2) } else { $arg }
    }) } | ConvertTo-Json -Depth 4 -Compress
    $launchCode = @'
import json, os, subprocess, sys
spec = json.load(sys.stdin)
environment = {key: value for key, value in os.environ.items()
               if not key.startswith(('LLAMA_LOG_', 'LLAMA_ARG_LOG_'))}
process = subprocess.Popen([spec['exe'], *spec['args']], cwd=spec['root'], env=environment,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           close_fds=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
print(process.pid)
'@
    $modelProcessId = $launch | & $python -c $launchCode
    if ($LASTEXITCODE -ne 0 -or $modelProcessId -notmatch '^\d+$') { throw 'Private model launch failed.' }
} else {
    $process = Start-Process -FilePath $exe -ArgumentList $argsList -WorkingDirectory $root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logDir 'model.stdout.log') -RedirectStandardError (Join-Path $logDir 'model.stderr.log')
    $modelProcessId = $process.Id
}
if ($null -ne $config.working_set_limit_mib) {
    $ownedProcess = Get-Process -Id $modelProcessId -ErrorAction Stop
    if ($ownedProcess.Path -ne $exe) { throw 'Launched model process identity differs.' }
    try {
        $limitCode = 'import sys; sys.path.insert(0, sys.argv[1]); from runtime_maintenance.process_memory import limit_working_set; limit_working_set(int(sys.argv[2]), int(sys.argv[3])*1048576)'
        $null = & $python -c $limitCode $root $modelProcessId $config.working_set_limit_mib
        if ($LASTEXITCODE -ne 0) { throw 'Model working-set limit failed.' }
    } catch {
        if (!$ownedProcess.HasExited) { $ownedProcess.Kill(); $null=$ownedProcess.WaitForExit(10000) }
        throw
    }
}
$modelProcessId | Set-Content $pidFile
Write-Output "Model process $modelProcessId started; health: http://127.0.0.1:$($config.port)/health"
