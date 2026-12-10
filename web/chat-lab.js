const byId = id => document.getElementById(id)
const state = { model: null, loadedSettings: null, configurations: [], runs: [], currentRun: null, download: null,
  machines: {}, busy: false, starting: false, configurationRequest: 0,
  modelRequest: 0, filesRequest: 0 }

async function api(path, body) {
  const response = await fetch('/api/lab' + path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: body === undefined ? {} : {'Content-Type': 'application/json'},
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store',
  })
  const data = await response.json()
  if (!response.ok) throw new Error(data.error?.message || 'Request failed')
  return data
}

function report(id, message, error = false) {
  const item = byId(id)
  item.textContent = message
  item.classList.toggle('lab-error', error)
}

function option(select, value, label) {
  const item = document.createElement('option')
  item.value = value
  item.textContent = label
  select.append(item)
}

function showFileListMessage(message) {
  const files = byId('lab-file')
  files.replaceChildren()
  option(files, '', message)
  const projector = byId('lab-mmproj')
  projector.replaceChildren()
  option(projector, '', 'None')
}

function updateLoadButton() {
  byId('lab-load-config').disabled = state.busy || !state.model || !byId('lab-config').value
}

function showModelSections(visible) {
  document.querySelector('.lab-grid').classList.toggle('has-model', visible)
  for (const id of ['lab-config-card', 'lab-benchmark-card', 'lab-publish-card']) {
    byId(id).hidden = !visible
  }
}

function forgetSelectedModel() {
  state.modelRequest++
  state.model = null
  state.loadedSettings = null
  showModelSections(false)
  byId('lab-model-info').textContent = ''
  report('lab-import-state', '')
  byId('lab-estimate').textContent = 'Inspect a model to see memory estimates.'
  refreshConfigurations()
}

function machineName(node) {
  return state.machines[node]?.label || (node === 'primary' ? 'Primary machine' : 'Secondary machine')
}

function applyThreadLimit() {
  const node = byId('lab-node').value
  const limit = state.machines[node]?.cpu?.logical
  const input = byId('lab-threads')
  if (!limit) {
    byId('lab-thread-limit').textContent = 'CPU count unavailable'
    return
  }
  input.max = limit
  if (Number(input.value) > limit) input.value = limit
  byId('lab-thread-limit').textContent = 'Maximum ' + limit + ' logical CPUs on ' + machineName(node)
}

async function refreshMachines() {
  const response = await fetch('/api/overview', {cache: 'no-store'})
  if (!response.ok) throw new Error('Machine inventory is unavailable')
  const overview = await response.json()
  const select = byId('lab-node')
  const previous = select.value
  for (const machine of overview.nodes || []) {
    const node = machine.remote ? 'secondary' : 'primary'
    state.machines[node] = machine
  }
  select.replaceChildren()
  for (const node of ['primary', 'secondary']) {
    const machine = state.machines[node]
    option(select, node, machine?.label || machineName(node))
  }
  select.value = previous
  applyThreadLimit()
}

async function refreshFiles(preferredName = byId('lab-file').value) {
  const node = byId('lab-node').value
  const request = ++state.filesRequest
  let data
  try {
    data = await api('/files?node=' + node)
  } catch (error) {
    if (request !== state.filesRequest || byId('lab-node').value !== node) return
    if (!state.model) showFileListMessage('Could not load models; retry Refresh')
    throw error
  }
  if (request !== state.filesRequest || byId('lab-node').value !== node) return
  displayFiles(node, data, preferredName)
}

function displayFiles(node, data, preferredName) {
  const select = byId('lab-file')
  select.replaceChildren()
  const weights = data.files.filter(item => item.kind === 'chat')
  option(select, '', weights.length ? 'Choose a chat GGUF file' : 'No chat GGUF files found')
  for (const file of weights) option(select, file.name, file.name + ' · ' + (file.size_bytes / 2**30).toFixed(2) + ' GiB')
  if (weights.some(item => item.name === preferredName)) select.value = preferredName
  const projector = byId('lab-mmproj')
  const previousProjector = projector.value
  projector.replaceChildren()
  option(projector, '', 'None')
  for (const file of data.files.filter(item => item.kind === 'projector')) {
    option(projector, file.name, file.name)
  }
  if (data.files.some(item => item.name === previousProjector)) projector.value = previousProjector
  byId('lab-runtime').value = node === 'primary' ? 'runtime/llama-server.exe' : 'runtime-2060/llama-server.exe'
  if (state.model && (state.model.node !== node || state.model.path !== 'models/' + select.value)) {
    forgetSelectedModel()
  }
}

