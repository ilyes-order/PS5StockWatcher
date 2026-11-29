const $ = (id) => document.getElementById(id);
const labels = {available:"Disponible",unavailable:"Indisponible",uncertain:"Incertain",error:"Erreur"};
const dashboardURL = "https://ilyes-order.github.io/PS5StockWatcher/";
const dateFmt = new Intl.DateTimeFormat("fr-FR",{dateStyle:"medium",timeStyle:"medium",timeZone:"Europe/Paris"});
const shortFmt = new Intl.DateTimeFormat("fr-FR",{day:"2-digit",month:"2-digit",hour:"2-digit",minute:"2-digit",timeZone:"Europe/Paris"});
const dayFmt = new Intl.DateTimeFormat("fr-FR",{day:"2-digit",month:"short",timeZone:"Europe/Paris"});
const esc = s => String(s ?? "").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const price = n => n !== null && n !== undefined && Number.isFinite(Number(n)) ? `${Number(n).toFixed(2).replace(".",",")} €` : "—";
const validDate = s => { const d=new Date(s); return Number.isNaN(d.valueOf())?null:d; };
const fmtDate = (s,compact=false) => { const d=validDate(s); return d?(compact?shortFmt:dateFmt).format(d):"Date inconnue"; };
const timestamp = r => validDate(r.timestamp)?.valueOf() ?? 0;
const statusText = r => labels[r.status]||"Inconnu";
let dataset = {checks:[],notifications:[]};
let rowsForTable=[];
let pageSize=100;
let lastFetchAt=null;

