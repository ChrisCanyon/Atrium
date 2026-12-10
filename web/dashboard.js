import {createModelActions} from '/model-actions.js'

const $ = id => document.getElementById(id)
const el = (tag, className, text) => { const node = document.createElement(tag); if(className)node.className=className;if(text!==undefined)node.textContent=text;return node }
const number = value => Number.isFinite(value) ? value.toLocaleString() : '—'
const size = value => Number.isFinite(value) ? (value/1073741824).toFixed(1)+' GiB' : '—'
const when = value => Number.isFinite(value) ? new Date(value).toLocaleString() : 'Time unknown'
const modelName = value => value?.label || value?.id || 'Model unknown'
const spriteFor = model => model.sprite || null
const expandedInventories = new Set()
const appendModelActions=createModelActions({refresh:()=>refresh(),render:()=>{if(currentOverview)render(currentOverview)}})

function badge(state){return el('span','badge '+String(state||'unknown'),state||'unknown')}
function meta(parts){return el('div','meta',parts.filter(Boolean).join(' · '))}
function sessionCard(row,active=false){
  const card=el('article','card '+(active?'active-card':''))
  const top=el('div','card-top');top.append(el('h3','',row.title||'Untitled session'),badge(active?row.status:(row.outcome||row.status)))
  card.append(top,meta([row.project,row.agent,modelName(row.model),when(row.updated)]))
  if(row.id)card.append(el('code','session-id',row.id))
  card.append(meta([`${number(row.input_tokens)} input tokens`,`${number(row.output_tokens)} output tokens`]))
  if(row.children?.length){const group=el('div','subagents');for(const child of row.children){const line=el('div','subagent');line.append(el('span','',`${child.agent}: ${child.title}`),el('small','',`${child.status} · ${modelName(child.model)}`));group.append(line)}card.append(group)}
  return card
}