function showModel() {
  const model = state.model
  if (!model) return
  showModelSections(true)
  if (state.busy) lockEditor(true)
  const meta = model.metadata || {}
  byId('lab-model-info').textContent =
    [meta.name || model.path, meta.architecture || 'Unknown architecture',
     (model.size_bytes / 2**30).toFixed(2) + ' GiB weights',
     'SHA-256 ' + model.sha256,
     meta.advertised_context ? 'Advertised context: ' + meta.advertised_context.toLocaleString() : 'Advertised context unknown']
      .join(' · ')
  if (meta.advertised_context && Number(byId('lab-context').value) > meta.advertised_context) {
    byId('lab-context').value = meta.advertised_context
  }
  updateContextSummary()
  estimate()
}

async function inspectSelectedModel(force = false) {
  const node = byId('lab-node').value
  const name = byId('lab-file').value
  if (!name) throw new Error('Select a chat GGUF first')
  if (!force && state.model?.node === node && state.model.path === 'models/' + name) return state.model
  if (force) forgetSelectedModel()
  const request = state.modelRequest
  report('lab-import-state', 'Hashing and reading GGUF metadata…')
  const model = await api('/models/import', {node, name})
  if (request !== state.modelRequest || byId('lab-node').value !== node ||
      byId('lab-file').value !== name) {
    throw new Error('Model selection changed while importing. Select the model again.')
  }
  state.model = model
  report('lab-import-state', 'Imported ' + name)
  showModel()
  return state.model
}

async function importFile() {
  try {
    await inspectSelectedModel(true)
    await refreshConfigurations()
    const currentAlias = state.configurations.find(config => config.alias &&
      config.node === state.model?.node && config.settings.model_path === state.model.path)
    if (currentAlias) {
      byId('lab-config').value = currentAlias.id
      await loadConfiguration()
    }
  } catch (error) {
    if (!error.message.startsWith('Model selection changed while importing')) {
      report('lab-import-state', error.message, true)
    }
  }
}

async function refreshFileList() {
  try {
    await refreshFiles()
    if (byId('lab-file').value && !state.model) await importFile()
  } catch (error) {
    report('lab-import-state', error.message, true)
  }
}

async function downloadModel() {
  const node = byId('lab-node').value
  try {
    state.download = await api('/models/download', {
      node, url: byId('lab-download-url').value.trim(),
      name: byId('lab-download-name').value.trim(),
    })
    showDownload()
    if (state.download.state === 'done') await selectDownloadedModel()
  } catch (error) {
    report('lab-download-progress', error.message, true)
  }
}

async function selectDownloadedModel() {
  const job = state.download
  if (job.node !== byId('lab-node').value) return
  await refreshFiles(job.name)
  if (byId('lab-file').value === job.name) await importFile()
}

function showDownload() {
  const job = state.download
  if (!job) return
  const percent = job.total_bytes ? ' · ' + Math.round(job.written_bytes / job.total_bytes * 100) + '%' : ''
  report('lab-download-progress',
    job.state + ' · ' + (job.written_bytes / 2**30).toFixed(2) + ' GiB' + percent +
    (job.error ? ' · ' + job.error : ''), job.state === 'failed')
}

function settings() {
  if (!state.model) throw new Error('Import a GGUF first')
  const integer = id => Number(byId(id).value)
  const perSlot = integer('lab-context')
  const slots = integer('lab-parallel')
  const unified = byId('lab-kv-unified').checked
  const value = {
    ...(state.loadedSettings || {}),
    model_path: state.model.path,
    runtime_path: byId('lab-runtime').value.trim(),
    context_size: perSlot * slots,
    parallel: slots,
    gpu_layers: integer('lab-gpu-layers'),
    kv_cache_type: byId('lab-kv').value,
    kv_offload: byId('lab-kv-location').value === 'gpu',
    kv_use_unified: unified,
    threads: integer('lab-threads'),
    reasoning_budget: integer('lab-reasoning'),
    load_mode: byId('lab-load-mode').value,
    cache_ram_mb: state.loadedSettings?.cache_ram_mb ?? 0,
    ctx_checkpoints: integer('lab-checkpoints'),
    backend: integer('lab-gpu-layers') === 0 ? 'cpu' : 'gpu',
    fit: state.loadedSettings?.fit ?? 'off',
    min_available_ram_mb: state.loadedSettings?.min_available_ram_mb ?? 1024,
  }
  if (byId('lab-cpu-moe').value !== '') value.n_cpu_moe = integer('lab-cpu-moe')
  else delete value.n_cpu_moe
  if (byId('lab-mmproj').value) value.mmproj_path = 'models/' + byId('lab-mmproj').value
  else delete value.mmproj_path
  if (unified) value.kv_unified_per_slot = perSlot
  else delete value.kv_unified_per_slot
  return value
}