function checkStats(rows){
  const errors=rows.filter(r=>r.status==="error"),successes=rows.length-errors.length;
  const durations=rows.filter(r=>r.duration_ms!==null&&r.duration_ms!==undefined&&Number.isFinite(Number(r.duration_ms))).map(r=>Number(r.duration_ms));
  const ordered=[...rows].sort((a,b)=>timestamp(a)-timestamp(b));
  let consecutive=0;for(let i=ordered.length-1;i>=0&&ordered[i].status==="error";i--)consecutive++;
  let recovery=null;for(let i=ordered.length-1;i>0;i--)if(ordered[i-1].status==="error"&&ordered[i].status!=="error"){recovery=ordered[i];break;}
  let previousError=0;const notificationEvents=[];
  for(const r of ordered){
    if(r.status==="error"){
      previousError++;
      if(previousError===3)notificationEvents.push({type:"repeated-errors",timestamp:r.timestamp,title:"Trois erreurs consécutives",detail:r.error||r.source||"Échec de vérification"});
    }else{
      if(previousError>=3)notificationEvents.push({type:"recovery",timestamp:r.timestamp,title:"Reprise après erreurs",detail:`Le contrôle est redevenu exploitable après ${previousError} erreur(s).`});
      if(r.status==="available"&&(ordered[ordered.indexOf(r)-1]?.status!=="available")) notificationEvents.push({type:"availability",timestamp:r.timestamp,title:"Disponibilité détectée",detail:`${price(r.price)} · confiance ${r.confidence||"inconnue"}`});
      if(r.status==="available"&&Number.isFinite(Number(r.price))&&Number(r.price)>350)notificationEvents.push({type:"high-price",timestamp:r.timestamp,title:"Prix supérieur à 350 €",detail:`Prix détecté : ${price(r.price)}. Le plafond strict reste inchangé.`});
      previousError=0;
    }
  }
  for(const event of dataset.notifications||[]){
    if(event.type==="notification_prepared")notificationEvents.push({type:"telegram-prepared",timestamp:event.timestamp,title:"Alerte préparée",detail:"Message placé dans l’outbox persistante. Aucun envoi n’est encore confirmé."});
    if(event.type==="notification_send_attempted")notificationEvents.push({type:"telegram-attempted",timestamp:event.timestamp,title:"Envoi Telegram tenté",detail:`Appel à l’API Telegram lancé (tentative ${event.attempts||"inconnue"}) ; en attente de confirmation.`});
    if(event.type==="notification_sent")notificationEvents.push({type:"telegram-confirmed",timestamp:event.timestamp,title:"Notification Telegram confirmée",detail:"Telegram a confirmé l’acceptation du message."});
    if(event.type==="notification_delivery_uncertain")notificationEvents.push({type:"telegram-uncertain",timestamp:event.timestamp,title:"Envoi Telegram non confirmé",detail:`Résultat ambigu${event.attempts?` après la tentative ${event.attempts}`:""} ; aucun statut d’envoi confirmé.`});
    if(event.type==="notification_exhausted")notificationEvents.push({type:"telegram-uncertain",timestamp:event.timestamp,title:"Tentatives Telegram épuisées",detail:`Aucune confirmation disponible après ${event.attempts||"plusieurs"} tentative(s).`});
    if(event.type==="notification_cancelled")notificationEvents.push({type:"telegram-cancelled",timestamp:event.timestamp,title:"Alerte préparée annulée",detail:"Une rupture confirmée a été observée avant la tentative d’envoi."});
  }
  notificationEvents.sort((a,b)=>new Date(b.timestamp)-new Date(a.timestamp));
  const latest=[...rows].sort((a,b)=>timestamp(b)-timestamp(a))[0],lastSuccess=[...rows].filter(r=>r.status!=="error").sort((a,b)=>timestamp(b)-timestamp(a))[0],lastError=[...rows].filter(r=>r.status==="error").sort((a,b)=>timestamp(b)-timestamp(a))[0];
  const ageMin=latest?Math.max(0,(Date.now()-timestamp(latest))/60000):null;
  let monitor="Impossible à déterminer",monitorClass="unknown",freshness="Inconnue";
  if(latest&&ageMin!==null){
    if(ageMin<=7){monitor=latest.status==="error"?"Active · dernière tentative en erreur":"Active";monitorClass=latest.status==="error"?"warning":"good";freshness="Données récentes";}
    else if(ageMin<=15){monitor="En retard";monitorClass="warning";freshness="Contrôle légèrement en retard";}
    else {monitor="Interrompue";monitorClass="bad";freshness="Données anciennes";}
  }
  $("monitor-state").textContent=monitor;$("monitor-state").className=monitorClass;
  $("health-state").textContent=freshness;$("health-state").className=`health-state ${monitorClass}`;
  $("check-age").textContent=ageMin===null?"Indisponible":`${Math.floor(ageMin)} min`;
  $("check-delay").textContent=ageMin===null?"Indisponible":`${Math.max(0,Math.floor(ageMin-5))} min`;
  $("consecutive-errors").textContent=String(consecutive);
  $("success-rate").textContent=rows.length?`${(successes/rows.length*100).toFixed(1).replace(".",",")} % (${successes}/${rows.length})`:"Indisponible";
  $("error-rate").textContent=rows.length?`${(errors.length/rows.length*100).toFixed(1).replace(".",",")} % (${errors.length}/${rows.length})`:"Indisponible";
  $("average-duration").textContent=durations.length?`${Math.round(durations.reduce((a,b)=>a+b,0)/durations.length)} ms · ${durations.length} mesures`:"Indisponible";
  $("last-error").textContent=lastError?fmtDate(lastError.timestamp,true):"Aucune erreur archivée";
  $("last-recovery").textContent=recovery?fmtDate(recovery.timestamp,true):"Aucune reprise identifiable";
  $("last-success").textContent=lastSuccess?fmtDate(lastSuccess.timestamp,true):"Aucun contrôle réussi";
  $("health-foot").textContent=rows.length?`${freshness}. Seuils calculés sur l’horodatage réel : actif ≤ 7 min, en retard ≤ 15 min, interrompu au-delà. ${durations.length} durée(s) mesurée(s).`:"Aucune donnée n’est disponible pour calculer la santé.";
  return {latest,lastSuccess,lastError,errors,successes,consecutive,notificationEvents};
}