function metric(card,name,value){const row=el('div','metric-row');row.append(el('span','',name),el('strong','',value));card.append(row)}
function metricBar(card,name,value,ratio){
  const group=el('div','metric-bar-group')
  metric(group,name,value)
  if(Number.isFinite(ratio)){
    const track=el('div','metric-track'),fill=el('div','metric-fill')
    const percentage=Math.max(0,Math.min(100,ratio*100))
    track.setAttribute('role','progressbar')
    track.setAttribute('aria-label',name)
    track.setAttribute('aria-valuemin','0')
    track.setAttribute('aria-valuemax','100')
    track.setAttribute('aria-valuenow',String(Math.round(percentage)))
    fill.style.width=percentage+'%'
    track.append(fill)
    group.append(track)
  }
  card.append(group)
}
const fraction = (used,total) => Number.isFinite(used)&&Number.isFinite(total)&&total>0 ? used/total : null
const percent = value => Number.isFinite(value) ? `${Math.round(value)}%` : '—'
function prefillStatus(card,progress,label='Prefill'){
  if(!progress)return
  const knownFraction=Number.isFinite(progress.fraction)
  const title=label+(progress.scope==='prompt'?' · prompt including cache':' · new tokens')
  const counts=Number.isFinite(progress.total_tokens)?`${number(progress.processed_tokens)} / ${number(progress.total_tokens)}`:`${number(progress.processed_tokens)} processed`
  const value=knownFraction?`${counts} · ${percent(progress.fraction*100)}`:counts
  const group=el('div','prefill-progress')
  metricBar(group,title,value,progress.fraction)
  if(!knownFraction){
    const track=el('div','metric-track prefill-indeterminate')
    track.setAttribute('role','progressbar');track.setAttribute('aria-label',label+'; total not reported')
    group.append(track)
  }
  const details=[`${number(progress.cached_tokens)} cached tokens`]
  if(Number.isFinite(progress.tps))details.push(`${progress.tps.toFixed(1)} tok/s prefill`)
  if(progress.stale)details.push('Waiting for next runtime update')
  group.append(meta(details));card.append(group)
}
function portrait(sprite,label){
  if(!sprite){const fallback=el('span','sprite-fallback','?');fallback.setAttribute('role','img');fallback.setAttribute('aria-label',label+' sprite unavailable');return fallback}
  const image=el('img','model-sprite')
  image.src='/sprites/'+encodeURIComponent(sprite)
  image.alt=label+' pixel art'
  image.width=56;image.height=56
  return image
}
function slotPortrait(sprite,label,busy){
  const wrapper=el('span','model-sprite slot-portrait'+(busy?' working':''))
  wrapper.setAttribute('data-sprite',sprite||'')
  wrapper.setAttribute('role','img')
  wrapper.setAttribute('aria-label',label+(busy?' working':''))
  wrapper.append(portrait(sprite,label))
  return wrapper
}
function slotTile(slot,sprite,index,label){
  const state=slot.busy===true?'busy':slot.busy===false?'idle':'unknown'
  const tile=el('div',`slot-tile ${state}`)
  tile.style.setProperty('--hop-delay',`${-0.17*(index%7)}s`)
  tile.style.setProperty('--hop-duration',`${1.05+0.11*(index%5)}s`)
  const figure=el('div','slot-figure'),graphic=slotPortrait(sprite,label+' slot '+(index+1)+', '+state,state==='busy')
  graphic.classList.remove('model-sprite')
  graphic.classList.add('slot-sprite')
  figure.append(graphic)
  const live=state==='busy'&&Number.isFinite(slot.tps)?`${slot.tps.toFixed(1)} tok/s`:null
  const average=Number.isFinite(slot.recent_average_tps)?`${slot.recent_average_tps.toFixed(1)} tok/s`:null
  const statusLabel=state==='busy'?(slot.prefill?'Prefilling':'Working'):state==='idle'?'Idle':'Unknown'
  const rate=live||average
  tile.title=`Slot ${index+1}: ${statusLabel}${live?` · live ${live}`:''}${average?` · recent average ${average} across ${slot.recent_average_count} request(s)`:''}${state==='busy'?` · ${number(slot.prompt_tokens)} prompt · ${number(slot.generated_tokens)} generated`:''}`
  tile.append(figure,el('span','slot-label',`Slot ${index+1}`),el('small','slot-status',statusLabel))
  if(slot.prefill){
    const progress=Number.isFinite(slot.prefill.fraction)?percent(slot.prefill.fraction*100):'Processing prompt'
    const rate=Number.isFinite(slot.prefill.tps)?` · ${slot.prefill.tps.toFixed(1)} tok/s`:''
    tile.append(el('small','slot-rate',progress+rate))
  }
  else if(rate)tile.append(el('small','slot-rate',`${live?'Live':'Avg'} ${rate}`))
  return tile
}
function tokenRateChart(model,now){
  const history=Array.isArray(model.token_rate_history)?model.token_rate_history:[]
  const chart=el('div','token-rate-chart')
  const heading=el('div','token-rate-heading')
  const values=history.map(point=>point[1]).filter(Number.isFinite)
  const current=model.state==='generating'?model.dps:model.state==='idle'?0:null
  const completed=(model.completed_rates||[]).filter(sample=>Number.isFinite(sample.tps)&&sample.completed_ms>=now-300000)
  const last=completed.at(-1)
  const reading=Number.isFinite(current)&&current>0?`${current.toFixed(1)} tok/s`:last?`Last reply ${last.tps.toFixed(1)} tok/s`:Number.isFinite(current)?`${current.toFixed(1)} tok/s`:'Measuring…'
  heading.append(el('span','','Token rate · last 5 min'),el('strong','',reading))
  chart.append(heading)
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg')
  svg.setAttribute('viewBox','0 0 300 56')
  svg.setAttribute('role','img')
  svg.setAttribute('aria-label',`Generation token rate over the last five minutes; ${Number.isFinite(current)?current.toFixed(1)+' tokens per second now':'current rate unavailable'}`)
  const baseline=document.createElementNS('http://www.w3.org/2000/svg','line')
  baseline.setAttribute('x1','0');baseline.setAttribute('x2','300')
  baseline.setAttribute('y1','52');baseline.setAttribute('y2','52')
  baseline.setAttribute('class','token-rate-baseline')
  svg.append(baseline)
  const allRates=[...values,...completed.map(sample=>sample.tps)]
  const observedPeak=allRates.length?Math.max(...allRates):null
  const scalePeak=Math.max(1,observedPeak||0)
  const start=now-300000
  let drawing=false,pathData='',lastPoint=null
  for(const [time,rate] of history){
    if(!Number.isFinite(rate)){drawing=false;continue}
    const x=Math.max(0,Math.min(300,((time-start)/300000)*300))
    const y=52-(rate/scalePeak)*46
    pathData+=`${drawing?' L':' M'}${x.toFixed(1)} ${y.toFixed(1)}`
    drawing=true;lastPoint=[x,y]
  }
  if(pathData){
    const path=document.createElementNS('http://www.w3.org/2000/svg','path')
    path.setAttribute('d',pathData)
    path.setAttribute('class','token-rate-line')
    svg.append(path)
    const dot=document.createElementNS('http://www.w3.org/2000/svg','circle')
    dot.setAttribute('cx',lastPoint[0].toFixed(1));dot.setAttribute('cy',lastPoint[1].toFixed(1))
    dot.setAttribute('r','2.5');dot.setAttribute('class','token-rate-dot')
    svg.append(dot)
  }
  for(const sample of completed){
    const point=document.createElementNS('http://www.w3.org/2000/svg','circle')
    point.setAttribute('cx',String(Math.max(0,Math.min(300,(sample.completed_ms-start)/1000))))
    point.setAttribute('cy',String(52-sample.tps/scalePeak*46))
    point.setAttribute('r','3');point.setAttribute('class','token-rate-completed')
    const title=document.createElementNS('http://www.w3.org/2000/svg','title')
    title.textContent=`Completed reply average: ${sample.tps.toFixed(1)} tok/s · ${sample.tokens} tokens`
    point.append(title);svg.append(point)
  }
  chart.append(svg)
  const labels=el('div','token-rate-axis')
  labels.append(el('span','','5 min ago'),el('span','',`Peak ${observedPeak===null?'—':observedPeak.toFixed(1)+' tok/s'}`),el('span','','Now'))
  chart.append(labels)
  if(completed.length)chart.append(el('div','meta','Dots: completed reply averages'))
  return chart
}
function imageServiceCard(service,entry,node,busy=false){
  const block=el('div','model-block sprite-service'),heading=el('div','model-heading')
  heading.append(el('span','service-icon','✦'),el('div','model-name',entry?.label||service.aliases?.join(', ')||service.deployment))
  block.append(heading)
  const activity=typeof service.busy==='boolean'?(service.busy?'Generating now':'Loaded · idle'):'Loaded'
  const state=!service.loaded?(node.status==='online'?'Available to load':'Node offline'):activity
  block.append(el('div','model-state',`Configured: ${service.model} · ${state}`))
  if((service.aliases||[]).length>1)metric(block,'Aliases',service.aliases.join(', '))
  if(entry?.description)block.append(el('p','inventory-description',entry.description))
  if(entry)loadEstimate(block,entry)
  metric(block,'Image model in memory',service.loaded?'Yes':'No')
  if(Number.isFinite(service.generations_completed))metric(block,'Completed images',number(service.generations_completed))
  if(Number.isFinite(service.last_generation_seconds))metric(block,'Last generation',`${service.last_generation_seconds.toFixed(1)} s`)
  appendModelActions(block,entry,node,busy)
  return block
}
function loadEstimate(block,entry){
  if(Number.isFinite(entry.estimated_load_seconds))metric(block,'Cold load estimate',`${entry.estimated_load_seconds.toFixed(1)} s · ${entry.load_time_samples} sample${entry.load_time_samples===1?'':'s'}`)
}
function inventoryAliasCard(entry,node,imageService,busy=false){
  if(imageService)return imageServiceCard(imageService,entry,node,busy)
  const block=el('div','model-block inventory-alias'),heading=el('div','model-heading')
  heading.append(entry.sprite?portrait(entry.sprite,entry.label):el('span','service-icon','✦'),el('div','model-name',entry.label))
  block.append(heading)
  block.append(el('div','model-state',`${entry.kind||'Service'} · ${entry.loaded?'Loaded':node.status==='online'?'Available to load':'Node offline'}`))
  if(entry.description)block.append(el('p','inventory-description',entry.description))
  if(Number.isFinite(entry.configured_context))metric(block,'Configured context',`${number(entry.configured_context)} tokens`)
  loadEstimate(block,entry)
  appendModelActions(block,entry,node,busy)
  return block
}
function workerCard(node,models,active,imageServices,services,inventoryAvailable,now){
  const card=el('article','card worker-card')
  card.append(el('div','name',node.label||node.id||'Unknown node'),el('div','health',`${node.status||'unknown'} · ${node.gpus?.[0]?.name||'GPU unknown'}`))
  const ram=node.ram||{},gpu=node.gpus?.[0]||{}
  const usedRam=Number.isFinite(ram.total_bytes)&&Number.isFinite(ram.available_bytes)?ram.total_bytes-ram.available_bytes:null
  metricBar(card,'CPU usage',percent(node.cpu?.utilization_percent),fraction(node.cpu?.utilization_percent,100))
  metricBar(card,'GPU activity',percent(gpu.utilization_percent),fraction(gpu.utilization_percent,100))
  if(Number.isFinite(gpu.power_draw_w))metric(card,'GPU power',`${Math.round(gpu.power_draw_w)} W${gpu.performance_state?' · '+gpu.performance_state:''}`)
  metricBar(card,'RAM',`${size(usedRam)} / ${size(ram.total_bytes)}`,fraction(usedRam,ram.total_bytes))
  metric(card,'Available RAM',size(ram.available_bytes))
  metricBar(card,'GPU memory',`${size(gpu.memory_used_bytes)} / ${size(gpu.memory_total_bytes)}`,fraction(gpu.memory_used_bytes,gpu.memory_total_bytes))
  if(node.remote)metric(card,'Worker lease',node.reserved?'Reserved':'Available')
  const nodeServices=(services||[]).filter(service=>service.node_id===node.id)
  const nodeImages=(imageServices||[]).filter(service=>service.node_id===node.id)
  const visibleModels=node.status==='online'?models.filter(model=>model.state!=='stale'&&!nodeServices.some(entry=>entry.id===model.route_alias&&!entry.loaded)):[]
  const nodeBusy=visibleModels.some(model=>model.slots_busy>0||['generating','prefill','processing'].includes(model.state))||nodeImages.some(service=>service.busy===true)
  const represented=new Set()
  card.append(el('div','service-group-title','Loaded services'))
  for(const model of visibleModels){
    const block=el('div','model-block'),sprite=spriteFor(model),heading=el('div','model-heading')
    const entry=nodeServices.find(service=>service.id===model.route_alias)
    if(entry)represented.add(entry.id)
    const label=entry?.label||model.route_alias||model.alias||'Model unknown'
    heading.append(portrait(sprite,label),el('div','model-name',label))
    block.append(heading)
    const parallel=Number.isFinite(model.slots_total)&&model.slots_total>1
    block.append(el('div','model-state',`${model.state||'unknown'} · ${number(model.configured_context)} context tokens${parallel?' per slot':''}`))
    if(entry?.description)block.append(el('p','inventory-description',entry.description))
    if(entry)loadEstimate(block,entry)
    if(parallel)metricBar(block,'Parallel slots',`${number(model.slots_busy)} / ${number(model.slots_total)} busy`,fraction(model.slots_busy,model.slots_total))
    if(Number.isFinite(model.dps)&&model.state==='generating')metric(block,'Generation',`${Math.round(model.dps)} tok/s`)
    if(model.state==='prefill')metric(block,'Prefill rate',Number.isFinite(model.prefill_tps)?`${model.prefill_tps.toFixed(1)} tok/s`:'Measuring…')
    const slots=Array.isArray(model.slots)?model.slots:[]
    if(!parallel)prefillStatus(block,model.prefill||slots.find(slot=>slot.busy)?.prefill)
    for(const slot of slots.filter(item=>item.busy===true)){
      const slotNumber=Number.isInteger(slot.id)?slot.id+1:slots.indexOf(slot)+1
      if(parallel)prefillStatus(block,slot.prefill,`Slot ${slotNumber} prefill`)
      const contextLimit=Number.isFinite(slot.context_limit)?slot.context_limit:model.configured_context
      metricBar(block,`Slot ${slotNumber} prompt context`,`${number(slot.prompt_tokens)} / ${number(contextLimit)} tokens`,fraction(slot.prompt_tokens,contextLimit))
      if(Number.isFinite(slot.generated_tokens))metric(block,`Slot ${slotNumber} generated`,`${number(slot.generated_tokens)} tokens this turn`)
    }
    block.append(tokenRateChart(model,now))
    const slotCount=Number.isInteger(model.slots_total)&&model.slots_total>0?model.slots_total:slots.length
    if(slotCount){
      const yard=el('div','slot-yard')
      for(let index=0;index<slotCount;index++)yard.append(slotTile(slots.find(slot=>Number(slot.id)===index)||slots[index]||{busy:null},sprite,index,model.route_alias||model.alias||'Model'))
      block.append(yard)
    }
    const matched=active.filter(row=>model.session_ids?.includes(row.id))
    for(const row of matched){
      const work=el('div','work-link',`${model.attribution==='ambiguous'?'Possible OpenChamber session':'OpenChamber session'}: ${row.title}`)
      work.append(el('code','session-id',row.id))
      block.append(work)
    }
    if(!matched.length&&model.attribution==='unmatched')block.append(el('div','work-link','Session ID unavailable: no matching OpenChamber session'))
    appendModelActions(block,entry,node,nodeBusy)
    card.append(block)
  }
  for(const imageService of nodeImages.filter(service=>service.loaded)){
    const entry=nodeServices.find(service=>imageService.aliases?.includes(service.id))
    for(const alias of imageService.aliases||[])represented.add(alias)
    card.append(imageServiceCard(imageService,entry,node,nodeBusy))
  }
  for(const entry of nodeServices.filter(service=>service.loaded&&!represented.has(service.id))){
    card.append(inventoryAliasCard(entry,node,nodeImages.find(image=>image.loaded&&image.aliases?.includes(entry.id)),nodeBusy))
  }
  if(!visibleModels.length&&!nodeImages.some(service=>service.loaded)&&!nodeServices.some(service=>service.loaded))card.append(el('div','service-empty','No services loaded'))
  const inactive=nodeServices.filter(service=>!service.loaded)
  if(inactive.length){
    const section=el('details','service-inventory')
    section.open=expandedInventories.has(node.id)
    section.addEventListener('toggle',()=>{
      if(section.open)expandedInventories.add(node.id)
      else expandedInventories.delete(node.id)
    })
    section.append(el('summary','',`${inactive.length} not loaded or offline`))
    for(const entry of inactive)section.append(inventoryAliasCard(entry,node,nodeImages.find(image=>image.aliases?.includes(entry.id)),nodeBusy))
    card.append(section)
  }
  if(!inventoryAvailable)card.append(el('div','service-empty','Service inventory unavailable'))
  return card
}

