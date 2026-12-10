import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import vm from 'node:vm'

class Element {
  constructor(tag){this.tag=tag;this.children=[];this.attributes={};this.style={setProperty(){}};this.classList={add(){},remove(){}}}
  append(...children){this.children.push(...children)}
  setAttribute(name,value){this.attributes[name]=value}
  addEventListener(){}
  set textContent(value){this.text=value}
  get textContent(){return (this.text||'')+this.children.map(child=>child.textContent||'').join(' ')}
}

async function dashboard(){
  const source=(await readFile(new URL('../web/dashboard.js',import.meta.url),'utf8')).replace("import {createModelActions} from '/model-actions.js'",'')
  const context=vm.createContext({
    document:{getElementById:()=>new Element('div'),createElement:tag=>new Element(tag),createElementNS:(_,tag)=>new Element(tag)},
    fetch:()=>new Promise(()=>{}),AbortController,setTimeout:()=>0,clearTimeout(){},setInterval(){},
    createModelActions:()=>()=>{},
  })
  vm.runInContext(source+';globalThis.renderPrefill=prefillStatus;globalThis.renderSlot=slotTile;globalThis.renderWorker=workerCard;globalThis.renderChart=tokenRateChart',context)
  return context
}

test('prefill shows uncached work, cached tokens, rate and progress bar',async()=>{
  const context=await dashboard(),card=new Element('article')
  context.renderPrefill(card,{processed_tokens:2000,total_tokens:8000,cached_tokens:64000,
    fraction:0.25,scope:'uncached',tps:55.5,stale:false})
  assert.match(card.textContent,/2,000 \/ 8,000 · 25%/)
  assert.match(card.textContent,/64,000 cached tokens/)
  assert.match(card.textContent,/55.5 tok\/s prefill/)
  const track=card.children[0].children[0].children[1]
  assert.equal(track.attributes['aria-valuenow'],'25')
})

test('unknown totals are indeterminate, stale samples are labelled, idle slots hide progress',async()=>{
  const context=await dashboard(),card=new Element('article')
  context.renderPrefill(card,{processed_tokens:100,total_tokens:null,cached_tokens:0,
    fraction:null,scope:'prompt',tps:null,stale:true})
  assert.match(card.textContent,/Waiting for next runtime update/)
  const track=card.children[0].children[1]
  assert.equal(track.attributes.role,'progressbar')
  assert.equal(track.attributes['aria-valuenow'],undefined)
  const slot=context.renderSlot({busy:true,prefill:{fraction:0.25,tps:42.5},recent_average_tps:9},null,0,'Treant')
  assert.match(slot.textContent,/Prefilling/)
  assert.match(slot.textContent,/42.5 tok\/s/)
  assert.doesNotMatch(slot.textContent,/Avg/)
})

test('loaded model headings retain the inventory intelligence and speed label',async()=>{
  const context=await dashboard(),node={id:'primary',status:'online'}
  const model={route_alias:'m1-abrams',alias:'physical-model',state:'idle'}
  const label='M1 Abrams (17 int) (131.3-89.8 t/s)'
  const entry={id:'m1-abrams',node_id:'primary',loaded:true,label}
  const card=context.renderWorker(node,[model],[],[],[entry],true,Date.now())
  const block=card.children.find(child=>child.className==='model-block')
  assert.equal(block.children[0].children[1].textContent,label)
  const fallback=context.renderWorker(node,[model],[],[],[],false,Date.now())
  assert.equal(fallback.children.find(child=>child.className==='model-block').children[0].children[1].textContent,'m1-abrams')
})

test('short completed replies remain visible between polls as averages, not live rates',async()=>{
  const context=await dashboard()
  const card=context.renderChart({state:'idle',token_rate_history:[[100000,0]],
    completed_rates:[{completed_ms:100000,tps:120,tokens:8}]},101000)
  assert.match(card.textContent,/Last reply 120.0 tok\/s/)
  assert.match(card.textContent,/Peak 120.0 tok\/s/)
  assert.match(card.textContent,/Dots: completed reply averages/)
  const svg=card.children[1]
  const dot=svg.children.find(child=>child.attributes.class==='token-rate-completed')
  assert.ok(dot)
  assert.match(dot.textContent,/Completed reply average: 120.0 tok\/s · 8 tokens/)
  const active=context.renderChart({state:'generating',dps:75,completed_rates:[{completed_ms:100000,tps:120,tokens:8}]},101000)
  assert.match(active.children[0].textContent,/75.0 tok\/s/)
})

test('slot presentation supports arbitrary caller-supplied art without model-specific code',async()=>{
  const context=await dashboard()
  const busy=context.renderSlot({busy:true},'custom-agent.png',0,'Assistant')
  const graphic=busy.children[0].children[0]
  assert.match(graphic.className,/slot-portrait working/)
  assert.equal(graphic.attributes['data-sprite'],'custom-agent.png')
  assert.match(graphic.attributes['aria-label'],/working/)
  assert.equal(graphic.children[0].src,'/sprites/custom-agent.png')
  const idle=context.renderSlot({busy:false},'custom-agent.png',0,'Assistant')
  assert.doesNotMatch(idle.children[0].children[0].className,/working/)
  assert.equal(idle.children[0].children[0].children[0].src,'/sprites/custom-agent.png')
})
