// Lifecycle controls keep pending/error state outside the frequently redrawn cards.
export function createModelActions({refresh,render,document:doc=globalThis.document,fetch:send=globalThis.fetch}){
  const operations=new Map()
  return function appendActions(block,entry,node,busy=false){
    if(!entry?.managed||!entry.node_role)return
    const operation=operations.get(node.id),pending=operation?.pending===true
    const action=entry.loaded?'unload':'load'
    const active=pending&&operation.alias===entry.id
    const group=doc.createElement('div');group.className='model-actions'
    const button=doc.createElement('button');button.type='button'
    button.className='model-action'+(entry.loaded?' unload':'')
    button.textContent=active?(operation.action==='load'?'Loading…':'Unloading…'):(entry.loaded?'Unload':'Load')
    button.setAttribute('aria-label',`${entry.loaded?'Unload':'Load'} ${entry.label||entry.id} on ${node.label||node.id}`)
    const blocked=node.status!=='online'?'Node offline':node.reserved?'Worker reserved':busy?'Worker is processing a request':pending?'Another model operation is running':''
    button.disabled=Boolean(blocked)
    button.title=blocked||`${entry.loaded?'Unload':'Load'} on ${node.label||node.id}`
    group.append(button)
    if(operation?.alias===entry.id&&operation.message){
      const feedback=doc.createElement('span');feedback.className='model-action-feedback'+(operation.error?' error':'')
      feedback.setAttribute('role','status');feedback.textContent=operation.message;group.append(feedback)
    }
    button.addEventListener('click',async()=>{
      if(button.disabled||operations.get(node.id)?.pending)return
      const state={alias:entry.id,action,pending:true,message:action==='load'?'Loading model…':'Unloading model…'}
      operations.set(node.id,state);render()
      try{
        const response=await send('/api/control/'+action,{method:'POST',cache:'no-store',
          headers:{'Content-Type':'application/json'},body:JSON.stringify({alias:entry.id,node:entry.node_role})})
        let result
        try{result=await response.json()}catch{throw new Error(`Model operation failed (${response.status}).`)}
        if(!response.ok)throw new Error(result?.error?.message||`Model operation failed (${response.status}).`)
        state.message=action==='load'?'Model loaded.':'Model unloaded.'
        await refresh()
      }catch(error){state.message=error.message;state.error=true}
      finally{state.pending=false;render()}
    })
    block.append(group)
  }
}