function render(data){
  const sessions=data.openchamber||{available:false,active:[],recent:[]}
  const active=sessions.active||[];const recent=sessions.recent||[];const nodes=data.nodes||[];const models=data.models||[]
  const connection=$('connection');connection.textContent=sessions.available?'OpenChamber connected':'OpenChamber unavailable';connection.className='connection '+(sessions.available?'online':'warn')
  $('active-count').textContent=active.length?`${active.length} running`:'No active turns'
  const strip=$('summary-strip');strip.replaceChildren()
  for(const [title,value] of [['Active sessions',active.length],['Recent sessions',recent.length],['Nodes online',nodes.filter(node=>node.status==='online').length+'/'+nodes.length]]){const pill=el('div','summary-pill');pill.append(el('strong','',String(value)),document.createTextNode(title));strip.append(pill)}
  const activeList=$('active-list');activeList.replaceChildren()
  if(!sessions.available)activeList.append(el('div','empty',sessions.message||'OpenChamber session metadata is unavailable.'))
  else if(!active.length)activeList.append(el('div','empty','No OpenChamber turns are running. Loaded models may still be using GPU memory.'))
  else for(const row of active)activeList.append(sessionCard(row,true))
  const recentList=$('recent-list');recentList.replaceChildren()
  if(!recent.length)recentList.append(el('div','empty','No recent sessions found for this project.'))
  else for(const row of recent)recentList.append(sessionCard(row))
  const workerList=$('worker-list');workerList.replaceChildren()
  if(!data.hardware_available)workerList.append(el('div','empty','Worker telemetry is unavailable.'))
  else for(const node of nodes)workerList.append(workerCard(node,models.filter(model=>model.node_id===node.id),active,data.image_services,data.services,data.inventory_available,data.generated_at||Date.now()))
}