function updateContextSummary() {
  const perSlot = Number(byId('lab-context').value)
  const slots = Number(byId('lab-parallel').value)
  const total = perSlot * slots
  byId('lab-context-summary').textContent =
    Number.isFinite(total) && total > 0
      ? perSlot.toLocaleString() + ' per slot × ' + slots +
        (slots === 1 ? ' slot = ' : ' slots = ') +
        total.toLocaleString() + ' total context tokens'
      : 'Enter a context size and slot count to see total context.'
}

function updateCurvePreview() {
  const preview = byId('lab-curve-preview')
  if (byId('lab-kind').value !== 'curve') {
    preview.textContent = ''
    return
  }
  const context = Number(byId('lab-context').value)
  const steps = Number(byId('lab-steps').value)
  const output = Number(byId('lab-output').value)
  const available = context - steps * output - 512
  if (!Number.isInteger(context) || !Number.isInteger(steps) ||
      !Number.isInteger(output) || steps < 2 || steps > 100 ||
      output < 1 || available < steps * 256) {
    preview.textContent = 'Enter a valid per-slot context, step count, and output size to see the first prompt size.'
    return
  }
  const first = Math.floor(available / steps)
  preview.textContent = 'First result arrives after roughly ' + first.toLocaleString() +
    ' prompt tokens are processed. The live status shows prefill progress before that result.' +
    (Number(byId('lab-checkpoints').value) === 0
      ? ' Checkpoints are off; this model may reprocess the whole prompt each turn.' : '')
}

function estimate() {
  updateCurvePreview()
  if (!state.model) return
  updateContextSummary()
  const context = Number(byId('lab-context').value)
  const fit = state.runs.filter(run => run.kind === 'fit' &&
    state.configurations.some(config => config.id === run.configuration_id &&
      config.model_sha256 === state.model.sha256))
  const points = fit.flatMap(run => run.result.steps || [])
    .filter(step => step.status === 'ready' && step.at_ready)
    .sort((a, b) => a.context - b.context)
  let suffix = 'Run a fit test to calibrate memory against context.'
  if (points.length >= 2) {
    const low = points[0], high = points.at(-1)
    const delta = high.context - low.context
    if (delta > 0) {
      const ramSlope = (low.at_ready.ram_available_mib - high.at_ready.ram_available_mib) / delta
      const gpuSlope = ((high.at_ready.gpu_used_mib || 0) - (low.at_ready.gpu_used_mib || 0)) / delta
      suffix = 'Measured slope: ' + (ramSlope * 1024).toFixed(1) +
        ' MiB RAM and ' + (gpuSlope * 1024).toFixed(1) +
        ' MiB VRAM per 1K context tokens. Estimate at ' + context.toLocaleString() +
        ': RAM change ' + Math.round((context - low.context) * ramSlope) +
        ' MiB, VRAM change ' + Math.round((context - low.context) * gpuSlope) +
        ' MiB from the ' + low.context.toLocaleString() + ' token load.'
    }
  }
  byId('lab-estimate').textContent = suffix
}

