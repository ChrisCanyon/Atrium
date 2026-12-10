const frame = document.getElementById('workspace-frame')
const updated = document.getElementById('workspace-updated')
const placeholder = document.getElementById('workspace-empty')
const expand = document.getElementById('workspace-expand')
const dialog = document.getElementById('workspace-dialog')
const normalView = document.getElementById('workspace-view')
const expandedView = document.getElementById('workspace-expanded-view')
let revision = null
let polling = false
let scrollPosition = {x: 0, y: 0}
let loading = false

window.addEventListener('message', event => {
  if (event.source !== frame.contentWindow || event.data?.revision !== revision) return
  if (event.data.type === 'workspace-scroll' && !loading) {
    const {x, y} = event.data
    if (Number.isFinite(x) && Number.isFinite(y)) scrollPosition = {x, y}
  } else if (event.data.type === 'workspace-ready') {
    frame.contentWindow.postMessage({type: 'workspace-restore', ...scrollPosition}, '*')
    loading = false
  }
})

async function refreshWorkspace() {
  if (polling || document.hidden) return
  polling = true
  try {
    const response = await fetch('/api/workspace', {cache: 'no-store'})
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    const state = await response.json()
    placeholder.hidden = state.available
    frame.hidden = !state.available
    expand.hidden = !state.available
    if (state.available) {
      updated.textContent = `Updated ${new Date(state.updated_at * 1000).toLocaleTimeString()}`
      if (state.revision !== revision) {
        revision = state.revision
        loading = true
        frame.src = `/api/workspace/render?v=${encodeURIComponent(revision)}`
      }
    } else {
      updated.textContent = 'Empty'
      revision = null
      frame.removeAttribute('src')
    }
  } catch (error) {
    updated.textContent = 'Reconnecting…'
  } finally {
    polling = false
  }
}

expand.addEventListener('click', () => {
  expandedView.append(frame)
  dialog.showModal()
})
document.getElementById('workspace-close').addEventListener('click', () => dialog.close())
dialog.addEventListener('close', () => normalView.append(frame))
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) refreshWorkspace()
})
refreshWorkspace()
setInterval(refreshWorkspace, 3000)