function periodStart(value){if(value==="all")return dataset.checks.length?Math.min(...dataset.checks.map(timestamp)):Date.now();const ms=value==="1"?86400000:Number(value)*86400000;return Date.now()-ms;}
function selectedRows(){const value=$("chart-period").value,start=periodStart(value);return dataset.checks.filter(r=>timestamp(r)>=start);}
function groupByDate(rows, period){
  const now=new Date(),days=period==="1"?1:period==="all"?Math.max(1,Math.ceil((Date.now()-periodStart("all"))/86400000)):Number(period);
  if(period==="1"){
    const hour=Math.floor(Date.now()/3600000)*3600000,start=hour-23*3600000;
    const fmtHour=new Intl.DateTimeFormat("fr-FR",{hour:"2-digit",timeZone:"Europe/Paris"});
    const arr=Array.from({length:24},(_,i)=>({key:i,label:fmtHour.format(new Date(start+i*3600000)),rows:[]}));
    for(const r of rows){const t=timestamp(r),ix=Math.floor((t-start)/3600000);if(ix>=0&&ix<24)arr[ix].rows.push(r);}return arr;
  }
  const keyDate=d=>new Intl.DateTimeFormat("sv-SE",{timeZone:"Europe/Paris",year:"numeric",month:"2-digit",day:"2-digit"}).format(d);
  const ordinal=k=>Date.parse(`${k}T00:00:00Z`)/86400000;
  const today=keyDate(new Date()),earliest=period==="all"&&rows.length?rows.reduce((a,r)=>{const d=validDate(r.timestamp);return d?Math.min(a,ordinal(keyDate(d))):a;},ordinal(today)):ordinal(today)-(days-1);
  const span=Math.max(1,ordinal(today)-earliest+1),step=Math.max(1,Math.ceil(span/180)),count=Math.ceil(span/step);
  const arr=Array.from({length:count},(_,i)=>{const d=new Date((earliest+i*step)*86400000+12*3600000),key=d.toISOString().slice(0,10);return {key,label:dayFmt.format(d),start:earliest+i*step,end:earliest+(i+1)*step,rows:[]};});
  for(const r of rows){const d=validDate(r.timestamp);if(!d)continue;const day=ordinal(keyDate(d)),i=Math.floor((day-earliest)/step);if(arr[i])arr[i].rows.push(r);}return arr;
}
function svgLines(node,series,empty,format){
  if(!series.length||!series.some(s=>s.values.some(v=>v!==null))){node.innerHTML=`<div class="empty">${esc(empty)}</div>`;return;}
  const n=Math.max(...series.map(s=>s.values.length)),all=series.flatMap(s=>s.values).filter(v=>v!==null);let min=Math.min(...all),max=Math.max(...all);if(min===max){min=Math.max(0,min-1);max+=1;}
  const w=680,h=180,l=52,r=10,t=14,b=30,x=i=>l+i*(w-l-r)/Math.max(1,n-1),y=v=>t+(max-v)*(h-t-b)/(max-min);
  let grid="";for(let i=0;i<4;i++){const v=max-i*(max-min)/3,yy=t+i*(h-t-b)/3;grid+=`<line class="gridline" x1="${l}" x2="${w-r}" y1="${yy}" y2="${yy}"/><text class="chart-label" x="0" y="${yy+3}">${esc(format(v))}</text>`;}
  let paths="";for(const s of series){let coords=[],segment=[];s.values.forEach((v,i)=>{if(v===null){if(segment.length)coords.push(segment.join(" "));segment=[];}else segment.push(`${x(i)},${y(v)}`);});if(segment.length)coords.push(segment.join(" "));paths+=coords.map(c=>`<polyline points="${c}" fill="none" stroke="${s.color}" stroke-width="2"/>`).join("");paths+=s.values.map((v,i)=>v===null?"":`<circle cx="${x(i)}" cy="${y(v)}" r="2.5" fill="${s.color}"><title>${esc(s.labels[i])} · ${esc(format(v))}</title></circle>`).join("");}
  const labelsX=n<=8?series[0].labels.map((lab,i)=>`<text class="chart-label" x="${x(i)}" y="${h-5}" text-anchor="middle">${esc(lab)}</text>`).join(""):[0,Math.floor((n-1)/2),n-1].map(i=>`<text class="chart-label" x="${x(i)}" y="${h-5}" text-anchor="middle">${esc(series[0].labels[i])}</text>`).join("");
  node.innerHTML=`<svg viewBox="0 0 ${w} ${h}" role="img">${grid}${paths}${labelsX}</svg>`;
}
function renderCharts(){
  const period=$("chart-period").value,rows=selectedRows(),buckets=groupByDate(rows,period),note=period==="1"?"24 heures":period==="all"?"Historique complet disponible":`${period} jours`;
  for(const id of ["period-label-price","period-label-activity","period-label-available","period-label-success","period-label-status"])$(id).textContent=note;
  if(!rows.length){for(const id of ["price-chart","activity-chart","available-chart","success-chart","status-chart"])$(id).innerHTML='<div class="empty">Aucune donnée archivée dans cette période.</div>';$("period-comparison").textContent="Aucune vérification archivée dans la période sélectionnée.";return;}
  const prices=rows.filter(r=>r.status==="available"&&Number.isFinite(Number(r.price))).slice(-80).map(r=>({value:Number(r.price),label:shortFmt.format(new Date(r.timestamp))}));
  svgLines($("price-chart"),[{values:prices.map(p=>p.value),labels:prices.map(p=>p.label),color:"#aaa0ff"}],"Aucune disponibilité confirmée avec prix dans cette période.",v=>`${Math.round(v)} €`);
  svgLines($("activity-chart"),[{values:buckets.map(b=>b.rows.length),labels:buckets.map(b=>b.label),color:"#6ec9ff"}],"Aucun contrôle archivé dans cette période.",v=>`${Math.round(v)}`);
  svgLines($("available-chart"),[{values:buckets.map(b=>b.rows.filter(r=>r.status==="available").length),labels:buckets.map(b=>b.label),color:"#79e2b0"}],"Aucune disponibilité détectée dans cette période.",v=>`${Math.round(v)}`);
  const rates=buckets.map(b=>{const valid=b.rows.filter(r=>r.status!=="error");return valid.length?valid.length/b.rows.length*100:null;});
  svgLines($("success-chart"),[{values:rates,labels:buckets.map(b=>b.label),color:"#79e2b0"},{values:buckets.map(b=>b.rows.length?b.rows.filter(r=>r.status==="error").length/b.rows.length*100:null),labels:buckets.map(b=>b.label),color:"#ff8190"}],"Aucun contrôle archivé dans cette période.",v=>`${Math.round(v)} %`);
  const pal={available:"#79e2b0",unavailable:"#8390a0",uncertain:"#efc274",error:"#ff8190"};
  const series=Object.keys(pal).map(status=>({values:buckets.map(b=>b.rows.filter(r=>r.status===status).length),labels:buckets.map(b=>b.label),color:pal[status]}));
  svgLines($("status-chart"),series,"Aucun statut archivé dans cette période.",v=>`${Math.round(v)}`);
  const previousStart=period==="all"?null:periodStart(period)-(period==="1"?86400000:Number(period)*86400000),cur=rows.length,prev=previousStart===null?null:dataset.checks.filter(r=>timestamp(r)>=previousStart&&timestamp(r)<periodStart(period)).length;
  $("period-comparison").textContent=prev===null?`Toute la période disponible : ${rows.length.toLocaleString("fr-FR")} contrôle(s).`:`Comparaison des vérifications : ${cur.toLocaleString("fr-FR")} sur la période affichée contre ${prev.toLocaleString("fr-FR")} sur la période précédente.`;
}

