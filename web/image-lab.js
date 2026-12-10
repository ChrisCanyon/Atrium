const byId = id => document.getElementById(id)
const state = {deployments: [], runs: [], currentRun: null, starting: false}
const activeStates = new Set(['queued', 'warming', 'running', 'cancelling'])

async function api(path, body) {
  const response = await fetch('/api/lab/image' + path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: body === undefined ? {} : {'Content-Type': 'application/json'},
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store',
  })
  const text = await response.text()
  let value
  try {
    value = JSON.parse(text)
  } catch {
    throw new Error(response.ok ? 'Invalid Image Lab response' : text || 'Image Lab control service unavailable')
  }
  if (!response.ok) throw new Error(value.error?.message || 'Request failed')
  return value
}

function feedback(message, error = false) {
  byId('image-feedback').textContent = message
  byId('image-feedback').classList.toggle('lab-error', error)
}

function machine(node) {
  return node === 'primary' ? 'Primary node' : 'Secondary node'
}

function time(seconds) {
  return typeof seconds === 'number' ? seconds.toFixed(2) + ' s' : '—'
}

function selectedDeployment() {
  return state.deployments.find(item => item.alias === byId('image-alias').value)
}

function addText(parent, tag, content, className) {
  const item = document.createElement(tag)
  item.textContent = content
  if (className) item.className = className
  parent.append(item)
  return item
}

function showDeployment() {
  const target = byId('image-deployment')
  target.replaceChildren()
  const item = selectedDeployment()
  byId('image-enhance-option').hidden = !item?.supports_prompt_enhancement
  if (!item) {
    target.textContent = 'No image service selected.'
    return
  }
  addText(target, 'strong', item.model)
  addText(target, 'div', machine(item.node) + ' · ' + item.deployment)
  addText(target, 'div', item.description)
  addText(target, 'div', 'Profile SHA-256: ' + item.profile_sha256)
  if (item.largest_verified_square) {
    addText(target, 'div', 'Largest verified square in Image Lab: ' + item.largest_verified_square + 'px')
  }
  if (item.smallest_failed_square) {
    addText(target, 'div', 'Smallest failed square in Image Lab: ' + item.smallest_failed_square + 'px')
  }
  if (item.alternates.length) {
    addText(target, 'div', 'This alias has alternate deployments. Select or create an alias with one deployment to benchmark it.', 'lab-error')
  }
  const details = document.createElement('details')
  addText(details, 'summary', 'Launch profile')
  addText(details, 'pre', JSON.stringify(item.profile, null, 2))
  target.append(details)
  const running = state.runs.some(run => run.id === state.currentRun && activeStates.has(run.state))
  byId('image-start').disabled = state.starting || running || Boolean(item.alternates.length)
}

async function loadDeployments() {
  const response = await api('/deployments')
  state.deployments = response.deployments
  const select = byId('image-alias')
  const prior = select.value
  select.replaceChildren()
  for (const item of state.deployments) {
    const option = document.createElement('option')
    option.value = item.alias
    option.textContent = item.alias + ' · ' + item.model + ' · ' + machine(item.node)
    select.append(option)
  }
  if (state.deployments.some(item => item.alias === prior)) select.value = prior
  showDeployment()
}

function imageButton(run, step) {
  const button = document.createElement('button')
  button.type = 'button'
  button.textContent = 'View'
  button.addEventListener('click', () => showImage(run, step))
  return button
}

function appendSteps(table, run) {
  table.replaceChildren()
  for (const step of run.result.steps || []) {
    const row = document.createElement('tr')
    for (const value of [step.size + '×' + step.size, String(step.repetition), time(step.seconds),
      step.status === 'success' ? 'Completed' : step.error + (step.diagnostic ? ' · ' + step.diagnostic : '')]) {
      addText(row, 'td', value)
    }
    const imageCell = document.createElement('td')
    if (step.image) imageCell.append(imageButton(run, step))
    row.append(imageCell)
    table.append(row)
  }
}