async function refreshConfigurations() {
  const request = ++state.configurationRequest
  const select = byId('lab-config')
  const previous = select.value
  const hash = state.model?.sha256
  select.replaceChildren()
  state.configurations = []
  updateLoadButton()
  if (!hash) {
    option(select, '', 'Inspect a model to see its saved settings')
    return
  }
  option(select, '', 'Loading settings for this model…')
  const data = await api('/configurations?model=' + encodeURIComponent(hash))
  if (request !== state.configurationRequest || state.model?.sha256 !== hash) return
  const configurations = [...(data.aliases || []), ...data.configurations]
    .filter(config => config.model_sha256 === hash)
  state.configurations = configurations
  select.replaceChildren()
  option(select, '', configurations.length ? 'Choose an alias or saved settings' :
    'No alias or saved settings for this model')
  for (const config of configurations) {
    const slots = config.settings.parallel || 1
    const label = (config.alias ? 'Live alias: ' + config.alias : 'Saved #' + config.id) +
      ' | ' + machineName(config.node) + ' | ' +
      (config.settings.model || config.settings.model_path.split('/').at(-1)) +
      ' | ' + Math.floor(config.settings.context_size / slots).toLocaleString() + ' ctx/slot' +
      ' | ' + slots + ' slot' + (slots === 1 ? '' : 's')
    option(select, config.id, label)
  }
  if (configurations.some(item => String(item.id) === previous)) select.value = previous
  updateLoadButton()
}

async function saveConfiguration() {
  try {
    await inspectSelectedModel()
    const config = await api('/configurations', {
      node: byId('lab-node').value, model_sha256: state.model.sha256, settings: settings(),
    })
    report('lab-config-state', 'Saved configuration #' + config.id)
    await refreshConfigurations()
    byId('lab-config').value = config.id
    updateLoadButton()
  } catch (error) {
    report('lab-config-state', error.message, true)
  }
}

function selectedConfig() {
  const id = byId('lab-config').value
  const config = state.configurations.find(item => String(item.id) === id)
  if (!config || !state.model || config.model_sha256 !== state.model.sha256) {
    throw new Error('Select an alias or saved settings for the inspected model')
  }
  return config
}

function applyEditorSettings(profile) {
  const perSlot = profile.context_size / (profile.parallel || 1)
  if (!Number.isInteger(perSlot)) {
    throw new Error('This profile has a total context that cannot be divided evenly across slots')
  }
  const fields = {
    'lab-parallel': 'parallel',
    'lab-gpu-layers': 'gpu_layers', 'lab-kv': 'kv_cache_type',
    'lab-threads': 'threads', 'lab-cpu-moe': 'n_cpu_moe',
    'lab-checkpoints': 'ctx_checkpoints',
    'lab-reasoning': 'reasoning_budget', 'lab-load-mode': 'load_mode',
    'lab-runtime': 'runtime_path',
  }
  const defaults = {'lab-kv': 'q8_0', 'lab-cpu-moe': '', 'lab-checkpoints': 8,
    'lab-reasoning': -1, 'lab-load-mode': 'auto'}
  for (const [id, field] of Object.entries(fields)) {
    byId(id).value = profile[field] ?? defaults[id] ?? byId(id).value
  }
  byId('lab-context').value = perSlot
  byId('lab-kv-unified').checked = profile.kv_use_unified === true
  byId('lab-kv-location').value = profile.kv_offload === false ? 'ram' : 'gpu'
  const projector = profile.mmproj_path?.split('/').at(-1) || ''
  const projectors = byId('lab-mmproj')
  if (projector && !Array.from(projectors.options).some(item => item.value === projector)) {
    option(projectors, projector, projector + ' (from profile)')
  }
  projectors.value = projector
  state.loadedSettings = {...profile}
  applyThreadLimit()
  estimate()
  if (byId('lab-raw-settings').open) refreshRawJson()
}

function refreshRawJson() {
  byId('lab-raw-json').value = JSON.stringify(settings(), null, 2)
  report('lab-raw-state', '')
}

function applyRawJson() {
  try {
    if (!state.model) throw new Error('Choose a model first')
    const profile = JSON.parse(byId('lab-raw-json').value)
    if (!profile || typeof profile !== 'object' || Array.isArray(profile)) {
      throw new Error('Runtime settings must be a JSON object')
    }
    if (profile.model_path !== state.model.path) {
      throw new Error('The model path must match the selected GGUF')
    }
    if (!Number.isInteger(profile.context_size) || profile.context_size < 1024 ||
        !Number.isInteger(profile.parallel) || profile.parallel < 1 ||
        profile.context_size < profile.parallel * 1024 ||
        profile.context_size % profile.parallel !== 0) {
      throw new Error('Context and parallel slots must be valid integers')
    }
    if (profile.mmproj_path && !profile.mmproj_path.startsWith('models/')) {
      throw new Error('Vision projector must be in the models directory')
    }
    applyEditorSettings(profile)
    refreshRawJson()
    report('lab-raw-state', 'Applied JSON to the editor. Tests and saving use these settings.')
  } catch (error) {
    report('lab-raw-state', error.message, true)
  }
}

