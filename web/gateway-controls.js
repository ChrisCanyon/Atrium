const byId = id => document.getElementById(id)
const make = (tag, className, value) => { const node=document.createElement(tag);if(className)node.className=className;if(value!==undefined)node.textContent=value;return node }
let routes = null
let template = null
let savedPreset = null
let aliasEditorMode = null
let editingAlias = null
let refreshTicket = 0
let activeRefreshTicket = null
let controlBusy = false
const actionFeedback = {}
function testMessage(message,error=false){const target=byId('gateway-test-result');target.textContent=message;target.style.color=error?'#eda8b0':'#b6d4d3'}
function testSupported(name){return ['primary','local','secondary-local','secondary-fast-chat'].includes(routes?.deployments?.[name]?.manager)}
function openEditor(section){
  byId('gateway-editor-panel').hidden=false
  byId('gateway-alias-editor').hidden=section!=='alias'
  byId('gateway-profile-editor').hidden=section!=='profile'
  document.querySelector('.gateway-advanced').open=section==='advanced'
  document.querySelector('.model-page-layout').classList.add('editing')
  byId('gateway-editor-panel').scrollIntoView({behavior:'smooth',block:'start'})
}
function closeEditor(){
  byId('gateway-editor-panel').hidden=true
  document.querySelector('.model-page-layout').classList.remove('editing')
}
function copyAlias(name){
  const row=routes?.aliases?.[name];if(!row)return
  byId('gateway-description').value=row.description||''
  byId('gateway-sprite').value=row.sprite||''
  byId('gateway-intelligence').value=row.intelligence_index??''
  byId('gateway-intelligence-estimated').checked=row.intelligence_estimated===true
  byId('gateway-intelligence-source').value=row.intelligence_source||''
  byId('gateway-speed-start').value=row.speed_start_tps??''
  byId('gateway-speed-end').value=row.speed_end_tps??''
  byId('gateway-speed-basis').value=row.speed_basis||''
  byId('gateway-speed-source').value=row.speed_source||''
  byId('gateway-deployment').value=row.deployment
  byId('gateway-min-context').value=row.minimum_context??''
  byId('gateway-output-limit').value=row.output_limit??''
  byId('gateway-default').checked=row.default===true
  for(const option of byId('gateway-alternates').options)option.selected=(row.alternates||[]).includes(option.value)
  for(const option of byId('gateway-task-defaults').options)option.selected=(row.default_for||[]).includes(option.value)
  byId('gateway-min-context-row').hidden=routes.deployments[row.deployment]?.kind!=='chat'
  byId('gateway-output-limit-row').hidden=routes.deployments[row.deployment]?.kind!=='chat'
  byId('gateway-default-row').hidden=routes.deployments[row.deployment]?.kind!=='chat'
}

