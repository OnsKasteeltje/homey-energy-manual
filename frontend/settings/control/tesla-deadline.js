import {estimateCharge,formatDuration,deadlineFeedback} from "./tesla-deadline-estimate.mjs";

const $=id=>document.getElementById(id);
let saving=false;
let savedValues=null;
let retryFingerprint=null;
let retryRequestId=null;
let manual=null;
let commandLoaded=false;
let pollInFlight=false;
let commandVersion=0;

function updateManualButtons(){
  const running=manual?.status==="ACTIVE"||manual?.status==="UNVERIFIED";
  const start=$("tesla-charge-now"),stop=$("tesla-stop-now");
  if(start)start.disabled=saving||!commandLoaded||running;
  if(stop)stop.disabled=saving||!commandLoaded||!running;
  const cancel=$("tesla-cancel");if(cancel)cancel.disabled=saving||running;
  const status=$("tesla-charge-now-status");
  if(status)status.textContent=!commandLoaded?"Opdrachtstatus laden…":
    manual?.status==="ACTIVE"?"Nu Laden actief · doel 3 × 14 A (geen bevestiging van fysieke laadstroom)":
    manual?.status==="UNVERIFIED"?"Opdracht ontvangen; uitvoering nog niet bevestigd.":
    manual?.status==="DISCONNECTED"?"Automatisch uitgeschakeld: Tesla losgekoppeld.":
    manual?.status==="CONNECTION_UNVERIFIED"||manual?.status==="INVALID_COMMAND"?
      "Uitgeschakeld: verbinding of opdracht niet betrouwbaar. Nieuwe PIN-opdracht nodig.":
      "Nu Laden uit.";
}
function renderManual(cmd){
  commandLoaded=true;
  manual=cmd?.chargeNow===true?{status:"UNVERIFIED"}:cmd?.chargeNow??null;
  updateManualButtons();
}
async function refreshManual(){
  if(saving||pollInFlight||!commandLoaded||!manual)return;
  pollInFlight=true;
  const version=commandVersion;
  try{
    const r=await fetch("/web/commands/current",{cache:"no-store"});
    if(!r.ok)throw new Error("Status niet beschikbaar");
    const j=await r.json();
    if(!saving&&version===commandVersion&&j?.tesla)renderManual(j.tesla);
  }catch(_){
    if(version===commandVersion&&manual?.status==="ACTIVE")manual={...manual,status:"UNVERIFIED"};
    updateManualButtons();
  }finally{pollInFlight=false;}
}


function values(){
  return {
    currentSoc:$("current-soc")?.value?.trim()===""?NaN:Number($("current-soc")?.value),
    targetSoc:$("target-soc")?.value?.trim()===""?NaN:Number($("target-soc")?.value),
    deadline:String($("deadline")?.value||"").trim(),
    maxA:$("max-a")?.value?.trim()===""?NaN:Number($("max-a")?.value)
  };
}
function validate(v){
  if(!Number.isFinite(v.currentSoc)||v.currentSoc<0||v.currentSoc>99)return "Controleer huidige SOC.";
  if(!Number.isFinite(v.targetSoc)||v.targetSoc<1||v.targetSoc>100||v.targetSoc<=v.currentSoc)return "Doel-SOC moet hoger zijn dan huidige SOC.";
  if(!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(v.deadline))return "Controleer de deadline.";
  // Pi validates future time in Europe/Amsterdam; browser time zones can differ.
  if(!Number.isFinite(v.maxA)||v.maxA<6||v.maxA>16)return "Maximale laadstroom moet 6–16 A zijn.";
  return "";
}
function renderEstimate(){
  const v=values();
  const duration=$("tesla-estimate-duration"),details=$("tesla-estimate-details"),feedback=$("tesla-estimate-feasibility");
  if(!duration||!details||!feedback)return;
  const estimate=estimateCharge(v.currentSoc,v.targetSoc,v.maxA);
  if(!estimate){
    duration.textContent="—";
    details.textContent="Vul geldige huidige en doel-SOC in (en maximaal 6–16 A) voor de indicatie.";
    feedback.textContent="";
    feedback.dataset.level="none";
    return;
  }
  duration.textContent=formatDuration(estimate.minutes);
  const amperage=estimate.assumedAmps?"voorlopig 3×10 A":"3×"+estimate.amps+" A";
  details.textContent=estimate.kwh.toFixed(1).replace(".",",")+" kWh · "+amperage+" · circa "+
    estimate.kw.toFixed(1).replace(".",",")+" kW";
  const verdict=deadlineFeedback(estimate,v.deadline,Date.now());
  feedback.textContent=verdict.text;
  feedback.dataset.level=verdict.level;
}

