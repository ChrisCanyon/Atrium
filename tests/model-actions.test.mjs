import assert from 'node:assert/strict'
import {test} from 'node:test'
import {createModelActions} from '../web/model-actions.js'

class Element {
  constructor(tag){this.tag=tag;this.children=[];this.attributes={};this.handlers={}}
  append(...children){this.children.push(...children)}
  setAttribute(name,value){this.attributes[name]=value}
  addEventListener(name,handler){this.handlers[name]=handler}
}
const document={createElement:tag=>new Element(tag)}
const entry={id:'chat',label:'Chat',node_role:'secondary',managed:true,loaded:false}
const node={id:'worker',label:'Spare PC',status:'online'}
function card(append,model=entry,worker=node,busy=false){const block=new Element('article');append(block,model,worker,busy);return block.children[0]}

test('load and unload use the existing same-origin API with an explicit node',async()=>{
  for(const loaded of [false,true]){
    const calls=[];let refreshed=0,redrawn=0
    const append=createModelActions({document,render:()=>redrawn++,refresh:async()=>refreshed++,
      fetch:async(path,options)=>{calls.push({path,body:JSON.parse(options.body)});return {ok:true,json:async()=>({})}}})
    const group=card(append,{...entry,loaded}),button=group.children[0]
    assert.equal(button.textContent,loaded?'Unload':'Load')
    await button.handlers.click()
    assert.deepEqual(calls,[{path:'/api/control/'+(loaded?'unload':'load'),body:{alias:'chat',node:'secondary'}}])
    assert.equal(refreshed,1);assert.equal(redrawn,2)
  }
})

test('offline, reserved, and processing workers disable actions; external services have no fake control',()=>{
  const append=createModelActions({document,render(){},refresh(){}})
  for(const [worker,busy,reason] of [[{...node,status:'offline'},false,'offline'],[{...node,reserved:true},false,'reserved'],[node,true,'processing']]){
    const button=card(append,entry,worker,busy).children[0]
    assert.equal(button.disabled,true);assert.match(button.title,new RegExp(reason))
  }
  assert.equal(card(append,{...entry,managed:false}),undefined)
})

test('pending state survives redraw and prevents duplicate or conflicting actions on the same node',async()=>{
  let resolve;let calls=0
  const pending=new Promise(done=>resolve=done)
  const append=createModelActions({document,render(){},refresh:async()=>{},fetch:()=>{calls++;return pending}})
  const original=card(append).children[0],first=original.handlers.click()
  assert.equal(card(append).children[0].textContent,'Loading…')
  assert.equal(card(append,{...entry,id:'another'}).children[0].disabled,true)
  assert.equal(card(append,entry,{...node,id:'other-node'}).children[0].disabled,false)
  await original.handlers.click();assert.equal(calls,1)
  resolve({ok:true,json:async()=>({})});await first
  assert.equal(card(append,{...entry,loaded:true}).children[0].textContent,'Unload')
})

test('backend rejection is shown safely after refresh redraws and controls become usable again',async()=>{
  const append=createModelActions({document,render(){},refresh:async()=>{},
    fetch:async()=>({ok:false,status:409,json:async()=>({error:{message:'Worker is reserved <test>'}})})})
  await card(append).children[0].handlers.click()
  const rendered=card(append)
  assert.equal(rendered.children[0].disabled,false)
  assert.equal(rendered.children[1].textContent,'Worker is reserved <test>')
  assert.match(rendered.children[1].className,/error/)
})
