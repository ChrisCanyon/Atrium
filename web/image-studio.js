const ids = ['createTab', 'editTab', 'model', 'modelNote', 'uploadBlock', 'source',
  'sourcePreview', 'prompt', 'size', 'sizeNote', 'submit', 'status', 'resultPanel',
  'placeholder', 'resultImage', 'download', 'enhancedBlock', 'enhancedPrompt',
  'enhanceOption', 'enhancePrompt']
const elements = Object.fromEntries(ids.map(id => [id, document.getElementById(id)]))
let mode = 'create'
let aliases = []

function status(message) { elements.status.textContent = message }
function delay(milliseconds) { return new Promise(resolve => setTimeout(resolve, milliseconds)) }

async function api(path, body) {
  const response = await fetch('/api/image-studio/' + path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: body === undefined ? {} : {'Content-Type': 'application/json'},
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store',
  })
  const result = await response.json()
  if (!response.ok) throw new Error(result.error || 'Image request failed')
  return result
}

function setMode(next) {
  mode = next
  elements.createTab.classList.toggle('selected', mode === 'create')
  elements.editTab.classList.toggle('selected', mode === 'edit')
  elements.uploadBlock.hidden = mode !== 'edit'
  elements.sizeNote.textContent = mode === 'edit' ? 'Approximate size; editing keeps the source image aspect ratio.' : ''
  elements.submit.textContent = mode === 'edit' ? 'Edit image' : 'Generate image'
  showModels()
}

function showModels() {
  const choices = aliases.filter(alias => mode === 'create' || alias.supports_edit)
  const selected = elements.model.value
  elements.model.replaceChildren(...choices.map(alias => {
    const option = document.createElement('option')
    option.value = alias.id
    option.textContent = alias.id + (alias.ready ? ' · loaded' : ' · loads on request')
    return option
  }))
  if (choices.some(alias => alias.id === selected)) elements.model.value = selected
  else if (choices.some(alias => alias.id === 'image-detailed')) elements.model.value = 'image-detailed'
  showDescription()
}

function showDescription() {
  const alias = aliases.find(item => item.id === elements.model.value)
  elements.modelNote.textContent = alias?.description || ''
  elements.enhanceOption.hidden = !alias?.supports_prompt_enhancement
}

function showResult(job, reveal = false) {
  elements.placeholder.hidden = true
  elements.resultImage.onload = () => {
    if (reveal) elements.resultPanel.scrollIntoView({behavior: 'smooth', block: 'start'})
  }
  elements.resultImage.onerror = () => status('Image finished, but its preview could not load. Try Download PNG.')
  elements.resultImage.src = job.image + '?t=' + Date.now()
  elements.resultImage.hidden = false
  elements.download.href = job.image
  elements.download.hidden = false
  elements.enhancedBlock.hidden = !job.enhanced_prompt
  elements.enhancedPrompt.textContent = job.enhanced_prompt || ''
  localStorage.setItem('lastImageStudioJob', job.id)
}

function readImage(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result)
    reader.onerror = () => reject(new Error('Could not read image'))
    reader.readAsDataURL(file)
  })
}

async function submit() {
  const prompt = elements.prompt.value.trim()
  if (!prompt) return status('Enter a prompt first.')
  if (!elements.model.value) return status('No compatible image alias is available.')
  const body = {mode, alias: elements.model.value, prompt, size: elements.size.value}
  if (!elements.enhanceOption.hidden) body.enhance_prompt = elements.enhancePrompt.checked
  if (mode === 'edit') {
    const file = elements.source.files[0]
    if (!file) return status('Choose an image to edit.')
    if (file.size > 10 * 1024 * 1024) return status('Image must be under 10 MiB.')
    body.image_b64 = (await readImage(file)).split(',')[1]
  }
  elements.submit.disabled = true
  try {
    status('Submitting…')
    const submitted = await api('jobs', body)
    localStorage.setItem('lastImageStudioJob', submitted.id)
    await watchJob(submitted.id, true)
  } catch (error) { status(error.message) }
  finally { elements.submit.disabled = false }
}

async function watchJob(jobId, reveal) {
  while (true) {
    const job = await api('jobs/' + jobId)
    if (job.status === 'failed') throw new Error(job.error || 'Image generation failed')
    if (job.status === 'done') {
      showResult(job, reveal)
      status('Done in ' + Math.round((job.finished - job.started)) + ' seconds.')
      return
    }
    status((job.status === 'queued' ? 'Waiting for previous image… ' : 'Working… ') +
      Math.round(Date.now() / 1000 - job.started) + ' seconds')
    await delay(2000)
  }
}

elements.createTab.addEventListener('click', () => setMode('create'))
elements.editTab.addEventListener('click', () => setMode('edit'))
elements.model.addEventListener('change', showDescription)
elements.submit.addEventListener('click', submit)
elements.source.addEventListener('change', async () => {
  if (elements.source.files[0]) {
    elements.sourcePreview.src = await readImage(elements.source.files[0])
    elements.sourcePreview.hidden = false
  }
})

api('models').then(result => {
  aliases = result.aliases
  showModels()
  status('Ready')
}).catch(error => status('Could not load aliases: ' + error.message))

const lastJob = localStorage.getItem('lastImageStudioJob')
if (lastJob) {
  elements.submit.disabled = true
  watchJob(lastJob, false).catch(error => status(error.message)).finally(() => {
    elements.submit.disabled = false
  })
}