function sameValues(a,b){
  return Boolean(a&&b)&&["currentSoc","targetSoc","deadline","maxA"].every(k=>Object.is(a[k],b[k]));
}
function updateSaveButton(){
  const b=$("tesla-save");if(!b)return;
  if(saving){b.disabled=true;b.textContent="Opslaan…";return;}
  const unchanged=sameValues(values(),savedValues);
  b.disabled=unchanged;
  b.textContent=unchanged?"Opgeslagen":"Opslaan";
}
function setBusy(on){
  saving=on;
  updateSaveButton();
  updateManualButtons();
}
function message(text,state=""){
  const e=$("tesla-message");if(!e)return;e.textContent=text;e.dataset.state=state;
}
function accepted(cmd){
  if(!cmd)return;
  commandVersion++;
  renderManual(cmd);
  $("current-soc").value=cmd.currentSoc??"";
  $("target-soc").value=cmd.targetSoc??"";
  $("deadline").value=cmd.deadline??"";
  $("max-a").value=cmd.active===true?cmd.maxA??"":"";
  $("tesla-command-state").textContent=cmd.active===true?"ACTIEF":"INACTIEF";
  $("tesla-summary").textContent=cmd.active===true?`${cmd.currentSoc}% → ${cmd.targetSoc}% · uiterlijk ${String(cmd.deadline).replace("T"," ")} · max ${cmd.maxA} A`:"Geen actieve deadline-opdracht";
}
function clientRequestId(){
  // Idempotency only, not authentication.
  return window.crypto?.randomUUID?.() || "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g,c=>{
    const r=Math.floor(Math.random()*16);return(c==="x"?r:(r&3|8)).toString(16);
  });
}
function idempotencyKey(active,v,chargeNow=false){
  const fingerprint=JSON.stringify({active,chargeNow,...v});
  if(retryFingerprint!==fingerprint||!retryRequestId){
    retryFingerprint=fingerprint;
    retryRequestId=clientRequestId();
  }
  return retryRequestId;
}
async function submit(active,chargeNow=false){
  if(saving)return;
  const v=values(),problem=active?validate(v):"";
  if(problem){message(problem,"error");return;}
  const pin=window.prompt("Voer de Tesla-control PIN in:");
  if(pin===null)return;
  setBusy(true);
  message(chargeNow?"Nu Laden lokaal activeren…":active?"Deadline lokaal opslaan…":"Laadopdracht lokaal uitschakelen…","pending");
  try{
    const r=await fetch("/web/commands/tesla",{
      method:"POST",cache:"no-store",
      headers:{"Content-Type":"application/json","X-Tesla-Control-Pin":pin},
      body:JSON.stringify({active,deadline:active?v.deadline:"",currentSoc:active?v.currentSoc:null,
        targetSoc:active?v.targetSoc:null,maxA:chargeNow?14:active?v.maxA:11,
        ...(chargeNow?{chargeNow:true}:{}),clientRequestId:idempotencyKey(active,chargeNow?{}:v,chargeNow)})
    });
    const j=await r.json().catch(()=>({}));
    if(!r.ok||j?.ok!==true){
      throw new Error(r.status===403?"Gebruik de Tailscale-website voor opdrachten.":
        r.status===503?"Pi-commandservice niet geconfigureerd of beschikbaar.":
        j?.error||"HTTP "+r.status);
    }
    accepted(j.command);
    retryFingerprint=null;
    retryRequestId=null;
    savedValues=values();
    updateSaveButton();
    renderEstimate();
    message(chargeNow?"Nu Laden-opdracht opgeslagen; fysieke uitvoering nog niet bevestigd.":j.derivedState==="UPDATED"?"Pi heeft opdracht opgeslagen en verwerkt.":
      "Pi heeft opdracht opgeslagen; verwerking nog niet bevestigd.","ok");
    window.dispatchEvent(new Event("ems:tesla-command-saved"));
  }catch(e){message("Opslaan mislukt: "+(e.message||e),"error");}
  finally{setBusy(false);}
}
async function save(){return submit(true);}
async function cancel(){return submit(false);}
async function startNow(){return submit(false,true);}
async function stopNow(){return submit(false,false);}
$("tesla-charge-now")?.addEventListener("click",startNow);
$("tesla-stop-now")?.addEventListener("click",stopNow);
window.setInterval(refreshManual,10000);

$("tesla-save")?.addEventListener("click",save);
$("tesla-cancel")?.addEventListener("click",cancel);
window.addEventListener("ems:tesla-command-rendered",e=>{
  renderManual(e.detail);
  savedValues=values();
  updateSaveButton();
  renderEstimate();
});

["current-soc","target-soc","deadline","max-a"].forEach(id=>{
  $(id)?.addEventListener("input",()=>{
    updateSaveButton();
    renderEstimate();
    if(savedValues&&!sameValues(values(),savedValues))message("Wijzigingen nog niet opgeslagen.","pending");
  });
});

renderEstimate();
