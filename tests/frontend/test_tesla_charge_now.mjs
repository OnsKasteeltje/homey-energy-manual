import assert from "node:assert/strict";
import {readFileSync} from "node:fs";

const html=readFileSync("frontend/settings/index.html","utf8");
const fields=new Map([...html.matchAll(/id="([^"]+)"/g)].map(([,id])=>[id,{
  value:"",dataset:{},addEventListener(event,fn){this[event]=fn;}
}]));
const get=id=>fields.get(id);
globalThis.document={getElementById:get};
let pin=null,poll,request;
globalThis.window={addEventListener(){},dispatchEvent(){},prompt:()=>pin,setInterval(fn){poll=fn;}};
globalThis.fetch=async (url,options)=>{
  if(url==="/web/commands/current")return {ok:true,json:async()=>({tesla:{requestId:"stopped",active:false}})};
  request={url,headers:options.headers,body:JSON.parse(options.body)};
  return {ok:true,json:async()=>({ok:true,command:{requestId:"manual",chargeNow:true,active:false,maxA:14}})};
};
await import("../../frontend/settings/control/tesla-deadline.js");
await get("tesla-now").click();
assert.equal(request,undefined);
pin="example";
await get("tesla-now").click();
assert.equal(request.url,"/web/commands/tesla");
assert.equal(request.headers["X-Tesla-Control-Pin"],pin);
assert.deepEqual(request.body,{mode:"CHARGE_NOW",active:true,clientRequestId:request.body.clientRequestId});
assert.ok(request.body.clientRequestId);
assert.equal(get("tesla-command-state").textContent,"NU LADEN");
get("target-soc").value="90";
await poll();
assert.equal(get("tesla-command-state").textContent,"INACTIEF");
assert.equal(get("target-soc").value,"90");
