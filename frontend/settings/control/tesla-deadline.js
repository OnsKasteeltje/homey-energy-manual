import {availableMinutesInAmsterdam,estimateCharge,formatDuration,deadlineFeedback} from "./tesla-deadline-estimate.mjs";

const $=id=>document.getElementById(id);
let saving=false;
let savedCommand=null;
let savedValues=null;
let retryFingerprint=null;
let retryRequestId=null;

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
  b.textContent=unchanged?"Opgeslagen":"Deadline opslaan";
}
function setBusy(on){
  saving=on;
  $("tesla-now").disabled=on;
  $("tesla-cancel").disabled=on;
  updateSaveButton();
}
function message(text,state=""){
  const e=$("tesla-message");if(!e)return;e.textContent=text;e.dataset.state=state;
}
function accepted(cmd){
  if(!cmd)return;
  $("current-soc").value=cmd.currentSoc??"";
  $("target-soc").value=cmd.targetSoc??"";
  $("deadline").value=cmd.deadline??"";
  $("max-a").value=cmd.chargeNow?"":cmd.maxA??"";
  savedCommand=cmd;
  renderCommand();
}

// The badge follows the accepted command, even when the form contains a draft.
function renderCommand(){
  const cmd=savedCommand;
  if(!cmd)return;
  const badge=$("tesla-command-state"),summary=$("tesla-summary");
  function show(state,label,text){
    badge.dataset.state=state;
    if(badge.textContent!==label)badge.textContent=label;
    summary.textContent=text;
  }
  if(cmd.chargeNow===true)return show("manual","NU LADEN","3 × 14 A aangevraagd tot loskoppelen");
  if(cmd.active!==true)return show("inactive","INACTIEF","Geen actieve laadopdracht");
  const minutes=availableMinutesInAmsterdam(cmd.deadline,Date.now());
  if(minutes===null)return show("unknown","ONBEKEND","Controleer het tijdstip van de deadline.");
  const [date,time]=cmd.deadline.split("T");
  const when=date.split("-").reverse().join("-")+" om "+time;
  if(minutes<=0)return show("expired","VERSTREKEN","De deadline van "+when+" is verstreken.");
  show("active","ACTIEF",`${cmd.currentSoc}% → ${cmd.targetSoc}% · uiterlijk ${when} · max ${cmd.maxA} A`);
}
function clientRequestId(){
  // Idempotency only, not authentication.
  return window.crypto?.randomUUID?.() || "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g,c=>{
    const r=Math.floor(Math.random()*16);return(c==="x"?r:(r&3|8)).toString(16);
  });
}
function idempotencyKey(active,v){
  const fingerprint=JSON.stringify({active,...v});
  if(retryFingerprint!==fingerprint||!retryRequestId){
    retryFingerprint=fingerprint;
    retryRequestId=clientRequestId();
  }
  return retryRequestId;
}
async function submit(active,manual=false){
  if(saving)return;
  const v=manual?{mode:"CHARGE_NOW"}:values(),problem=active&&!manual?validate(v):"";
  if(problem){message(problem,"error");return;}
  const pin=window.prompt(manual?"Nu Laden vervangt de deadline. Voer de Tesla-control PIN in:":"Voer de Tesla-control PIN in:");
  if(pin===null)return;
  setBusy(true);
  message(manual?"Nu Laden aanvragen…":active?"Deadline lokaal opslaan…":"Opdracht uitschakelen…","pending");
  try{
    const r=await fetch("/web/commands/tesla",{
      method:"POST",cache:"no-store",
      headers:{"Content-Type":"application/json","X-Tesla-Control-Pin":pin},
      body:JSON.stringify(manual?{active:true,...v,clientRequestId:idempotencyKey(true,v)}:{active,deadline:active?v.deadline:"",currentSoc:active?v.currentSoc:null,
        targetSoc:active?v.targetSoc:null,maxA:active?v.maxA:11,clientRequestId:idempotencyKey(active,v)})
    });
    const j=await r.json().catch(()=>({}));
    if(!r.ok||j?.ok!==true){
      throw new Error(j?.error==="TESLA_NOT_CONNECTED_OR_STALE"?"Geen recente bevestiging dat de Tesla is aangesloten.":
        r.status===401?"Onjuiste pincode.":r.status===403?"Gebruik de Tailscale-website voor opdrachten.":
        r.status===503?"Pi-commandservice niet geconfigureerd of beschikbaar.":
        j?.error||"HTTP "+r.status);
    }
    accepted(j.command);
    retryFingerprint=null;
    retryRequestId=null;
    savedValues=values();
    updateSaveButton();
    renderEstimate();
    message(j.derivedState==="UPDATED"?"Pi heeft opdracht opgeslagen en verwerkt.":
      "Pi heeft opdracht opgeslagen; verwerking nog niet bevestigd.","ok");
    window.dispatchEvent(new Event("ems:tesla-command-saved"));
  }catch(e){message("Opslaan mislukt: "+(e.message||e),"error");}
  finally{setBusy(false);}
}
async function save(){return submit(true);}
async function cancel(){return submit(false);}

$("tesla-now")?.addEventListener("click",()=>submit(true,true));
$("tesla-save")?.addEventListener("click",save);
$("tesla-cancel")?.addEventListener("click",cancel);
window.addEventListener("ems:tesla-command-rendered",event=>{
  accepted(event.detail);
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

async function refreshStatus(){
  if(saving||document.hidden||!savedCommand)return;
  renderCommand();
  renderEstimate();
  const previous=savedCommand;
  try{
    const response=await fetch("/web/commands/current",{cache:"no-store"});
    if(!response.ok)return;
    const cmd=(await response.json()).tesla;
    if(!cmd?.requestId||saving||savedCommand!==previous||cmd.requestId===previous.requestId)return;
    if(sameValues(values(),savedValues)){
      accepted(cmd);
      savedValues=values();
      updateSaveButton();
      renderEstimate();
      message("");
    }else{
      savedCommand=cmd;
      renderCommand();
      message("Opdracht gewijzigd. Je invoer is nog niet opgeslagen.","pending");
    }
  }catch{ /* Keep the last accepted command during a network interruption. */ }
}
window.setInterval(refreshStatus,15000);
window.addEventListener("visibilitychange",refreshStatus);