async function loadConfiguration() {
  const loadButton = byId('lab-load-config')
  loadButton.disabled = true
  try {
    const config = selectedConfig()
    const selection = state.modelRequest
    const targetName = config.settings.model_path.split('/').at(-1)
    if (config.node !== state.model.node || config.settings.model_path !== state.model.path) {
      report('lab-config-state', 'Checking the saved model on ' + machineName(config.node) + '…')
      const files = await api('/files?node=' + config.node)
      if (!files.files.some(file => file.kind === 'chat' && file.name === targetName)) {
        throw new Error('The saved model file is unavailable on ' + machineName(config.node))
      }
      const model = await api('/models/import', {node: config.node, name: targetName})
      if (model.sha256 !== config.model_sha256) {
        throw new Error('The model file no longer matches the saved configuration hash')
      }
      if (selection !== state.modelRequest) {
        throw new Error('Model selection changed while loading saved settings')
      }
      state.filesRequest++
      state.modelRequest++
      byId('lab-node').value = config.node
      state.model = model
      displayFiles(config.node, files, targetName)
      showModel()
    }
    applyEditorSettings(config.settings)
    report('lab-config-state', 'Loaded ' + (config.alias ? 'live alias ' + config.alias :
      'configuration #' + config.id) + ' into the editor')
  } catch (error) {
    report('lab-config-state', error.message, true)
  } finally {
    updateLoadButton()
  }
}

function testOptions(value, kind) {
  const options = {output_tokens: Number(byId('lab-output').value)}
  if (kind === 'fit') {
    options.max_context = state.model?.metadata?.advertised_context
    if (!options.max_context) throw new Error('This GGUF does not advertise a maximum chat context')
    options.min_ram_mib = Number(byId('lab-ram-floor').value)
    options.min_vram_mib = Number(byId('lab-vram-floor').value)
  } else if (kind === 'curve') {
    options.steps = Number(byId('lab-steps').value)
  }
  return options
}

async function runBenchmark(kind) {
  const banner = byId('lab-run-banner')
  const previous = {text: byId('lab-run-state').textContent,
    status: banner.dataset.state, busy: state.busy}
  let accepted = false
  state.starting = true
  lockEditor(true)
  banner.dataset.state = 'reserving'
  report('lab-run-state', 'Preparing ' + kind + ' test…')
  try {
    report('lab-run-feedback', '')
    await inspectSelectedModel()
    const draft = settings()
    const run = await api('/benchmarks', {
      node: byId('lab-node').value, model_sha256: state.model.sha256,
      settings: draft, kind, options: testOptions(draft, kind),
    })
    accepted = true
    state.starting = false
    state.currentRun = run.id
    showRun(run)
    await Promise.all([refreshConfigurations(), refreshHistory()])
  } catch (error) {
    state.starting = false
    if (!accepted) {
      report('lab-run-state', previous.text)
      banner.dataset.state = previous.status
      lockEditor(previous.busy)
    }
    report('lab-run-feedback', error.message, true)
  }
}

async function cancelBenchmark() {
  if (!state.currentRun) return
  try {
    report('lab-run-feedback', 'Cancellation requested. Stopping the test and releasing its resources…')
    showRun(await api('/runs/' + state.currentRun + '/cancel', {}))
  } catch (error) {
    report('lab-run-feedback', error.message, true)
  }
}

function addCell(row, value) {
  const cell = document.createElement('td')
  cell.textContent = value === null || value === undefined ? '—' : String(value)
  row.append(cell)
}

function runIsBusy(run) {
  return ['queued', 'reserving', 'running', 'cancelling', 'restoring', 'releasing'].includes(run.state)
}

function lockEditor(locked) {
  state.busy = locked
  for (const selector of ['#lab-model-card', '#lab-config-card',
                          '#lab-benchmark-controls', '#lab-publish-card']) {
    const disabled = locked && (selector !== '#lab-model-card' || !!state.model)
    for (const field of document.querySelectorAll(selector + ' input, ' + selector +
                                                   ' select, ' + selector + ' textarea, ' +
                                                   selector + ' button')) {
      if (field.id !== 'lab-cancel') field.disabled = disabled
    }
  }
  updateLoadButton()
}