let pending=false
let currentOverview=null
let liveModels={}
let liveTimer=null
let livePending=false
let liveFingerprint=''
const refreshInterval=$('refresh-interval')
const allowedIntervals=new Set([100,250,500,1000,2000,5000])
let liveInterval=1000
try{
  const stored=Number(localStorage.getItem('atrium-live-refresh-ms'))
  if(allowedIntervals.has(stored))liveInterval=stored
}catch{}
refreshInterval.value=String(liveInterval)

function applyLive(overview){
  for(const model of overview.models||[]){
    const live=liveModels[model.deployment_id]
    if(live&&live.instance_id===model.instance_id){
      for(const key of ['state','dps','prefill_tps','prefill','context_used','slots_busy','slots_total','slots','token_rate_history','completed_rates'])model[key]=live[key]
    }
  }
}

let refreshTask=null,refreshAgain=false
function refresh(){
  refreshAgain=true
  if(refreshTask)return refreshTask
  refreshTask=(async()=>{while(refreshAgain){refreshAgain=false;await fetchOverview()}})().finally(()=>{refreshTask=null})
  return refreshTask
}
async function fetchOverview(){
  if(pending)return;pending=true;$('refresh').disabled=true
  const controller=new AbortController();const timeout=setTimeout(()=>controller.abort(),10000)
  try{const response=await fetch('/api/overview',{cache:'no-store',signal:controller.signal});if(!response.ok)throw new Error('Dashboard unavailable');currentOverview=await response.json();applyLive(currentOverview);render(currentOverview)}
  catch{$('connection').textContent='Dashboard unavailable';$('connection').className='connection warn'}
  finally{clearTimeout(timeout);pending=false;$('refresh').disabled=false}
}