function currentFilters(){
  const q=$("search").value.trim().toLocaleLowerCase("fr"),st=$("status-filter").value,days=$("period-filter").value,cut=days==="all"?0:Date.now()-(days==="1"?86400000:Number(days)*86400000),from=$("date-from").value,to=$("date-to").value,errorType=$("error-filter").value;
  return [...dataset.checks].sort((a,b)=>timestamp(b)-timestamp(a)).filter(r=>{const date=validDate(r.timestamp),key=date?new Intl.DateTimeFormat("sv-SE",{timeZone:"Europe/Paris",year:"numeric",month:"2-digit",day:"2-digit"}).format(date):"";return (st==="all"||r.status===st)&&(!cut||timestamp(r)>=cut)&&(!from||key>=from)&&(!to||key<=to)&&(errorType==="all"||r.status!=="error"||r.source===errorType)&&(!q||JSON.stringify(r).toLocaleLowerCase("fr").includes(q));});
}
function renderHistory(){
  rowsForTable=currentFilters();$("shown-count").textContent=`${rowsForTable.length} contrôle${rowsForTable.length===1?"":"s"}`;$("empty-state").hidden=rowsForTable.length>0;
  const types=[...new Set(dataset.checks.filter(r=>r.status==="error").map(r=>r.source).filter(Boolean))].sort(),select=$("error-filter"),selected=select.value;
  select.innerHTML='<option value="all">Tous les types d’erreur</option>'+types.map(t=>`<option value="${esc(t)}">${esc(t)}</option>`).join("");select.value=types.includes(selected)?selected:"all";
  $("history-body").innerHTML=rowsForTable.slice(0,pageSize).map(renderHistoryRow).join("");
  document.querySelectorAll("#history-body tr").forEach((tr,i)=>tr.addEventListener("click",e=>{if(e.target.closest("a"))return;showDetail(rowsForTable[i]);}));$("load-more").hidden=rowsForTable.length<=pageSize;
}
function renderHistoryRow(r){
  const duration=r.duration_ms!==null&&r.duration_ms!==undefined&&Number.isFinite(Number(r.duration_ms))?`${Math.round(r.duration_ms)} ms`:"—";
  const evidence=r.evidence_image?`<a class="link evidence-link" href="${esc(r.evidence_image)}" target="_blank" rel="noreferrer">Capture ↗</a>`:`<span class="subtle">Capture indisponible</span>`;
  const run=r.run_url?`<a class="link" href="${esc(r.run_url)}" target="_blank" rel="noreferrer" aria-label="Ouvrir l’exécution GitHub Actions">↗</a>`:"";
  return `<tr data-id="${esc(r.run_id||r.attempt)}"><td class="mono">#${String(r.attempt).padStart(4,"0")}</td><td>${esc(fmtDate(r.timestamp))}</td><td><span class="badge ${esc(r.status)}">${esc(statusText(r))}</span></td><td>${esc(price(r.price))}</td><td>${esc(r.confidence||"—")}</td><td class="mono">${esc(duration)}</td><td>${evidence}</td><td>${run}</td></tr>`;
}
function renderNotifications(events){const filter=$("notification-filter").value,filtered=filter==="all"?events:filter==="telegram"?events.filter(e=>e.type.startsWith("telegram-")):events.filter(e=>e.type===filter);$("notification-count").textContent=`${filtered.length} événement${filtered.length===1?"":"s"}`;$("notifications-empty").hidden=filtered.length>0;$("notification-list").innerHTML=filtered.slice(0,100).map(e=>`<li class="notification-item ${esc(e.type)}"><span class="notification-dot"></span><div><strong>${esc(e.title)}</strong><p>${esc(e.detail||"")}</p><time>${esc(fmtDate(e.timestamp))}</time></div></li>`).join("");}
async function showDetail(r){
  let evidence=null;if(r.evidence_json){try{const res=await fetch(r.evidence_json,{cache:"no-store"});if(res.ok)evidence=await res.json();}catch{}}
  const sig=r.signals||{},jsonld=sig.jsonld||{};
  $("detail-content").innerHTML=`<p class="eyebrow">TENTATIVE #${String(r.attempt).padStart(4,"0")}</p><h2 class="detail-title">${esc(statusText(r))}</h2><p class="subtle">${esc(fmtDate(r.timestamp))} · source : ${esc(r.source||"inconnue")}</p><div class="detail-grid"><div class="detail-cell"><span>PRIX</span><strong>${esc(price(r.price))}</strong></div><div class="detail-cell"><span>CONFIANCE</span><strong>${esc(r.confidence||"—")}</strong></div><div class="detail-cell"><span>DURÉE</span><strong>${Number.isFinite(Number(r.duration_ms))?`${Math.round(r.duration_ms)} ms`:"Non mesurée"}</strong></div><div class="detail-cell"><span>DÉCISION EXACTE</span><strong>${esc(r.status_text||r.error||"—")}</strong></div><div class="detail-cell"><span>SIGNAUX DOM</span><strong>${esc(JSON.stringify({finalPriceText:sig.finalPriceText,unavailableFlipKey:sig.unavailableFlipKey,hasBuyButton:sig.hasBuyButton,ctaAmbiguous:sig.ctaAmbiguous,finalPriceAmbiguous:sig.finalPriceAmbiguous}))}</strong></div><div class="detail-cell"><span>JSON-LD</span><strong>${esc(JSON.stringify(jsonld))}</strong></div><div class="detail-cell"><span>ERREUR / CONTRADICTION</span><strong>${esc(r.error||((r.source||"").includes("conflict")?r.status_text:"Aucune erreur enregistrée"))}</strong></div></div><h3>Signaux bruts enregistrés</h3><pre class="signals">${esc(JSON.stringify(sig,null,2))}</pre>${evidence?`<h3>Capture associée à cette exécution</h3><img class="evidence-img" src="${esc(evidence.image)}" alt="Capture de la fiche PlayStation"><p class="evidence-meta">Capture du ${esc(fmtDate(evidence.captured_at))}, ${esc(evidence.seconds_after_check)} s après le contrôle. Elle est complémentaire et ne change pas le résultat. <a class="link" href="${esc(evidence.source_url)}" target="_blank" rel="noreferrer">Source PlayStation ↗</a></p>`:`<p class="subtle">Capture indisponible pour cette tentative.</p>`}${r.run_url?`<p><a class="product-link" href="${esc(r.run_url)}" target="_blank" rel="noreferrer">Ouvrir l’exécution GitHub Actions ↗</a></p>`:""}`;
  $("detail-dialog").showModal();
}
function download(name,type,content){const blob=new Blob([content],{type}),url=URL.createObjectURL(blob),a=document.createElement("a");a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
function exportCSV(){const rows=currentFilters(),fields=["attempt","timestamp","status","price","confidence","source","status_text","error","duration_ms","run_url"];const csv=[fields.join(";"),...rows.map(r=>fields.map(k=>`"${String(k==="duration_ms"?r.duration_ms??"":r[k]??"").replaceAll('"','""')}"`).join(";"))].join("\r\n");download("ps5stockwatcher-historique.csv","text/csv;charset=utf-8",`\ufeff${csv}`);}
function exportJSON(){download("ps5stockwatcher-historique.json","application/json;charset=utf-8",JSON.stringify({generated_at:new Date().toISOString(),checks:currentFilters(),notifications:dataset.notifications||[]},null,2));}
function paint(){
  const rows=[...dataset.checks].sort((a,b)=>timestamp(b)-timestamp(a)),stats=checkStats(rows),latest=stats.latest;
  $("total-count").textContent=rows.length.toLocaleString("fr-FR");$("available-count").textContent=rows.filter(r=>r.status==="available").length.toLocaleString("fr-FR");$("error-count").textContent=stats.errors.length.toLocaleString("fr-FR");$("telegram-count").textContent=(dataset.notifications||[]).filter(n=>n.type==="notification_sent").length.toLocaleString("fr-FR");
  $("current-status").textContent=latest?statusText(latest):"Aucun contrôle";$("latest-price").textContent=latest?price(latest.price):"—";$("latest-time").textContent=latest?fmtDate(latest.timestamp):"—";$("status-description").textContent=latest?(latest.error?`Échec de contrôle : ${latest.error}`:latest.status_text||"Résultat du dernier contrôle") : "Aucune vérification disponible.";
  $("status-dot").style.background=latest?.status==="available"?"var(--green)":latest?.status==="error"?"var(--red)":latest?.status==="uncertain"?"var(--amber)":"#8390a0";
  $("history-note").textContent=dataset.history_limit===null?`${rows.length.toLocaleString("fr-FR")} contrôles archivés depuis ${dataset.archived_since?fmtDate(dataset.archived_since):"le premier enregistrement"}. Avant l’activation de l’archive, seules les données source encore présentes ont pu être reprises.`:`${rows.length.toLocaleString("fr-FR")} contrôles actuellement archivés.`;
  const nowText=lastFetchAt?`Flux actualisé ${fmtDate(lastFetchAt)}`:"—";$("updated-at").textContent=nowText;$("updated-at-footer").textContent=nowText;renderCharts();renderHistory();renderNotifications(stats.notificationEvents);
}
async function refresh(manual=false){const button=$("refresh-button");if(button.disabled)return;button.disabled=true;button.textContent="↻ Mise à jour…";$("feed-status").textContent="Actualisation du flux…";try{const response=await fetch(`./dashboard.json?ts=${Date.now()}`,{cache:"no-store"});if(!response.ok)throw new Error(`HTTP ${response.status}`);const incoming=await response.json();if(!Array.isArray(incoming.checks))throw new Error("flux invalide");dataset=incoming;lastFetchAt=new Date().toISOString();$("feed-status").textContent="Données à jour";paint();}catch(e){$("feed-status").textContent="Flux indisponible · dernière copie mémoire conservée";if(!dataset.checks.length)$("current-status").textContent="Données non publiées";}finally{button.disabled=false;button.textContent="↻ Actualiser";if(manual)$("feed-status").setAttribute("aria-live","polite");}}

for(const id of ["search","status-filter","error-filter","period-filter","date-from","date-to"])$(id).addEventListener(id==="search"?"input":"change",()=>{pageSize=100;renderHistory();});
$("chart-period").addEventListener("change",renderCharts);$("notification-filter").addEventListener("change",()=>renderNotifications(checkStats(dataset.checks).notificationEvents));$("load-more").addEventListener("click",()=>{pageSize+=100;renderHistory();});$("export-csv").addEventListener("click",exportCSV);$("export-json").addEventListener("click",exportJSON);$("refresh-button").addEventListener("click",()=>refresh(true));$("copy-link").addEventListener("click",async()=>{try{await navigator.clipboard.writeText(dashboardURL);$("copy-link").textContent="Lien copié ✓";setTimeout(()=>$("copy-link").textContent="Copier le lien",1800);}catch{$("copy-link").textContent=dashboardURL;}});$("detail-dialog").addEventListener("click",e=>{if(e.target===e.currentTarget)e.currentTarget.close();});document.querySelector(".close").addEventListener("click",()=>$ ("detail-dialog").close());
refresh();setInterval(()=>refresh(false),300000);
if("serviceWorker" in navigator)window.addEventListener("load",()=>navigator.serviceWorker.register("./sw.js").catch(()=>{}));