function resultColumns(kind) {
  function memoryCapacity(step, usedPeak, freePeak, usedReady, freeReady,
    totalField, freeLabel) {
    const peaks = step.peaks || {}
    const ready = step.at_ready || {}
    const used = peaks[usedPeak] ?? ready[usedReady]
    const total = peaks[totalField] ?? ready[totalField]
    const free = peaks[freePeak] ?? ready[freeReady] ??
      (total != null && used != null ? total - used : null)
    const format = value => value == null ? '—' : Number(value).toLocaleString()
    return format(used) + ' used · ' + format(free) + ' ' + freeLabel +
      ' · ' + format(total) + ' total'
  }
  const ram = step => memoryCapacity(step, 'max_ram_used_mib',
    'min_ram_available_mib', 'ram_used_mib', 'ram_available_mib', 'ram_total_mib',
    'available')
  const pagefile = step => memoryCapacity(step, 'max_pagefile_used_mib',
    'min_pagefile_free_mib', 'pagefile_used_mib', 'pagefile_free_mib',
    'pagefile_total_mib', 'free')
  const gpu = step => memoryCapacity(step, 'max_gpu_used_mib',
    'min_gpu_free_mib', 'gpu_used_mib', 'gpu_free_mib', 'gpu_total_mib', 'free')
  if (kind === 'fit') return [
    ['Context', step => step.context], ['Fits', step => step.fits === undefined ? '—' : step.fits ? 'Yes' : 'No'],
    ['Load s', step => step.load_seconds], ['RAM (MiB)', ram],
    ['Pagefile (MiB)', pagefile], ['VRAM (MiB)', gpu],
    ['Error', step => step.error],
  ]
  if (kind === 'parallel') return [
    ['Slots', step => step.slots], ['Combined t/s', step => step.combined_wall_tps],
    ['Per request t/s', step => step.per_request_wall_tps],
    ['Avg prefill t/s', step => {
      const rates = (step.requests || []).map(request => request.prefill_tps)
        .filter(rate => Number.isFinite(rate))
      return rates.length ? (rates.reduce((sum, rate) => sum + rate, 0) / rates.length).toFixed(1) : null
    }],
    ['RAM (MiB)', ram], ['Pagefile (MiB)', pagefile], ['VRAM (MiB)', gpu],
  ]
  return [
    ['Context', step => step.target_tokens], ['Cached', step => step.cached_tokens],
    ['New prefill', step => step.new_prefill_tokens], ['TTFT s', step => step.ttft_seconds],
    ['Prefill t/s', step => step.prefill_tps], ['Gen t/s', step => step.generation_tps],
    ['RAM (MiB)', ram],
    ['Pagefile (MiB)', pagefile], ['VRAM (MiB)', gpu],
  ]
}

function renderResultsTable(table, run) {
  const columns = resultColumns(run.kind)
  const head = table.querySelector('thead')
  const body = table.querySelector('tbody')
  head.replaceChildren()
  body.replaceChildren()
  const header = document.createElement('tr')
  for (const [label] of columns) {
    const cell = document.createElement('th')
    cell.textContent = label
    header.append(cell)
  }
  head.append(header)
  for (const step of run.result?.steps || []) {
    const row = document.createElement('tr')
    for (const [, read] of columns) addCell(row, read(step))
    body.append(row)
  }
  if (!body.children.length) {
    const row = document.createElement('tr')
    const cell = document.createElement('td')
    cell.colSpan = columns.length
    cell.textContent = runIsBusy(run) ? 'Waiting for the first measurement…' : 'No completed measurements'
    row.append(cell)
    body.append(row)
  }
}

function completedFitSummary(result) {
  const loads = result.steps?.length || 0
  if (result.best_context && result.upper_failure_context) {
    return 'Largest tested fit: ' + result.best_context.toLocaleString() +
      ' · smallest failure: ' + result.upper_failure_context.toLocaleString() +
      ' · gap: ' + result.remaining_gap_tokens.toLocaleString() +
      ' tokens · ' + loads + ' loads'
  }
  if (result.best_context) {
    return 'Advertised maximum fits: ' + result.best_context.toLocaleString() +
      ' context · ' + loads + ' load' + (loads === 1 ? '' : 's')
  }
  if (result.upper_failure_context) {
    return 'No fitting context found; ' + result.upper_failure_context.toLocaleString() +
      ' context failed · ' + loads + ' loads'
  }
  return 'No completed measurements'
}