function scheduleLive(){
  clearTimeout(liveTimer)
  liveTimer=setTimeout(refreshLive,liveInterval)
}

async function refreshLive(){
  if(livePending)return
  if(document.hidden){scheduleLive();return}
  livePending=true
  try{
    const response=await fetch('/api/live',{cache:'no-store'})
    if(!response.ok)throw new Error('Live rates unavailable')
    const models=(await response.json()).models||{}
    const fingerprint=JSON.stringify(models)
    if(fingerprint!==liveFingerprint){
      liveFingerprint=fingerprint
      liveModels=models
      if(currentOverview){applyLive(currentOverview);render(currentOverview)}
    }
  }catch{}finally{livePending=false;scheduleLive()}
}

refreshInterval.addEventListener('change',()=>{
  const selected=Number(refreshInterval.value)
  if(!allowedIntervals.has(selected))return
  liveInterval=selected
  try{localStorage.setItem('atrium-live-refresh-ms',String(selected))}catch{}
  scheduleLive()
})
$('refresh').addEventListener('click',()=>{refresh();refreshLive()})
document.addEventListener?.('visibilitychange',()=>{if(!document.hidden){refresh();refreshLive()}})
refresh();refreshLive();setInterval(()=>{if(!document.hidden)refresh()},5000)

