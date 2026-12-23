// Offline DOM/fetch contract; no real browser, network or device writes.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {pathToFileURL} from 'node:url';
import {resolve} from 'node:path';

const elements=new Map(), listeners=new Map();
globalThis.document={getElementById(id){
  if(!elements.has(id))elements.set(id,{value:'',textContent:'',disabled:false,dataset:{},
    handlers:{},addEventListener(e,fn){this.handlers[e]=fn;}});
  return elements.get(id);
}};
const el=id=>document.getElementById(id);
let timer, pin='test-pin', posts=[], next={status:'ACTIVE',active:true,maxA:14};
globalThis.window={
  prompt:()=>pin,
  addEventListener:(e,fn)=>listeners.set(e,fn),
  dispatchEvent:()=>{},
  setInterval:fn=>{timer=fn;},
  crypto:{randomUUID:()=> '11111111-1111-4111-8111-111111111111'}
};
globalThis.fetch=async(url,options)=>{
  if(url==='/web/commands/current')return {ok:true,json:async()=>({tesla:{active:false,chargeNow:next}})};
  assert.equal(url,'/web/commands/tesla');
  const body=JSON.parse(options.body);posts.push({body,pin:options.headers['X-Tesla-Control-Pin']});
  return {ok:true,json:async()=>({ok:true,command:body,derivedState:'UPDATED'})};
};
const code=readFileSync('frontend/settings/control/tesla-deadline.js','utf8')
  .replace('./tesla-deadline-estimate.mjs',pathToFileURL(resolve('frontend/settings/control/tesla-deadline-estimate.mjs')).href);
await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64'));
listeners.get('ems:tesla-command-rendered')({detail:{active:false,chargeNow:null}});
assert.equal(el('tesla-charge-now').disabled,false);
assert.equal(el('tesla-stop-now').disabled,true);
pin=null;
await el('tesla-charge-now').handlers.click();
assert.equal(posts.length,0);
pin='test-pin';
await el('tesla-charge-now').handlers.click();
assert.equal(posts.length,1);
assert.deepEqual({active:posts[0].body.active,chargeNow:posts[0].body.chargeNow,maxA:posts[0].body.maxA,deadline:posts[0].body.deadline},
  {active:false,chargeNow:true,maxA:14,deadline:''});
assert.equal(posts[0].body.currentSoc,null);
assert.equal(posts[0].pin,'test-pin');
await timer();
assert.equal(el('tesla-charge-now').disabled,true);
assert.equal(el('tesla-stop-now').disabled,false);
next={status:'DISCONNECTED',active:false,maxA:14};
await timer();
assert.equal(el('tesla-charge-now').disabled,false);
assert.equal(el('tesla-stop-now').disabled,true);
assert.match(el('tesla-charge-now-status').textContent,/losgekoppeld/);
assert.equal(posts.length,1,'disconnect rendering must never POST a start');
await el('tesla-charge-now').handlers.click();
assert.equal(posts.length,2);
pin='stop-pin';
await el('tesla-stop-now').handlers.click();
assert.equal(posts[2].body.active,false);
assert.notEqual(posts[2].body.chargeNow,true);
assert.equal(posts[2].pin,'stop-pin');
console.log('PASS: PIN start/stop, fixed manual 14 A without form input, automatic disconnect status');