function showRun(run) {
  state.currentRun = run.id
  const steps = run.result?.steps || []
  const progress = (run.kind === 'fit' && run.state === 'done' &&
    completedFitSummary(run.result || {})) ||
    (run.result?.current_context && 'Trying ' + run.result.current_context.toLocaleString() + ' context') ||
    (run.result?.current_prefill_tokens != null && 'Prefilled ' +
      run.result.current_prefill_tokens.toLocaleString() + ' tokens while measuring ' +
      run.result.current_target.toLocaleString() + ' context') ||
    (run.result?.current_target && 'Measuring ' + run.result.current_target.toLocaleString() + ' context') ||
    (run.result?.current_slots && 'Measuring ' + run.result.current_slots + ' parallel slots') ||
    (['restoring', 'releasing'].includes(run.state) && 'Releasing test reservation') ||
    (run.state === 'cancelling' && 'Stopping the current model load') ||
    (run.state === 'running' && 'Loading the model') || run.state
  report('lab-run-state', '#' + run.id + ' · ' + run.kind + ' · ' + progress +
    ' · ' + steps.length + ' completed step' + (steps.length === 1 ? '' : 's') +
    (run.error ? ' · ' + run.error : ''), run.state === 'failed')
  byId('lab-run-banner').dataset.state = run.state
  byId('lab-cancel').hidden = !['queued', 'reserving', 'running'].includes(run.state)
  lockEditor(runIsBusy(run))
  renderResultsTable(byId('lab-results'), run)
}

async function openRunDialog(run) {
  try {
    const config = state.configurations.find(item => item.id === run.configuration_id) ||
      await api('/configurations/' + run.configuration_id)
    const panel = byId('lab-dialog-content')
    panel.replaceChildren()
    byId('lab-dialog-title').textContent = 'Test #' + run.id + ' · ' + run.kind
    const summary = document.createElement('p')
    summary.className = 'lab-muted'
    summary.textContent = [run.state, machineName(config.node), config.settings.model_path,
      config.settings.context_size.toLocaleString() + ' context',
      (config.settings.parallel || 1) + ' slots',
      (run.result?.steps?.length || 0) + ' completed steps'].join(' · ')
    panel.append(summary)
    if (run.error) {
      const error = document.createElement('p')
      error.className = 'lab-error'
      error.textContent = run.error
      panel.append(error)
    }
    const table = document.createElement('table')
    table.innerHTML = '<thead></thead><tbody></tbody>'
    const wrap = document.createElement('div')
    wrap.className = 'lab-table-wrap'
    wrap.append(table)
    panel.append(wrap)
    renderResultsTable(table, run)
    const details = document.createElement('details')
    const title = document.createElement('summary')
    title.textContent = 'Configuration, test options, and complete result data'
    const raw = document.createElement('pre')
    raw.textContent = JSON.stringify({configuration: config, options: run.options,
      result: run.result, created_utc: run.created_utc, updated_utc: run.updated_utc}, null, 2)
    details.append(title, raw)
    panel.append(details)
    byId('lab-run-dialog').showModal()
  } catch (error) {
    report('lab-run-feedback', error.message, true)
  }
}

async function refreshHistory() {
  const data = await api('/runs')
  state.runs = data.runs
  const panel = byId('lab-history')
  panel.replaceChildren()
  for (const run of data.runs.slice(0, 30)) {
    const button = document.createElement('button')
    button.type = 'button'
    button.textContent = '#' + run.id + ' · ' + run.kind + ' · ' + run.state +
      ' · config #' + run.configuration_id + ' · ' + (run.result?.steps?.length || 0) + ' steps'
    button.addEventListener('click', () => openRunDialog(run))
    panel.append(button)
  }
  const active = data.runs.find(run => runIsBusy(run))
  if (!state.starting && active &&
      (!state.currentRun || !data.runs.some(run => run.id === state.currentRun && runIsBusy(run)))) {
    report('lab-run-feedback', 'This test continues after a reload. Editing is available when cleanup finishes.')
    showRun(active)
  }
  if (!state.starting && !active && state.busy && state.currentRun) {
    const finished = data.runs.find(run => run.id === state.currentRun)
    if (finished) showRun(finished)
  }
  estimate()
}

async function refreshIcons() {
  const data = await api('/icons')
  const select = byId('lab-icon')
  const previous = select.value
  select.replaceChildren()
  option(select, '', 'Placeholder')
  for (const name of data.icons) option(select, name, name)
  select.value = previous
}