function summary(run) {
  const good = (run.result.steps || []).filter(step => step.status === 'success')
  const bad = (run.result.steps || []).find(step => step.status === 'failed')
  const warmup = run.result.warmup_seconds === null ? 'Warmup pending' :
    'Warmup request: ' + time(run.result.warmup_seconds)
  const limit = good.length ? 'Largest verified square: ' + Math.max(...good.map(step => step.size)) + 'px' :
    'No completed sizes yet'
  const enhancement = run.specification.enhance_prompt === undefined ? 'Prompt enhancement: alias default' :
    'Prompt enhancement: ' + (run.specification.enhance_prompt ? 'on' : 'off')
  return [run.specification.model + ' on ' + machine(run.specification.node), enhancement, warmup, limit,
    bad ? 'First failure at ' + bad.size + 'px: ' + bad.error : null, run.error].filter(Boolean).join(' · ')
}

function showRun(run) {
  state.currentRun = run.id
  const banner = byId('image-banner')
  banner.dataset.state = run.state
  byId('image-state').textContent = 'Run #' + run.id + ' · ' + run.state +
    (run.state === 'warming' ? ' · loading and warming the first size' : '')
  byId('image-summary').textContent = summary(run)
  appendSteps(byId('image-steps'), run)
  const active = activeStates.has(run.state)
  byId('image-cancel').hidden = !active
  byId('image-cancel').disabled = run.state === 'cancelling'
  byId('image-start').disabled = state.starting || active || Boolean(selectedDeployment()?.alternates.length)
}

function showImage(run, step) {
  const dialog = byId('image-run-dialog')
  byId('image-dialog-title').textContent = run.specification.model + ' · ' + step.size + '×' + step.size
  const content = byId('image-dialog-content')
  content.replaceChildren()
  addText(content, 'p', 'Run #' + run.id + ' · ' + machine(run.specification.node) +
    ' · client time ' + time(step.seconds) + ' · ' + (step.bytes / 1048576).toFixed(1) + ' MiB PNG')
  const picture = document.createElement('img')
  picture.src = '/api/image-lab/runs/' + run.id + '/' + step.image
  picture.alt = 'Generated test image at ' + step.size + ' pixels square'
  picture.className = 'image-lab-preview'
  content.append(picture)
  if (!dialog.open) dialog.showModal()
}

function showDetails(run) {
  const dialog = byId('image-run-dialog')
  byId('image-dialog-title').textContent = 'Image benchmark #' + run.id
  const content = byId('image-dialog-content')
  content.replaceChildren()
  addText(content, 'p', summary(run))
  addText(content, 'p', 'Prompt: ' + run.specification.prompt)
  addText(content, 'p', 'Prompt enhancement: ' + (run.specification.enhance_prompt === undefined ?
    'alias default (not recorded for this run)' : run.specification.enhance_prompt ? 'on' : 'off'))
  addText(content, 'p', 'Sizes: ' + run.specification.sizes.join(', ') + 'px · ' +
    run.specification.repetitions + ' repetition(s) per size')
  const table = document.createElement('table')
  table.className = 'image-lab-detail-table'
  const head = document.createElement('tr')
  for (const name of ['Size', 'Try', 'Client time', 'Result', 'Image']) addText(head, 'th', name)
  table.append(head)
  const body = document.createElement('tbody')
  appendSteps(body, run)
  table.append(body)
  content.append(table)
  const details = document.createElement('details')
  addText(details, 'summary', 'Exact launch profile and fingerprint')
  addText(details, 'pre', 'SHA-256 ' + run.specification.profile_sha256 + '\n' +
    JSON.stringify(run.specification.profile, null, 2))
  content.append(details)
  if (!dialog.open) dialog.showModal()
}