function renderRequestStatus(status){
    const box=$('request-health')
    if(!box)return
    const queuedPhases=new Set(['queued','waiting_for_slot','waiting_for_resources','waiting_for_lifecycle'])
    const queued=(status.active||[]).filter(row=>queuedPhases.has(row.phase))
    const waiting=(status.active||[]).filter(row=>!queuedPhases.has(row.phase)&&row.no_progress_seconds>=15)
    const errors=(status.recent_errors||[]).slice(-4)
    box.replaceChildren();box.hidden=status.available!==false&&!queued.length&&!waiting.length&&!errors.length
    if(status.available===false)box.append(el('strong','','Gateway request status unavailable'))
    if(errors.length){
      box.append(el('strong','','Recent blocked or stalled requests'))
      for(const row of errors)box.append(el('p','',`${row.alias}: ${row.message} (${row.code}; ${when(row.at_ms)})`))
    }
    if(waiting.length){
      box.append(el('strong','','Requests waiting for progress'))
      for(const row of waiting.slice(0,4))box.append(el('p','',`${row.alias}: ${row.phase.replaceAll('_',' ')} · ${Math.round(row.no_progress_seconds)} seconds without observable progress`))
    }
    if(queued.length){
      box.append(el('strong','','Resource contention · requests queued'))
      for(const row of queued.slice(0,4))box.append(el('p','',`${row.client||'Shared client'} → ${row.alias}: ${row.phase.replaceAll('_',' ')} · ${Math.round(row.elapsed_seconds)} seconds waiting (no queue timeout)`))
      if(queued.length>4)box.append(el('p','',`Plus ${queued.length-4} more queued requests`))
    }
}
let requestStatusPending=false
async function refreshRequestStatus(){
  if(requestStatusPending||document.hidden)return
  requestStatusPending=true
  const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),1500)
  try{
    const response=await fetch('/api/request-status',{cache:'no-store',signal:controller.signal})
    if(!response.ok)throw new Error('Request status unavailable')
    renderRequestStatus(await response.json())
  }catch{renderRequestStatus({available:false})}
  finally{clearTimeout(timeout);requestStatusPending=false}
}
refreshRequestStatus();setInterval(refreshRequestStatus,5000)