async function uploadIcon() {
  const file = byId('lab-icon-file').files[0]
  if (!file) return
  if (file.type !== 'image/png' || file.size > 2 * 1024 * 1024) {
    report('lab-publish-state', 'Choose a PNG under 2 MiB', true)
    return
  }
  try {
    const bytes = new Uint8Array(await file.arrayBuffer())
    let text = ''
    for (const byte of bytes) text += String.fromCharCode(byte)
    const name = file.name.toLowerCase().replace(/[^a-z0-9-]/g, '-').replace(/-png$/, '') + '.png'
    await api('/icons', {name, png_base64: btoa(text)})
    await refreshIcons()
    byId('lab-icon').value = name
    report('lab-publish-state', 'Icon uploaded: ' + name)
  } catch (error) {
    report('lab-publish-state', error.message, true)
  }
}

async function publish() {
  try {
    await inspectSelectedModel()
    const alias = byId('lab-alias').value.trim()
    const result = await api('/publish', {
      node: byId('lab-node').value, model_sha256: state.model.sha256,
      settings: settings(), alias,
      description: byId('lab-description').value.trim() || undefined,
      sprite: byId('lab-icon').value || undefined,
      default: byId('lab-default').checked,
    })
    report('lab-publish-state', 'Published ' + result.alias + ' using configuration #' + result.tested_configuration_id)
    await refreshConfigurations()
  } catch (error) {
    report('lab-publish-state', error.message, true)
  }
}

async function poll() {
  try {
    if (state.currentRun && !state.starting) {
      const run = await api('/runs/' + state.currentRun)
      showRun(run)
    }
    if (state.download && !['done', 'failed'].includes(state.download.state)) {
      state.download = await api('/downloads/' + state.download.id)
      showDownload()
      if (state.download.state === 'done') await selectDownloadedModel()
    }
    await refreshHistory()
    report('lab-connection', 'Connected')
  } catch (error) {
    report('lab-connection', error.message, true)
  }
}

window.addEventListener('beforeunload', event => {
  if (!state.starting && !state.busy) return
  event.preventDefault()
  event.returnValue = ''
})

byId('lab-node').addEventListener('change', () => {
  forgetSelectedModel()
  showFileListMessage('Loading models on ' + machineName(byId('lab-node').value) + '…')
  applyThreadLimit()
  refreshFiles('').catch(error => report('lab-import-state', error.message, true))
})
byId('lab-file').addEventListener('change', () => {
  if (byId('lab-file').value) importFile()
  else forgetSelectedModel()
})
byId('lab-config').addEventListener('change', updateLoadButton)
byId('lab-refresh-files').addEventListener('click', refreshFileList)
byId('lab-download').addEventListener('click', downloadModel)
byId('lab-save-config').addEventListener('click', saveConfiguration)
byId('lab-load-config').addEventListener('click', loadConfiguration)
byId('lab-raw-settings').addEventListener('toggle', () => {
  if (byId('lab-raw-settings').open && state.model) refreshRawJson()
})
byId('lab-refresh-json').addEventListener('click', refreshRawJson)
byId('lab-apply-json').addEventListener('click', applyRawJson)
byId('lab-fit').addEventListener('click', () => runBenchmark('fit'))
byId('lab-run').addEventListener('click', () => runBenchmark(byId('lab-kind').value))
byId('lab-cancel').addEventListener('click', cancelBenchmark)
byId('lab-dialog-close').addEventListener('click', () => byId('lab-run-dialog').close())
byId('lab-icon-file').addEventListener('change', uploadIcon)
byId('lab-publish').addEventListener('click', publish)
for (const id of ['lab-context', 'lab-parallel']) byId(id).addEventListener('input', estimate)
for (const id of ['lab-kv', 'lab-kv-location', 'lab-kv-unified']) byId(id).addEventListener('change', estimate)
for (const id of ['lab-steps', 'lab-output']) byId(id).addEventListener('input', updateCurvePreview)
byId('lab-checkpoints').addEventListener('input', updateCurvePreview)
byId('lab-kind').addEventListener('change', updateCurvePreview)
updateCurvePreview()
showFileListMessage('Loading chat GGUF files…')
Promise.all([refreshMachines().then(refreshFiles), refreshConfigurations(), refreshIcons(), refreshHistory()])
  .then(() => report('lab-connection', 'Connected'))
  .catch(error => report('lab-connection', error.message, true))
setInterval(poll, 3000)