function showHistory() {
  const target = byId('image-history')
  target.replaceChildren()
  if (!state.runs.length) {
    target.textContent = 'No saved image benchmarks yet.'
    return
  }
  for (const run of state.runs) {
    const button = document.createElement('button')
    button.type = 'button'
    const completed = (run.result.steps || []).filter(step => step.status === 'success')
    const largest = completed.length ? Math.max(...completed.map(step => step.size)) + 'px verified' : 'No size verified'
    button.textContent = '#' + run.id + ' · ' + run.specification.alias + ' · ' +
      machine(run.specification.node) + ' · ' + run.state + ' · ' + largest
    button.addEventListener('click', () => showDetails(run))
    target.append(button)
  }
}

async function loadBaseline() {
  const baseline = await api('/baseline')
  const target = byId('image-baseline')
  target.replaceChildren()
  const table = document.createElement('table')
  const head = document.createElement('thead')
  const row = document.createElement('tr')
  for (const label of ['Model', 'Machine', 'Profile', 'Square size', 'CLI time', 'Result']) {
    addText(row, 'th', label)
  }
  head.append(row)
  table.append(head)
  const body = document.createElement('tbody')
  for (const item of baseline.rows) {
    const line = document.createElement('tr')
    for (const value of [item.model, item.machine, item.profile, item.size_px + 'px',
      item.client_seconds ? item.client_seconds + ' s' : '—',
      item.result === 'success' ? 'Completed' : 'Failed: ' + item.failure]) {
      addText(line, 'td', value)
    }
    body.append(line)
  }
  table.append(body)
  target.append(table)
  addText(target, 'p', 'Source: ' + baseline.source, 'lab-muted')
}

async function refreshRuns() {
  const response = await api('/runs')
  state.runs = response.runs
  const active = state.runs.find(run => activeStates.has(run.state))
  const selected = state.runs.find(run => run.id === state.currentRun) || active || state.runs[0]
  if (selected) showRun(selected)
  showHistory()
}

async function start() {
  state.starting = true
  byId('image-start').disabled = true
  feedback('Starting benchmark…')
  try {
    const request = {
      alias: byId('image-alias').value,
      sizes: byId('image-sizes').value,
      prompt: byId('image-prompt').value,
      repetitions: Number(byId('image-repetitions').value),
      stop_on_failure: byId('image-stop-on-failure').checked,
    }
    if (!byId('image-enhance-option').hidden) {
      request.enhance_prompt = byId('image-enhance-prompt').checked
    }
    const run = await api('/benchmarks', request)
    state.currentRun = run.id
    showRun(run)
    feedback('Run #' + run.id + ' started. Warmup loads the model if needed.')
    await refreshRuns()
  } catch (error) {
    feedback(error.message, true)
  } finally {
    state.starting = false
    byId('image-start').disabled = Boolean(selectedDeployment()?.alternates.length) ||
      state.runs.some(run => run.id === state.currentRun && activeStates.has(run.state))
  }
}

async function cancel() {
  if (!state.currentRun) return
  try {
    const run = await api('/runs/' + state.currentRun + '/cancel', {})
    showRun(run)
    feedback('Cancellation requested. The current image request will finish first.')
  } catch (error) {
    feedback(error.message, true)
  }
}

async function poll() {
  try {
    await refreshRuns()
    byId('image-connection').textContent = 'Connected'
    byId('image-connection').classList.add('online')
  } catch (error) {
    byId('image-connection').textContent = error.message
    byId('image-connection').classList.remove('online')
  }
}

byId('image-alias').addEventListener('change', showDeployment)
byId('image-small-preset').addEventListener('click', () => { byId('image-sizes').value = '512,768,1024' })
byId('image-large-preset').addEventListener('click', () => { byId('image-sizes').value = '1024,1536,2048,3072,4096' })
byId('image-start').addEventListener('click', start)
byId('image-cancel').addEventListener('click', cancel)
byId('image-dialog-close').addEventListener('click', () => byId('image-run-dialog').close())
Promise.all([loadDeployments(), refreshRuns(), loadBaseline()])
  .then(() => { byId('image-connection').textContent = 'Connected'; byId('image-connection').classList.add('online') })
  .catch(error => { byId('image-connection').textContent = error.message; feedback(error.message, true) })
setInterval(poll, 3000)