function result(message, error=false){const target=byId('gateway-result');target.textContent=message;target.style.color=error?'#eda8b0':'#a5e2bb'}
async function request(path, value){
  const response=await fetch(path,{method:value===undefined?'GET':'POST',cache:'no-store',
    headers:value===undefined?{}:{'Content-Type':'application/json'},
    ...(value===undefined?{}:{body:JSON.stringify(value)})})
  let body
  try{body=await response.json()}catch{throw new Error(`Control request failed (${response.status}).`)}
  if(!response.ok)throw new Error(body?.error?.message||body?.message||`Control request failed (${response.status}).`)
  return body
}
function option(select,name,label=name){const item=document.createElement('option');item.value=name;item.textContent=label;select.append(item)}
function fillSelect(select,names,labelFor=name=>name){const previous=select.value;select.replaceChildren();for(const name of names)option(select,name,labelFor(name));if(names.includes(previous))select.value=previous}
function modelLabel(name){const row=routes?.deployments?.[name];return row?`${row.model} · ${row.node==='primary'?'3090 PC':'2060 PC'}`:name}
function modelFromPath(path){return path.replace(/\\/g,'/').split('/').pop().replace(/\.gguf$/i,'')}
function selected(select){return [...select.selectedOptions].map(option=>option.value)}
function updateAliasOptions(){
  const name=byId('gateway-deployment').value,kind=routes?.deployments?.[name]?.kind
  const alternates=byId('gateway-alternates'),previous=selected(alternates)
  alternates.replaceChildren()
  for(const [deployment,row] of Object.entries(routes?.deployments||{}))if(deployment!==name&&row.kind===kind){option(alternates,deployment,modelLabel(deployment));alternates.lastChild.selected=previous.includes(deployment)}
  const tasks={vision:['describe-image','read-image'],'text-to-speech':['speak'],'speech-to-text':['transcribe'],'image-generation':['image-quick','image-detailed']}
  for(const item of byId('gateway-task-defaults').options)item.disabled=!(tasks[kind]||[]).includes(item.value)
}
function renderCards(){
  if(!routes)return
  const list=byId('gateway-list');list.replaceChildren()
  for(const [name,row] of Object.entries(routes.aliases))list.append(routeCard(name,row))
}
function routeCard(alias,row){
  const deployment=routes.deployments[row.deployment],card=make('article','card gateway-route')
  const candidates=[row.deployment,...(row.alternates||[])],active=candidates.filter(name=>routes.deployments[name]?.ready)
  const details=[row.kind||'chat',candidates.map(name=>routes.deployments[name]?.node==='primary'?'3090 PC':'2060 PC').join(' / ')]
  if(deployment.ram_required_mb)details.push(`${deployment.ram_required_mb.toLocaleString()} MiB RAM budget`)
  if(deployment.vram_required_mb)details.push(`${deployment.vram_required_mb.toLocaleString()} MiB GPU budget`)
  if(row.kind==='chat'){
    details.push(`${Number(row.minimum_context).toLocaleString()} guaranteed`)
    details.push(`${Number(deployment.context).toLocaleString()} configured context`)
  }
  if(row.default_for?.length)details.push(`Default: ${row.default_for.join(', ')}`)
  if(row.speed_basis)details.push(row.speed_basis)
  const title=make('div','route-title')
  if(row.sprite){const sprite=make('img','route-sprite');sprite.src='/sprites/'+encodeURIComponent(row.sprite);sprite.alt=alias+' pixel art';sprite.width=40;sprite.height=40;title.append(sprite)}
  title.append(make('strong','',`${row.label||alias} → ${deployment.model}`))
  card.append(title,make('small','',details.join(' · ')))
  if(row.description)card.append(make('p','control-help',row.description))
  card.append(make('span','route-state'+(active.length?'':' off'),active.length?`Ready on ${active.map(name=>routes.deployments[name].node==='primary'?'3090 PC':'2060 PC').join(', ')}`:`Unloaded${deployment.active_requests?' · '+deployment.active_requests+' active':''}`))
  const actions=make('div','control-actions'),load=make('button','','Load'),unload=make('button','','Unload'),edit=make('button','','Edit alias'),remove=make('button','delete-alias','Delete alias'),feedback=make('small','control-help',actionFeedback[alias]||'')
  load.type=unload.type='button';load.disabled=Boolean(active.length)||candidates.every(name=>routes.deployments[name]?.manager==='external');unload.disabled=!active.length||active.every(name=>routes.deployments[name]?.manager==='external')
  load.addEventListener('click',()=>act('/api/control/load',{alias},'Loaded '+alias,feedback))
  unload.addEventListener('click',()=>act('/api/control/unload',{alias},'Unloaded '+alias,feedback))
  remove.type='button';remove.addEventListener('click',async()=>{
    if(controlBusy)return result('Another model operation is still running.',true)
    if(!confirm(`Delete alias ${alias}? Apps using this name will stop routing. The model deployment stays installed.`))return
    controlBusy=true;++refreshTicket
    try{
      await request('/api/control/delete-alias',{alias})
      delete actionFeedback[alias]
      await refresh(true)
      if(!byId('gateway-alias-editor').hidden&&byId('gateway-alias').value===alias)closeEditor()
      result(`Deleted alias ${alias}.`)
    }catch(error){actionFeedback[alias]=error.message;feedback.textContent=error.message;result(error.message,true)}
    finally{controlBusy=false}
  })
  edit.type='button';edit.addEventListener('click',()=>{
    openEditor('alias')
    aliasEditorMode='edit'
    editingAlias=alias
    byId('gateway-alias').readOnly=false
    byId('gateway-alias').value=alias
    byId('gateway-copy-alias').value=''
    copyAlias(alias)
  })
  actions.append(load,unload,edit,remove)
  if(!['external','image-process','service-process'].includes(deployment.manager)){
    const config=make('button','',testSupported(row.deployment)?'Edit model config':'View model config');config.type='button'
    config.addEventListener('click',async()=>{
      openEditor('profile')
      byId('gateway-profile-source-alias').value=alias
      byId('gateway-profile-deployment').value=row.deployment
      await readProfile(row.deployment)
    })
    actions.append(config)
  }
  card.append(actions,feedback)
  if(deployment.manager==='external'){
    const serviceEdit=make('button','','Edit service');serviceEdit.type='button'
    serviceEdit.addEventListener('click',()=>{
      openEditor('advanced')
      byId('gateway-external-name').value=row.deployment
      byId('gateway-external-kind').value=deployment.kind
      byId('gateway-external-model').value=deployment.model
      byId('gateway-external-url').value=deployment.base_url
      byId('gateway-external-node').value=deployment.node
      byId('gateway-external-group').value=deployment.resource_group
      byId('gateway-external-context').value=deployment.context??''
      byId('gateway-external-ram').value=deployment.ram_required_mb??''
      byId('gateway-external-name').scrollIntoView({behavior:'smooth',block:'center'})
    })
    actions.append(serviceEdit)
  }
  if(deployment.manager==='service-process'){
    const serviceEdit=make('button','','Edit service');serviceEdit.type='button'
    serviceEdit.addEventListener('click',async()=>{
      openEditor('advanced')
      try{
        const profile=await request('/api/service-profile?deployment='+encodeURIComponent(row.deployment))
        for(const [field,id] of [['name','gateway-service-name'],['kind','gateway-service-kind'],['model','gateway-service-model'],['base_url','gateway-service-url'],['node','gateway-service-node'],['resource_group','gateway-service-group'],['ram_required_mb','gateway-service-ram'],['vram_required_mb','gateway-service-vram'],['latency_ms','gateway-service-latency']])byId(id).value=(field==='name'?row.deployment:deployment[field])??''
        byId('gateway-service-adapter').value=deployment.adapter==='sprite'?'sprite':'auto'
        byId('gateway-service-executable').value=profile.executable
        byId('gateway-service-directory').value=profile.working_directory
        byId('gateway-service-arguments').value=profile.arguments.join('\n')
        byId('gateway-service-port').value=profile.port
        byId('gateway-service-name').scrollIntoView({behavior:'smooth',block:'center'})
      }catch(error){result(error.message,true)}
    })
    actions.append(serviceEdit)
  }
  return card
}
async function refresh(force=false){
  if((controlBusy||activeRefreshTicket!==null)&&!force)return false
  const ticket=++refreshTicket
  activeRefreshTicket=ticket
  try{
    const response=await fetch('/api/gateway',{cache:'no-store'});if(!response.ok)throw new Error('Gateway unavailable')
    const latest=await response.json()
    if(ticket!==refreshTicket)return false
    routes=latest
    const restart=byId('openchamber-refresh')
    restart.hidden=!latest.openchamber_reload?.pending
    restart.textContent=latest.openchamber_reload?.error
      ? `OpenChamber refresh is retrying: ${latest.openchamber_reload.error}`
      : 'OpenChamber refresh is queued until active sessions finish.'
    const names=Object.keys(routes.deployments)
    fillSelect(byId('gateway-deployment'),names,modelLabel);fillSelect(byId('gateway-profile-deployment'),names.filter(name=>!['external','image-process','service-process'].includes(routes.deployments[name].manager)),modelLabel);fillSelect(byId('gateway-resources-deployment'),names,modelLabel)
    updateAliasOptions()
    for(const id of ['gateway-copy-alias','gateway-profile-source-alias']){
      const select=byId(id),previous=select.value
      select.replaceChildren();option(select,'')
      for(const [alias,row] of Object.entries(routes.aliases))if(id==='gateway-copy-alias'||!['external','image-process','service-process'].includes(routes.deployments[row.deployment]?.manager))option(select,alias)
      if([...select.options].some(item=>item.value===previous))select.value=previous
    }
    byId('gateway-min-context-row').hidden=routes.deployments[byId('gateway-deployment').value]?.kind!=='chat'
    renderCards()
    return true
  }catch(error){
    if(ticket!==refreshTicket)return false
    byId('gateway-list').replaceChildren(make('div','empty','Gateway status unavailable.'))
    if(force)throw error
    return false
  }finally{if(activeRefreshTicket===ticket)activeRefreshTicket=null}
}
byId('gateway-close-editor').addEventListener('click',closeEditor)
byId('gateway-open-advanced').addEventListener('click',()=>openEditor('advanced'))
byId('gateway-new-alias').addEventListener('click',()=>{
  openEditor('alias')
  aliasEditorMode='new'
  editingAlias=null
  byId('gateway-alias').readOnly=false
  byId('gateway-alias').value=''
  byId('gateway-description').value=''
  byId('gateway-sprite').value=''
  for(const id of ['gateway-intelligence','gateway-intelligence-source','gateway-speed-start','gateway-speed-end','gateway-speed-basis','gateway-speed-source'])byId(id).value=''
  byId('gateway-intelligence-estimated').checked=false
  byId('gateway-output-limit').value='4096'
  byId('gateway-default').checked=false
  for(const item of byId('gateway-task-defaults').options)item.selected=false
  byId('gateway-copy-alias').value=''
  byId('gateway-deployment').selectedIndex=0
  updateAliasOptions()
  const deployment=routes?.deployments?.[byId('gateway-deployment').value]
  byId('gateway-min-context').value=deployment?.kind==='chat'?Math.min(8192,deployment.context):''
  byId('gateway-min-context-row').hidden=deployment?.kind!=='chat'
  byId('gateway-output-limit-row').hidden=deployment?.kind!=='chat'
  byId('gateway-default-row').hidden=deployment?.kind!=='chat'
})
byId('gateway-new-preset').addEventListener('click',async()=>{
  openEditor('profile')
  byId('gateway-profile-source-alias').value=''
  await readProfile(byId('gateway-profile-deployment').value)
})
byId('gateway-copy-alias').addEventListener('change',event=>copyAlias(event.target.value))
byId('gateway-profile-source-alias').addEventListener('change',async event=>{
  const row=routes?.aliases?.[event.target.value];if(!row)return
  byId('gateway-profile-deployment').value=row.deployment
  await readProfile(row.deployment)
})
byId('gateway-deployment').addEventListener('change',()=>{
  updateAliasOptions()
  const hidden=routes?.deployments?.[byId('gateway-deployment').value]?.kind!=='chat'
  byId('gateway-min-context-row').hidden=hidden
  byId('gateway-output-limit-row').hidden=hidden
  byId('gateway-default-row').hidden=hidden
})
byId('gateway-register-external').addEventListener('click',()=>{
  const value={name:byId('gateway-external-name').value.trim(),kind:byId('gateway-external-kind').value,
    model:byId('gateway-external-model').value.trim(),base_url:byId('gateway-external-url').value.trim(),
    node:byId('gateway-external-node').value,resource_group:byId('gateway-external-group').value.trim()}
  if(value.kind==='chat')value.context=numberValue('gateway-external-context')
  if(byId('gateway-external-ram').value.trim())value.ram_required_mb=numberValue('gateway-external-ram')
  act('/api/control/external-service',value,'Service registered. Add an alias to route requests.')
})
byId('gateway-register-service').addEventListener('click',()=>{
  const value={name:byId('gateway-service-name').value.trim(),kind:byId('gateway-service-kind').value,
    model:byId('gateway-service-model').value.trim(),base_url:byId('gateway-service-url').value.trim(),
    node:byId('gateway-service-node').value,resource_group:byId('gateway-service-group').value.trim(),
    profile:{executable:byId('gateway-service-executable').value.trim(),working_directory:byId('gateway-service-directory').value.trim(),
      arguments:byId('gateway-service-arguments').value.split('\n').map(line=>line.trim()).filter(Boolean),port:numberValue('gateway-service-port')}}
  for(const [field,id] of [['ram_required_mb','gateway-service-ram'],['vram_required_mb','gateway-service-vram'],['latency_ms','gateway-service-latency']])if(byId(id).value.trim())value[field]=numberValue(id)
  if(byId('gateway-service-adapter').value==='sprite')value.adapter='sprite'
  act('/api/control/service',value,'Service saved. Add or edit an alias to route requests.')
})
async function act(path,value,success,feedback){
  if(controlBusy)return result('Another model operation is still running.',true)
  controlBusy=true;++refreshTicket
  const alias=value?.alias, candidates=alias?[routes?.aliases?.[alias]?.deployment,...(routes?.aliases?.[alias]?.alternates||[])]:[]
  const expected=path==='/api/control/load'?true:path==='/api/control/unload'?false:null
  try{
    result('Working…')
    if(alias)actionFeedback[alias]=expected===false?'Unloading…':'Loading…'
    if(feedback)feedback.textContent=actionFeedback[alias]||'Working…'
    await request(path,value)
    let verified=expected===null
    for(let attempt=0;attempt<(expected===null?1:3);attempt++){
      await refresh(true)
      if(expected===null||candidates.some(name=>routes?.deployments?.[name]?.ready)===expected){verified=true;break}
    }
    if(!verified)throw new Error(`Model still reports ${expected?'unloaded':'loaded'}; check the worker status.`)
    if(alias)actionFeedback[alias]=success
    renderCards()
    result(success)
  }catch(error){
    if(alias)actionFeedback[alias]=error.message
    if(feedback)feedback.textContent=error.message
    renderCards();result(error.message,true)
  }finally{controlBusy=false}
}
function numberValue(id){return Number(byId(id).value)}
function updateSlotContext(){
  const total=Number(byId('gateway-context').value),slots=Number(byId('gateway-parallel').value)
  const target=byId('gateway-slot-context')
  target.textContent=total>0&&Number.isInteger(slots)&&slots>0
    ? `${(total/slots).toLocaleString()} tokens per chat (${total.toLocaleString()} total ÷ ${slots} slots)`
    : ''
}
for(const id of ['gateway-context','gateway-parallel'])byId(id).addEventListener('input',updateSlotContext)
function editTemplate(){
  if(!template)throw new Error('Read current settings first.')
  const value={...template}
  value.model=modelFromPath(byId('gateway-model-path').value.trim())
  value.node_id=byId('gateway-node-id').value.trim()
  value.model_path=byId('gateway-model-path').value.trim()
  value.runtime_path=byId('gateway-runtime-path').value.trim()
  value.port=numberValue('gateway-port')
  value.backend=byId('gateway-backend').value
  for(const [field,id] of [['context_size','gateway-context'],['parallel','gateway-parallel'],['gpu_layers','gateway-gpu-layers'],['threads','gateway-threads'],['cache_ram_mb','gateway-cache-ram'],['reasoning_budget','gateway-reasoning']])value[field]=numberValue(id)
  value.kv_offload=byId('gateway-kv-offload').checked
  value.kv_use_unified=byId('gateway-kv-unified').checked
  return value
}
async function readProfile(name){
  template=null;savedPreset=null;byId('gateway-profile-name').value='';testMessage('')
  byId('gateway-slot-context').textContent=''
  const editable=testSupported(name)
  for(const id of ['gateway-save-profile','gateway-test-profile','gateway-activate-profile'])byId(id).disabled=!editable
  try{
    const current=await request('/api/profile-template?deployment='+encodeURIComponent(name))
    template=current
    for(const [field,id] of [['model','gateway-model-id'],['node_id','gateway-node-id'],['model_path','gateway-model-path'],['runtime_path','gateway-runtime-path'],['port','gateway-port'],['backend','gateway-backend'],['context_size','gateway-context'],['parallel','gateway-parallel'],['gpu_layers','gateway-gpu-layers'],['threads','gateway-threads'],['cache_ram_mb','gateway-cache-ram'],['reasoning_budget','gateway-reasoning']])byId(id).value=current[field]??(field==='backend'?'gpu':'')
    byId('gateway-model-id').value=modelFromPath(current.model_path||'')
    updateSlotContext()
    byId('gateway-kv-offload').checked=current.kv_offload!==false
    byId('gateway-kv-unified').checked=current.kv_use_unified===true
    if(!editable)testMessage('This worker uses a fixed measured profile. Custom presets and isolated tests are unavailable; these settings are read only.')
    else testMessage('Enter a new preset name, save it, then test it here.')
    result(`Loaded ${name} settings. Unshown settings are preserved when you save a preset.`)
  }catch(error){testMessage(error.message,true);result(error.message,true)}
}
byId('gateway-model-path').addEventListener('input',()=>{byId('gateway-model-id').value=modelFromPath(byId('gateway-model-path').value.trim())})
byId('gateway-read-profile').addEventListener('click',()=>readProfile(byId('gateway-profile-deployment').value))
byId('gateway-profile-deployment').addEventListener('change',()=>readProfile(byId('gateway-profile-deployment').value))
byId('gateway-save-profile').addEventListener('click',async()=>{
  try{
    const name=byId('gateway-profile-name').value.trim()
    const settings=editTemplate(),deployment=byId('gateway-profile-deployment').value
    await request('/api/control/profile',{name,settings})
    savedPreset={name,deployment,settings:JSON.stringify(settings)}
    testMessage(`Saved ${name}. Test it here when the worker is idle.`)
    result(`Saved ${name}. Activate it separately when the worker is idle.`)
  }catch(error){testMessage(error.message,true);result(error.message,true)}
})
byId('gateway-activate-profile').addEventListener('click',()=>{
  const name=byId('gateway-profile-name').value.trim()
  if(!savedPreset||name!==savedPreset.name||byId('gateway-profile-deployment').value!==savedPreset.deployment||JSON.stringify(editTemplate())!==savedPreset.settings)return result('Save the current settings as a new preset before activating.',true)
  act('/api/control/activate',{deployment:byId('gateway-profile-deployment').value,profile:name},`Activated ${name}`)
})
byId('gateway-test-profile').addEventListener('click',async()=>{
  const name=byId('gateway-profile-name').value.trim()
  if(!savedPreset||name!==savedPreset.name||byId('gateway-profile-deployment').value!==savedPreset.deployment||JSON.stringify(editTemplate())!==savedPreset.settings){
    const message='Enter a new preset name and save the current settings before testing. Save again after any edits.'
    testMessage(message,true);return result(message,true)
  }
  const button=byId('gateway-test-profile');button.disabled=true
  try{
    testMessage('Testing the saved preset. Model loading and the short request can take several minutes; previous models will be restored.')
    result('Testing profile and recording resource use…')
    const report=await request('/api/control/test-profile',{
      deployment:byId('gateway-profile-deployment').value,profile:name,max_tokens:256})
    testMessage(`Additional RAM: ${report.additional_ram_mb.toLocaleString()} MiB\nPeak CPU: ${report.peak_cpu_percent??'unknown'}%\nPeak GPU memory: ${report.peak_gpu_memory_mb??'unknown'} MiB\nPeak GPU use: ${report.peak_gpu_percent??'unknown'}%\nPrevious models restored: ${report.restored?'yes':'no'}\nRecord: ${report.record}`)
    result(`Tested ${name}; prior models restored.`)
    await refresh()
  }catch(error){testMessage(error.message,true);result(error.message,true)}
  finally{button.disabled=false}
})
byId('gateway-register-deployment').addEventListener('click',()=>{
  const value={name:byId('gateway-new-deployment').value.trim(),profile:byId('gateway-profile-name').value.trim(),
    resource_group:byId('gateway-resource-group').value.trim(),node:byId('gateway-new-node').value,
    exclusive_node:byId('gateway-exclusive-node').checked}
  if(byId('gateway-local-port').value.trim())value.local_port=numberValue('gateway-local-port')
  if(byId('gateway-ram-required').value.trim())value.ram_required_mb=numberValue('gateway-ram-required')
  act('/api/control/deployment',value,'Local deployment registered')
})
byId('gateway-save-alias').addEventListener('click',async()=>{
  const deployment=byId('gateway-deployment').value
  const value={alias:byId('gateway-alias').value.trim(),deployment,
    description:byId('gateway-description').value.trim(),
    sprite:byId('gateway-sprite').value,
    alternates:selected(byId('gateway-alternates')),default_for:selected(byId('gateway-task-defaults'))}
  if(byId('gateway-intelligence').value.trim())value.intelligence_index=numberValue('gateway-intelligence')
  value.intelligence_estimated=byId('gateway-intelligence-estimated').checked
  for(const [field,id] of Object.entries({intelligence_source:'gateway-intelligence-source',
      speed_basis:'gateway-speed-basis',speed_source:'gateway-speed-source'})){
    if(byId(id).value.trim())value[field]=byId(id).value.trim()
  }
  if(byId('gateway-speed-start').value.trim())value.speed_start_tps=numberValue('gateway-speed-start')
  if(byId('gateway-speed-end').value.trim())value.speed_end_tps=numberValue('gateway-speed-end')
  if(aliasEditorMode==='edit')value.previous_alias=editingAlias
  if(routes?.deployments?.[deployment]?.kind==='chat'){
    value.minimum_context=numberValue('gateway-min-context')
    value.output_limit=numberValue('gateway-output-limit')
    value.default=byId('gateway-default').checked
  }
  if(aliasEditorMode==='new'&&routes?.aliases?.[value.alias])return result('That alias already exists. Choose a new name or use Edit alias.',true)
  try{
    await request('/api/control/alias',value)
    await refresh(true);closeEditor()
    result(value.previous_alias&&value.previous_alias!==value.alias
      ? `Renamed alias to ${value.alias}. OpenChamber will refresh automatically.`
      : `Saved alias ${value.alias}. OpenChamber will refresh automatically.`)
  }catch(error){result(error.message,true)}
})
byId('gateway-resources-deployment').addEventListener('change',()=>{
  const row=routes?.deployments?.[byId('gateway-resources-deployment').value]
  byId('gateway-resources-port').value=row?.manager==='secondary-local'?row.local_port:''
  byId('gateway-resources-ram').value=row?.ram_required_mb??''
  byId('gateway-resources-exclusive').checked=row?.exclusive_node===true
})
byId('gateway-save-port').addEventListener('click',()=>act('/api/control/deployment-port',{
  deployment:byId('gateway-resources-deployment').value,
  local_port:numberValue('gateway-resources-port')},'Tunnel port changed'))
byId('gateway-save-resources').addEventListener('click',()=>act('/api/control/resources',{
  deployment:byId('gateway-resources-deployment').value,
  ram_required_mb:byId('gateway-resources-ram').value.trim()?numberValue('gateway-resources-ram'):null,
  exclusive_node:byId('gateway-resources-exclusive').checked},'Measured capacity saved'))
refresh();setInterval(refresh,10000)
