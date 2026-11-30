"use strict";

// The feed is public, so the browser validates its shape and renders only escaped values.
const PS5Dashboard = (() => {
  const LABELS = Object.freeze({available:"Disponible",unavailable:"Indisponible",uncertain:"Incertain",error:"Erreur"});
  const DASHBOARD_URL = "https://ilyes-order.github.io/PS5StockWatcher/";
  const dateFormat = new Intl.DateTimeFormat("fr-FR",{dateStyle:"medium",timeStyle:"short",timeZone:"Europe/Paris"});
  const shortFormat = new Intl.DateTimeFormat("fr-FR",{day:"2-digit",month:"2-digit",hour:"2-digit",minute:"2-digit",timeZone:"Europe/Paris"});
  const dayFormat = new Intl.DateTimeFormat("fr-FR",{day:"2-digit",month:"short",timeZone:"Europe/Paris"});
  const hourFormat = new Intl.DateTimeFormat("fr-FR",{hour:"2-digit",timeZone:"Europe/Paris"});
  const $ = id => document.getElementById(id);
  const escapeHTML = value => String(value ?? "").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const validDate = value => {if(value===null||value===undefined||value==="")return null;const date=new Date(value);return Number.isNaN(date.valueOf())?null:date;};
  const timestamp = row => validDate(row?.timestamp)?.valueOf() ?? 0;
  const formatDate = (value,compact=false) => {const date=validDate(value);return date?(compact?shortFormat:dateFormat).format(date):"Date inconnue";};
  const formatPrice = value => value!==null&&value!==undefined&&value!==""&&Number.isFinite(Number(value))?`${Number(value).toFixed(2).replace(".",",")} €`:"—";
  const safeStatus = row => LABELS[row?.status]||"Inconnu";
  const ageMinutes = (value,now=Date.now()) => {const date=validDate(value);return date?Math.max(0,(now-date.valueOf())/60000):null;};
  const parisDayKey = value => {const date=validDate(value);return date?new Intl.DateTimeFormat("sv-SE",{timeZone:"Europe/Paris",year:"numeric",month:"2-digit",day:"2-digit"}).format(date):"";};
  const humanAge = value => value===null?"Âge inconnu":value<1?"moins d’une min":`${Math.floor(value)} min`;

  function monitorHealth(checks,now=Date.now()){
    const ordered=[...(Array.isArray(checks)?checks:[])].filter(row=>row&&typeof row==="object").sort((a,b)=>timestamp(a)-timestamp(b));
    const latest=ordered.at(-1)||null,valid=ordered.filter(row=>row.status!=="error"),errors=ordered.filter(row=>row.status==="error");
    const durations=ordered.map(row=>Number(row.duration_ms)).filter(value=>Number.isFinite(value)&&value>=0);
    let consecutive=0;for(let index=ordered.length-1;index>=0&&ordered[index].status==="error";index--)consecutive++;
    let recovery=null;for(let index=ordered.length-1;index>0;index--)if(ordered[index-1].status==="error"&&ordered[index].status!=="error"){recovery=ordered[index];break;}
    const lastError=errors.at(-1)||null,lastSuccess=valid.at(-1)||null,age=latest?ageMinutes(latest.timestamp,now):null;
    let state="Impossible à déterminer",tone="unknown";
    if(age!==null&&age<=7){state=latest.status==="error"?"Active · dernière tentative en erreur":"Active";tone=latest.status==="error"?"warning":"good";}
    else if(age!==null&&age<=15){state="En retard";tone="warning";}
    else if(age!==null){state="Interrompue";tone="bad";}
    return {ordered,latest,lastSuccess,lastError,recovery,errors,valid,durations,consecutive,age,state,tone,successPercent:ordered.length?valid.length/ordered.length*100:null,errorPercent:ordered.length?errors.length/ordered.length*100:null,averageDuration:durations.length?durations.reduce((sum,value)=>sum+value,0)/durations.length:null};
  }
  function feedFreshness(generatedAt,now=Date.now()){
    const age=ageMinutes(generatedAt,now);
    if(age===null)return {age:null,state:"Horodatage du flux inconnu",tone:"unknown"};
    if(age<=12)return {age,state:"Flux récent",tone:"good"};
    if(age<=20)return {age,state:"Flux en retard",tone:"warning"};
    return {age,state:"Flux ancien",tone:"bad"};
  }
  function groupChecks(checks,period,now=Date.now()){
    const start=period==="all"?0:now-(Number(period)||7)*86400000;
    const selected=checks.filter(row=>timestamp(row)>=start&&timestamp(row)<=now);
    if(period==="1"){
      const hour=Math.floor(now/3600000)*3600000,begin=hour-23*3600000;
      const buckets=Array.from({length:24},(_,index)=>({key:String(begin+index*3600000),label:hourFormat.format(new Date(begin+index*3600000)),rows:[]}));
      for(const row of selected){const index=Math.floor((timestamp(row)-begin)/3600000);if(index>=0&&index<buckets.length)buckets[index].rows.push(row);}
      return {selected,buckets,start,end:now,previousStart:start-86400000};
    }
    const today=parisDayKey(now),todayOrdinal=Date.parse(`${today}T00:00:00Z`)/86400000;
    const first=period==="all"?selected.reduce((earliest,row)=>Math.min(earliest,Date.parse(`${parisDayKey(row.timestamp)}T00:00:00Z`)/86400000),todayOrdinal):todayOrdinal-(Number(period||7)-1);
    const countDays=Math.max(1,todayOrdinal-first+1),step=Math.max(1,Math.ceil(countDays/180)),count=Math.ceil(countDays/step);
    const buckets=Array.from({length:count},(_,index)=>{const ordinal=first+index*step,date=new Date(ordinal*86400000+12*3600000),key=date.toISOString().slice(0,10);return {key,label:dayFormat.format(date),start:ordinal,end:ordinal+step,rows:[]};});
    for(const row of selected){const ordinal=Date.parse(`${parisDayKey(row.timestamp)}T00:00:00Z`)/86400000,index=Math.floor((ordinal-first)/step);if(index>=0&&index<buckets.length)buckets[index].rows.push(row);}
    return {selected,buckets,start,end:now,previousStart:start?start-(Number(period||7)*86400000):null};
  }
  function notificationEvents(checks,notifications=[]){
    const ordered=[...checks].sort((a,b)=>timestamp(a)-timestamp(b)),events=[];let errors=0,wasAvailable=false;
    for(const row of ordered){
      if(row.status==="error"){
        errors++;
        if(errors===3)events.push({type:"repeated-errors",timestamp:row.timestamp,title:"Trois erreurs consécutives",detail:row.error||row.source||"Échec de vérification"});
      }else{
        if(errors>=3)events.push({type:"recovery",timestamp:row.timestamp,title:"Reprise après erreurs",detail:`Le contrôle est redevenu exploitable après ${errors} erreur(s).`});
        errors=0;
        if(row.status==="available"&&!wasAvailable)events.push({type:"availability",timestamp:row.timestamp,title:"Disponibilité détectée",detail:`${formatPrice(row.price)} · confiance ${row.confidence||"inconnue"}`});
      }
      if(row.status==="available"&&Number.isFinite(Number(row.price))&&Number(row.price)>350)events.push({type:"high-price",timestamp:row.timestamp,title:"Prix supérieur à 350 €",detail:`Prix observé : ${formatPrice(row.price)}. Aucun achat automatique.`});
      wasAvailable=row.status==="available";
    }
    for(const event of notifications){
      const attempts=event.attempts?` (tentative ${event.attempts})`:"";
      const telegram={
        notification_prepared:{type:"telegram-prepared",title:"Notification préparée",detail:"Message placé dans l’outbox persistante; aucun envoi n’est encore confirmé."},
        notification_send_attempted:{type:"telegram-attempted",title:"Envoi Telegram tenté",detail:`Appel à l’API Telegram lancé${attempts}; en attente de confirmation.`},
        notification_sent:{type:"telegram-confirmed",title:"Notification Telegram confirmée",detail:"Telegram a confirmé l’acceptation du message."},
        notification_delivery_uncertain:{type:"telegram-uncertain",title:"Envoi Telegram non confirmé",detail:`Résultat ambigu${attempts}; aucun statut d’envoi confirmé.`},
        notification_exhausted:{type:"telegram-uncertain",title:"Tentatives Telegram épuisées",detail:`Aucune confirmation disponible${attempts}.`},
        notification_cancelled:{type:"telegram-cancelled",title:"Notification préparée annulée",detail:"Une rupture confirmée a été observée avant la tentative d’envoi."}
      }[event.type];
      if(telegram)events.push({...telegram,timestamp:event.timestamp});
    }
    return events.filter(event=>timestamp(event)>0).sort((a,b)=>timestamp(b)-timestamp(a));
  }
  function validateFeed(value){
    if(!value||typeof value!=="object"||!Array.isArray(value.checks))throw new TypeError("Flux invalide : la liste checks est absente.");
    return {generated_at:typeof value.generated_at==="string"?value.generated_at:null,product:typeof value.product==="string"?value.product:"",product_url:typeof value.product_url==="string"?value.product_url:"",price_limit:Number.isFinite(Number(value.price_limit))?Number(value.price_limit):350,history_limit:value.history_limit===null?null:Number(value.history_limit)||0,archived_since:typeof value.archived_since==="string"?value.archived_since:null,checks:value.checks.filter(row=>row&&typeof row==="object"&&typeof row.status==="string").map(row=>({...row})),notifications:Array.isArray(value.notifications)?value.notifications.filter(event=>event&&typeof event==="object"):[]};
  }

  if(typeof module!=="undefined"&&module.exports)module.exports={LABELS,escapeHTML,validDate,timestamp,ageMinutes,parisDayKey,formatPrice,monitorHealth,feedFreshness,groupChecks,notificationEvents,validateFeed};
  if(typeof document==="undefined")return {};

  let data={checks:[],notifications:[]},view="overview",pageSize=100,filteredRows=[],lastFetchError=false,toastTimer=null,viewerRows=[],viewerIndex=0,viewerZoom=1,refreshTimer=null;
  function setText(id,text){const node=$(id);if(node)node.textContent=text;}
  function setTone(node,tone){if(!node)return;node.classList.remove("good","warning","bad","unknown");if(tone)node.classList.add(tone);}
  function durationLabel(value){return value===null?"Non mesurée":`${Math.round(value).toLocaleString("fr-FR")} ms`;}
  function feedAgeLabel(age){return age===null?"Âge inconnu":age<1?"moins d’une min":`${Math.floor(age)} min` ;}
  function toast(message){const node=$("toast");node.textContent=message;node.classList.add("is-visible");clearTimeout(toastTimer);toastTimer=setTimeout(()=>node.classList.remove("is-visible"),2100);}

  function setTheme(theme,save=true){const selected=theme==="light"?"light":"dark";document.documentElement.dataset.theme=selected;document.querySelector('meta[name="theme-color"]').content=selected==="dark"?"#101319":"#f2f1ed";$$("[data-theme-choice]").forEach(button=>button.setAttribute("aria-pressed",String(button.dataset.themeChoice===selected)));$("theme-toggle").setAttribute("aria-label",selected==="dark"?"Passer au thème clair":"Passer au thème sombre");$("theme-toggle").textContent=selected==="dark"?"☼":"☾";if(save)try{localStorage.setItem("ps5sw-theme",selected);}catch{} }
  function $$(selector){return [...document.querySelectorAll(selector)];}
  function showView(next,updateHash=true,focusHeading=true){
    const valid=["overview","monitor","history","analytics","evidence","events","diagnostics","settings"].includes(next)?next:"overview";view=valid;
    const moreMenu=$("mobile-more-menu"),moreToggle=$("mobile-more-toggle");if(moreMenu&&!moreMenu.hidden){moreMenu.hidden=true;moreToggle?.setAttribute("aria-expanded","false");}
    $$(".view").forEach(section=>{const active=section.dataset.page===valid;section.hidden=!active;section.classList.toggle("is-visible",active);});
    $$("[data-view]").forEach(button=>{const active=button.dataset.view===valid;button.classList.toggle("is-active",active);button.setAttribute("aria-current",active?"page":"false");});
    if(moreToggle){const inMore=["monitor","evidence","diagnostics","settings"].includes(valid);moreToggle.classList.toggle("is-active",inMore);moreToggle.setAttribute("aria-current",inMore?"page":"false");}
    const names={overview:"Vue générale",monitor:"Surveillance",history:"Historique",analytics:"Analyses",evidence:"Captures & preuves",events:"Centre d’événements",diagnostics:"Diagnostic",settings:"Paramètres"};setText("page-title",names[valid]);
    if(updateHash&&location.hash!==`#${valid}`)history.replaceState(null,"",`#${valid}`);
    if(valid==="analytics")renderCharts();
    if(valid==="evidence")renderEvidence();
    const heading=document.querySelector(`[data-page="${valid}"] h1`);if(focusHeading&&heading){heading.tabIndex=-1;heading.focus({preventScroll:true});}
  }

  function setHealthUI(stats){
    const state=stats.state,age=stats.age,tone=stats.tone;
    for(const id of ["monitor-state","diag-monitor-state"])setText(id,state);
    for(const id of ["check-age","diag-check-age","diag-check-age-2"])setText(id,age===null?"Indisponible":humanAge(age));
    for(const id of ["check-delay","diag-check-delay"])setText(id,age===null?"Indisponible":`${Math.max(0,Math.floor(age-5))} min`);
    for(const id of ["consecutive-errors","diag-consecutive-errors"])setText(id,String(stats.consecutive));
    const success=stats.successPercent===null?"Indisponible":`${stats.successPercent.toFixed(1).replace(".",",")} % (${stats.valid.length}/${stats.ordered.length})`;
    const error=stats.errorPercent===null?"Indisponible":`${stats.errorPercent.toFixed(1).replace(".",",")} % (${stats.errors.length}/${stats.ordered.length})`;
    setText("diag-success-rate",success);setText("diag-error-rate",error);
    setText("success-rate-short",stats.successPercent===null?"—":`${Math.round(stats.successPercent)}%`);
    setTone($("health-gauge"),tone);
    setText("diag-average-duration",stats.averageDuration===null?"Indisponible":`${durationLabel(stats.averageDuration)} · ${stats.durations.length} mesures`);
    setText("diag-last-error",stats.lastError?formatDate(stats.lastError.timestamp,true):"Aucune erreur archivée");
    setText("diag-last-recovery",stats.recovery?formatDate(stats.recovery.timestamp,true):"Aucune reprise identifiable");
    setText("last-success",stats.lastSuccess?formatDate(stats.lastSuccess.timestamp,true):"Aucun contrôle exploitable");
    setText("health-state",tone==="good"?"Récente":tone==="warning"?"À surveiller":tone==="bad"?"Ancienne":"Inconnue");setTone($("health-state"),tone);
    setText("sidebar-monitor",state);setText("sidebar-age",age===null?"Contrôle indisponible":`Dernier contrôle · ${humanAge(age)}`);setTone($("sidebar-dot"),tone);
    setText("health-foot",stats.ordered.length?`Actif ≤ 7 min · en retard ≤ 15 min · interrompu au-delà. Durée mesurée sur ${stats.durations.length} contrôle(s); aucun temps réseau séparé n’est disponible.`:"Aucune donnée archivée pour calculer la santé.");
  }
  function setFeedUI(){
    const freshness=feedFreshness(data.generated_at),age=freshness.age,label=lastFetchError?"Dernière copie mémoire · réseau indisponible":freshness.state;
    setText("feed-status",label);setTone($("feed-indicator"),lastFetchError?"bad":freshness.tone);
    const pill=$("freshness-pill");pill.querySelector("span").textContent=label;setTone(pill,lastFetchError?"bad":freshness.tone);
    const diagnostic=$("diagnostic-freshness");diagnostic.querySelector("span").textContent=label;setTone(diagnostic,lastFetchError?"bad":freshness.tone);
    setText("updated-at",data.generated_at?`Généré ${formatDate(data.generated_at)}`:"Horodatage du flux indisponible");
    setText("updated-at-footer",data.generated_at?formatDate(data.generated_at):"inconnu");
    setText("diag-feed-time",data.generated_at?formatDate(data.generated_at):"Horodatage manquant");
    setText("diag-feed-age",feedAgeLabel(age));
  }
  function renderOverview(stats){
    const rows=stats.ordered,latest=stats.latest;
    setText("total-count",rows.length.toLocaleString("fr-FR"));setText("available-count",rows.filter(row=>row.status==="available").length.toLocaleString("fr-FR"));setText("error-count",stats.errors.length.toLocaleString("fr-FR"));setText("telegram-count",data.notifications.filter(event=>event.type==="notification_sent").length.toLocaleString("fr-FR"));
    setText("current-status",latest?safeStatus(latest):"Aucun contrôle");setText("latest-price",latest?formatPrice(latest.price):"—");setText("latest-time",latest?formatDate(latest.timestamp):"—");
    setText("status-description",latest?(latest.error?`Échec de contrôle consigné : ${latest.error}`:latest.status_text||"Résultat du dernier contrôle archivé."):"Aucune vérification n’est disponible.");
    setText("monitor-product-status",latest?safeStatus(latest):"Aucun contrôle");setText("monitor-product-copy",latest?(latest.error?`Erreur de contrôle : ${latest.error}`:latest.status_text||"Résultat du dernier contrôle archivé."):"Aucune vérification n’est disponible.");
    setText("monitor-latest-time",latest?formatDate(latest.timestamp):"—");setText("monitor-last-good",stats.lastSuccess?formatDate(stats.lastSuccess.timestamp):"Aucun contrôle exploitable");
    const indicator=$("status-indicator");indicator.className=`status-indicator ${latest?.status||"unknown"}`;$("status-dot").className=latest?.status||"unknown";
    setText("history-note",data.history_limit===null?`${rows.length.toLocaleString("fr-FR")} contrôles archivés depuis ${data.archived_since?formatDate(data.archived_since):"le premier enregistrement"}. Les anciennes données absentes de la source ne peuvent pas être reconstituées.`:`${rows.length.toLocaleString("fr-FR")} contrôles disponibles dans la fenêtre source.`);
    setText("event-nav-count",String(notificationEvents(rows,data.notifications).length));
    const recent=rows.slice(-5).reverse();$("recent-list").innerHTML=recent.length?recent.map(row=>`<div class="recent-row" tabindex="0" data-check="${escapeHTML(row.run_id||row.attempt)}"><span class="recent-number">#${String(row.attempt||"—").padStart(4,"0")}</span><i class="recent-marker ${escapeHTML(row.status)}"></i><span class="recent-info"><strong>${escapeHTML(safeStatus(row))}${row.status==="available"?` · ${escapeHTML(formatPrice(row.price))}`:""}</strong><small>${escapeHTML(row.error||row.status_text||row.source||"Résultat archivé")}</small></span><time class="recent-time">${escapeHTML(formatDate(row.timestamp,true))}</time></div>`).join(""):`<p class="empty-state">Aucune activité n’est encore archivée.</p>`;
    $$(".recent-row").forEach((row,index)=>{row.addEventListener("click",()=>showDetail(recent[index]));row.addEventListener("keydown",event=>{if(event.key==="Enter"||event.key===" "){event.preventDefault();showDetail(recent[index]);}});});
    setHealthUI(stats);renderMonitor(stats);renderDiagnostics(stats);renderHistory();renderNotifications(notificationEvents(rows,data.notifications));setFeedUI();
  }
  function renderMonitor(stats){setText("diag-success-rate",stats.successPercent===null?"Indisponible":`${stats.successPercent.toFixed(1).replace(".",",")} % (${stats.valid.length}/${stats.ordered.length})`);setText("diag-error-rate",stats.errorPercent===null?"Indisponible":`${stats.errorPercent.toFixed(1).replace(".",",")} % (${stats.errors.length}/${stats.ordered.length})`);}
  function renderDiagnostics(stats){
    const measured=stats.durations.length,sources=[...new Set(stats.errors.map(row=>row.source).filter(Boolean))],captures=stats.ordered.filter(row=>row.evidence_image&&row.evidence_json).length;
    setText("diag-duration-coverage",`${measured} / ${stats.ordered.length} contrôles`);setText("diag-error-sources",sources.length?sources.join(", "):"Aucune erreur archivée");setText("diag-evidence-count",`${captures} preuve(s) liée(s)`);setText("diag-check-age-2",stats.age===null?"Indisponible":humanAge(stats.age));
  }
  function chartBuckets(){return groupChecks(data.checks,$("chart-period").value);}
  function drawChart(node,series,emptyText,formatter=value=>String(Math.round(value))){
    if(!series.length||!series.some(item=>item.values.some(value=>value!==null&&Number.isFinite(value)))){node.innerHTML=`<div class="chart-empty">${escapeHTML(emptyText)}</div>`;return;}
    const width=720,height=190,left=37,right=8,top=8,bottom=27,plotW=width-left-right,plotH=height-top-bottom,n=series[0].values.length,max=Math.max(1,...series.flatMap(item=>item.values.filter(Number.isFinite))),min=0;
    const x=index=>left+(n<=1?plotW/2:index/(n-1)*plotW),y=value=>top+(max-value)/(max-min||1)*plotH;
    const grid=[0,.5,1].map(ratio=>{const yy=top+plotH*ratio;return `<line class="chart-gridline" x1="${left}" x2="${width-right}" y1="${yy}" y2="${yy}"/><text class="chart-axis-label" x="${left-7}" y="${yy+3}" text-anchor="end">${escapeHTML(formatter(max*(1-ratio)))}</text>`;}).join("");
    const labels=[0,Math.floor((n-1)/2),n-1].filter((value,index,array)=>array.indexOf(value)===index).map(index=>`<text class="chart-axis-label" x="${x(index)}" y="${height-5}" text-anchor="${index===0?"start":index===n-1?"end":"middle"}">${escapeHTML(series[0].labels[index]||"")}</text>`).join("");
    const lines=series.map(item=>{let path="",drawing=false;item.values.forEach((value,index)=>{if(value===null||!Number.isFinite(value)){drawing=false;return;}path+=`${drawing?"L":"M"}${x(index).toFixed(1)},${y(value).toFixed(1)} `;drawing=true;});const dots=item.values.map((value,index)=>value===null||!Number.isFinite(value)?"":`<circle cx="${x(index).toFixed(1)}" cy="${y(value).toFixed(1)}" r="2.5"><title>${escapeHTML(item.labels[index])}: ${escapeHTML(formatter(value))}</title></circle>`).join("");return `<g style="--chart-color:${escapeHTML(item.color)}"><path class="chart-line" d="${path.trim()}"/>${dots}</g>`;}).join("");
    node.innerHTML=`<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${escapeHTML(node.getAttribute("aria-label")||"Série temporelle")}" preserveAspectRatio="none">${grid}${labels}${lines}</svg>`;
  }
  function renderCharts(){
    const {selected,buckets,start}=chartBuckets(),period=$("chart-period").value;for(const id of ["period-label-price","period-label-activity","period-label-available","period-label-success","period-label-status"])setText(id,`${selected.length.toLocaleString("fr-FR")} contrôle(s)`);
    const prices=buckets.map(bucket=>{const rows=bucket.rows.filter(row=>row.status==="available"&&Number.isFinite(Number(row.price)));return rows.length?rows.reduce((sum,row)=>sum+Number(row.price),0)/rows.length:null;});
    drawChart($("price-chart"),[{values:prices,labels:buckets.map(bucket=>bucket.label),color:"#c7ef72"}],"Aucune disponibilité avec prix dans cette période.",value=>`${Math.round(value)} €`);
    drawChart($("activity-chart"),[{values:buckets.map(bucket=>bucket.rows.length),labels:buckets.map(bucket=>bucket.label),color:"#91c7e5"}],"Aucun contrôle archivé dans cette période.");
    drawChart($("available-chart"),[{values:buckets.map(bucket=>bucket.rows.filter(row=>row.status==="available").length),labels:buckets.map(bucket=>bucket.label),color:"#9ed89e"}],"Aucune disponibilité confirmée dans cette période.");
    drawChart($("success-chart"),[{values:buckets.map(bucket=>bucket.rows.length?bucket.rows.filter(row=>row.status!=="error").length/bucket.rows.length*100:null),labels:buckets.map(bucket=>bucket.label),color:"#9ed89e"},{values:buckets.map(bucket=>bucket.rows.length?bucket.rows.filter(row=>row.status==="error").length/bucket.rows.length*100:null),labels:buckets.map(bucket=>bucket.label),color:"#ef8985"}],"Aucun contrôle archivé dans cette période.",value=>`${Math.round(value)} %`);
    drawChart($("status-chart"),[...["available","unavailable","uncertain","error"].map((status,index)=>({values:buckets.map(bucket=>bucket.rows.filter(row=>row.status===status).length),labels:buckets.map(bucket=>bucket.label),color:["#9ed89e","#747a85","#eac178","#ef8985"][index]}))],"Aucun résultat archivé dans cette période.");
    const prevStart=period==="all"?null:start-(Number(period)||0)*86400000,previous=prevStart===null?null:data.checks.filter(row=>timestamp(row)>=prevStart&&timestamp(row)<start).length;
    setText("period-comparison",previous===null?`Historique disponible : ${selected.length.toLocaleString("fr-FR")} vérification(s).`: `Période affichée : ${selected.length.toLocaleString("fr-FR")} contrôles · période précédente : ${previous.toLocaleString("fr-FR")} contrôles.`);
  }
  function currentFilters(){
    const query=$("search").value.trim().toLocaleLowerCase("fr"),status=$("status-filter").value,days=$("period-filter").value,cut=days==="all"?0:Date.now()-Number(days)*86400000,from=$("date-from").value,to=$("date-to").value,errorType=$("error-filter").value;
    return [...data.checks].sort((a,b)=>timestamp(b)-timestamp(a)).filter(row=>{const dateKey=parisDayKey(row.timestamp);return(status==="all"||row.status===status)&&(!cut||timestamp(row)>=cut)&&(!from||dateKey>=from)&&(!to||dateKey<=to)&&(errorType==="all"||(row.status==="error"&&row.source===errorType))&&(!query||JSON.stringify(row).toLocaleLowerCase("fr").includes(query));});
  }
  function renderHistory(){
    if(!$("history-body"))return;filteredRows=currentFilters();setText("shown-count",`${filteredRows.length.toLocaleString("fr-FR")} contrôle${filteredRows.length===1?"":"s"}`);setText("table-summary",`${Math.min(pageSize,filteredRows.length).toLocaleString("fr-FR")} affichés sur ${filteredRows.length.toLocaleString("fr-FR")}`);$("empty-state").hidden=filteredRows.length>0;
    const select=$("error-filter"),selected=select.value,types=[...new Set(data.checks.filter(row=>row.status==="error").map(row=>row.source).filter(Boolean))].sort();select.innerHTML='<option value="all">Tous les types d’erreur</option>'+types.map(type=>`<option value="${escapeHTML(type)}">${escapeHTML(type)}</option>`).join("");select.value=types.includes(selected)?selected:"all";
    $("history-body").innerHTML=filteredRows.slice(0,pageSize).map(row=>`<tr tabindex="0" aria-label="Détail du contrôle ${escapeHTML(row.attempt)}"><td class="mono">#${String(row.attempt??"—").padStart(4,"0")}</td><td>${escapeHTML(formatDate(row.timestamp))}</td><td><span class="badge ${escapeHTML(row.status)}">${escapeHTML(safeStatus(row))}</span></td><td>${escapeHTML(formatPrice(row.price))}</td><td>${escapeHTML(row.confidence||"—")}</td><td class="mono">${escapeHTML(row.duration_ms===null||row.duration_ms===undefined?"—":`${Math.round(Number(row.duration_ms))} ms`)}</td><td>${row.evidence_image?`<button class="table-link" type="button" data-evidence="${escapeHTML(row.run_id||"")}">Capture ↗</button>`:'<span class="muted-cell">Indisponible</span>'}</td><td>${row.run_url?`<a class="table-link" href="${escapeHTML(row.run_url)}" target="_blank" rel="noreferrer" aria-label="Ouvrir l’exécution GitHub Actions">↗</a>`:"—"}</td></tr>`).join("");
    $$("#history-body tr").forEach((tr,index)=>{tr.addEventListener("click",event=>{if(event.target.closest("a,button"))return;showDetail(filteredRows[index]);});tr.addEventListener("keydown",event=>{if(event.key==="Enter"||event.key===" "){event.preventDefault();showDetail(filteredRows[index]);}});});
    $$("[data-evidence]").forEach(button=>button.addEventListener("click",()=>openViewerById(button.dataset.evidence)));
    $("load-more").hidden=filteredRows.length<=pageSize;
  }
  function renderNotifications(events){
    const filter=$("notification-filter").value,filtered=filter==="all"?events:filter==="telegram"?events.filter(event=>event.type.startsWith("telegram-")):events.filter(event=>event.type===filter);
    setText("notification-count",`${filtered.length.toLocaleString("fr-FR")} événement${filtered.length===1?"":"s"}`);$("notifications-empty").hidden=filtered.length>0;
    $("notification-list").innerHTML=filtered.slice(0,250).map(event=>`<li class="event-item ${escapeHTML(event.type)}"><i class="event-marker"></i><div class="event-body"><strong>${escapeHTML(event.title)}</strong><p>${escapeHTML(event.detail||"")}</p><small>${event.type.startsWith("telegram-")?"JOURNAL TELEGRAM":"ÉVÉNEMENT DE SURVEILLANCE"}</small></div><time class="event-time">${escapeHTML(formatDate(event.timestamp))}</time></li>`).join("");
  }
  function renderEvidence(){
    const rows=data.checks.filter(row=>row.evidence_image&&row.evidence_json).sort((a,b)=>timestamp(b)-timestamp(a)).slice(0,100);setText("evidence-count",`${rows.length} capture${rows.length===1?"":"s"}`);$("evidence-empty").hidden=rows.length>0;
    $("evidence-grid").innerHTML=rows.map((row,index)=>`<article class="evidence-card"><img class="evidence-thumb" loading="lazy" src="${escapeHTML(row.evidence_image)}" alt="Capture associée au contrôle ${escapeHTML(row.attempt)}" data-viewer-index="${index}"><div class="evidence-card-body"><div class="evidence-card-head"><strong>#${String(row.attempt||"—").padStart(4,"0")} · ${escapeHTML(safeStatus(row))}</strong><span class="badge ${escapeHTML(row.status)}"></span></div><small>${escapeHTML(formatDate(row.timestamp))}${row.price!==null&&row.price!==undefined?` · ${escapeHTML(formatPrice(row.price))}`:""}</small><div class="evidence-card-links"><button class="text-link" type="button" data-viewer-index="${index}">Agrandir <span>↗</span></button>${row.run_url?`<a class="text-link" href="${escapeHTML(row.run_url)}" target="_blank" rel="noreferrer">Actions <span>↗</span></a>`:""}</div></div></article>`).join("");
    $$("[data-viewer-index]").forEach(element=>element.addEventListener("click",()=>openViewer(Number(element.dataset.viewerIndex))));
  }
  async function showDetail(row){
    let evidence=null;if(row.evidence_json){try{const response=await fetch(row.evidence_json,{cache:"no-store"});if(response.ok)evidence=await response.json();}catch{}}
    const signals=row.signals&&typeof row.signals==="object"?row.signals:{},jsonld=signals.jsonld||{},duration=row.duration_ms===null||row.duration_ms===undefined?"Non mesurée":`${Math.round(Number(row.duration_ms))} ms`;
    const cells=[["PRIX OBSERVÉ",formatPrice(row.price)],["CONFIANCE",row.confidence||"Non renseignée"],["DURÉE MESURÉE",duration],["SOURCE",row.source||"Non renseignée"],["DÉCISION ARCHIVÉE",row.status_text||row.error||"Aucun motif détaillé"],["ERREUR",row.error||"Aucune erreur consignée"],["SIGNAUX DOM",JSON.stringify({finalPriceText:signals.finalPriceText,unavailableFlipKey:signals.unavailableFlipKey,hasBuyButton:signals.hasBuyButton,ctaAmbiguous:signals.ctaAmbiguous,finalPriceAmbiguous:signals.finalPriceAmbiguous})],["JSON-LD",JSON.stringify(jsonld)]];
    $("detail-content").innerHTML=`<p class="eyebrow">DOSSIER DE PREUVE · TENTATIVE #${String(row.attempt||"—").padStart(4,"0")}</p><h2 class="detail-title">${escapeHTML(safeStatus(row))}</h2><p class="lede">${escapeHTML(formatDate(row.timestamp))} · statut du produit distinct de la santé du watcher.</p><div class="detail-grid">${cells.map(([label,value])=>`<div class="detail-cell"><span>${escapeHTML(label)}</span><strong>${escapeHTML(value)}</strong></div>`).join("")}</div><h3>Signaux bruts archivés</h3><pre class="signals">${escapeHTML(JSON.stringify(signals,null,2))}</pre>${evidence?`<h3>Capture liée à cette exécution</h3><img class="evidence-img" src="${escapeHTML(evidence.image)}" alt="Capture PlayStation correspondant à l’exécution ${escapeHTML(row.run_id)}"><p class="evidence-meta">Capture du ${escapeHTML(formatDate(evidence.captured_at))}, ${escapeHTML(evidence.seconds_after_check)} s après le contrôle. Capture complémentaire; elle ne modifie pas la détection. ${evidence.source_url?`<a class="link" href="${escapeHTML(evidence.source_url)}" target="_blank" rel="noreferrer">Source PlayStation ↗</a>`:""}</p>`:`<p class="method-note">Aucune capture associée à cette tentative.</p>`}${row.run_url?`<p><a class="text-link" href="${escapeHTML(row.run_url)}" target="_blank" rel="noreferrer">Ouvrir cette exécution GitHub Actions ↗</a></p>`:""}`;
    if(!$("detail-dialog").open)$("detail-dialog").showModal();
  }
  function openViewer(index){viewerRows=data.checks.filter(row=>row.evidence_image&&row.evidence_json).sort((a,b)=>timestamp(b)-timestamp(a)).slice(0,100);viewerIndex=index;viewerZoom=1;updateViewer();$("viewer-dialog").showModal();}
  function openViewerById(runId){const rows=data.checks.filter(row=>row.evidence_image&&row.evidence_json).sort((a,b)=>timestamp(b)-timestamp(a)).slice(0,100),index=rows.findIndex(row=>String(row.run_id)===String(runId));if(index>=0){viewerRows=rows;viewerIndex=index;viewerZoom=1;updateViewer();$("viewer-dialog").showModal();}}
  function updateViewer(){const row=viewerRows[viewerIndex];if(!row)return;$("viewer-image").src=row.evidence_image;$("viewer-image").style.transform=`scale(${viewerZoom})`;setText("viewer-position",`${viewerIndex+1} / ${viewerRows.length} · exécution ${row.run_id||"locale"}`);setText("viewer-caption",`${safeStatus(row)} · ${formatDate(row.timestamp)}${row.price!==null&&row.price!==undefined?` · ${formatPrice(row.price)}`:""}`);$("viewer-prev").disabled=viewerIndex<=0;$("viewer-next").disabled=viewerIndex>=viewerRows.length-1;$("viewer-zoom-reset").textContent=`${Math.round(viewerZoom*100)}%`;}
  function download(name,type,content){const blob=new Blob([content],{type}),url=URL.createObjectURL(blob),link=document.createElement("a");link.href=url;link.download=name;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
  function exportCSV(){const fields=["attempt","timestamp","status","price","confidence","source","status_text","error","duration_ms","run_url"],rows=currentFilters();const csv=[fields.join(";"),...rows.map(row=>fields.map(key=>`"${String(row[key]??"").replaceAll('"','""')}"`).join(";"))].join("\r\n");download("ps5stockwatcher-historique.csv","text/csv;charset=utf-8",`\ufeff${csv}`);toast("Export CSV préparé");}
  function exportJSON(){download("ps5stockwatcher-export.json","application/json;charset=utf-8",JSON.stringify({generated_at:new Date().toISOString(),feed_generated_at:data.generated_at,checks:currentFilters(),notifications:data.notifications},null,2));toast("Export JSON préparé");}
  async function copyDashboardLink(){try{await navigator.clipboard.writeText(DASHBOARD_URL);toast("Lien du tableau de bord copié");}catch{const input=document.createElement("textarea");input.value=DASHBOARD_URL;input.style.position="fixed";input.style.opacity="0";document.body.append(input);input.select();const copied=document.execCommand("copy");input.remove();toast(copied?"Lien du tableau de bord copié":DASHBOARD_URL);}}
  async function refresh(manual=false){
    const button=$("refresh-button");if(button.disabled)return;button.disabled=true;button.querySelector("span:last-child").textContent="Mise à jour…";$("feed-status").textContent="Lecture du flux…";
    try{const response=await fetch(`./dashboard.json?ts=${Date.now()}`,{cache:"no-store"});if(!response.ok)throw new Error(`HTTP ${response.status}`);const incoming=validateFeed(await response.json());data=incoming;lastFetchError=false;renderOverview(monitorHealth(data.checks));if(manual)toast("Flux relu; fraîcheur calculée depuis sa génération.");}
    catch(error){lastFetchError=true;setFeedUI();if(!data.checks.length)setText("current-status","Données indisponibles");if(manual)toast("Flux indisponible; dernière copie mémoire conservée.");}
    finally{button.disabled=false;button.querySelector("span:last-child").textContent="Actualiser";}
  }
  function setup(){
    let saved="dark";try{saved=localStorage.getItem("ps5sw-theme")||"dark";}catch{}setTheme(saved,false);
    $$("[data-view]").forEach(button=>button.addEventListener("click",()=>showView(button.dataset.view)));
    $$("[data-go]").forEach(link=>link.addEventListener("click",event=>{event.preventDefault();showView(link.dataset.go);}));
    window.addEventListener("hashchange",()=>showView(location.hash.slice(1),false));
    $$("[data-theme-choice]").forEach(button=>button.addEventListener("click",()=>setTheme(button.dataset.themeChoice)));
    $("theme-toggle").addEventListener("click",()=>setTheme(document.documentElement.dataset.theme==="dark"?"light":"dark"));
    $("refresh-button").addEventListener("click",()=>refresh(true));
    for(const id of ["search","status-filter","error-filter","period-filter","date-from","date-to"])$(id).addEventListener(id==="search"?"input":"change",()=>{pageSize=100;renderHistory();});
    $("chart-period").addEventListener("change",renderCharts);$("notification-filter").addEventListener("change",()=>renderNotifications(notificationEvents(data.checks,data.notifications)));
    $("load-more").addEventListener("click",()=>{pageSize+=100;renderHistory();});$("export-csv").addEventListener("click",exportCSV);$("export-json").addEventListener("click",exportJSON);
    $("detail-dialog").addEventListener("click",event=>{if(event.target===$("detail-dialog")||event.target.closest("[data-close-dialog]"))$("detail-dialog").close();});
    $("viewer-dialog").addEventListener("click",event=>{if(event.target===$("viewer-dialog")||event.target.closest("[data-close-viewer]"))$("viewer-dialog").close();});
    $("viewer-prev").addEventListener("click",()=>{viewerIndex=Math.max(0,viewerIndex-1);viewerZoom=1;updateViewer();});$("viewer-next").addEventListener("click",()=>{viewerIndex=Math.min(viewerRows.length-1,viewerIndex+1);viewerZoom=1;updateViewer();});$("viewer-zoom-in").addEventListener("click",()=>{viewerZoom=Math.min(3,viewerZoom+.25);updateViewer();});$("viewer-zoom-out").addEventListener("click",()=>{viewerZoom=Math.max(.5,viewerZoom-.25);updateViewer();});$("viewer-zoom-reset").addEventListener("click",()=>{viewerZoom=1;updateViewer();});
    const mobileMoreToggle=$("mobile-more-toggle");mobileMoreToggle?.addEventListener("click",event=>{event.stopPropagation();const menu=$("mobile-more-menu"),open=menu.hidden;menu.hidden=!open;event.currentTarget.setAttribute("aria-expanded",String(open));});
    document.addEventListener("click",event=>{const menu=$("mobile-more-menu");if(menu&&!menu.hidden&&!event.target.closest("#mobile-more-menu, #mobile-more-toggle")){menu.hidden=true;mobileMoreToggle?.setAttribute("aria-expanded","false");}});
    document.addEventListener("keydown",event=>{if(event.key==="Escape"){const menu=$("mobile-more-menu");if(menu&&!menu.hidden){menu.hidden=true;mobileMoreToggle?.setAttribute("aria-expanded","false");mobileMoreToggle?.focus();}return;}const editing=["INPUT","TEXTAREA","SELECT"].includes(document.activeElement?.tagName);if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==="k"){event.preventDefault();showView("history");$("search").focus();return;}if(event.key==="/"&&!editing){event.preventDefault();showView("history");$("search").focus();return;}if(!editing&&!event.ctrlKey&&!event.metaKey&&/^[1-8]$/.test(event.key)){const target=document.querySelector(`.nav-item[data-view]:nth-child(${Number(event.key)})`);if(target)showView(target.dataset.view);}});
    showView(location.hash.slice(1)||"overview",false,false);refresh();refreshTimer=setInterval(()=>{refresh(false);},300000);setInterval(()=>{if(data.checks.length){const stats=monitorHealth(data.checks);setHealthUI(stats);renderMonitor(stats);setFeedUI();}},60000);
    if("serviceWorker"in navigator)window.addEventListener("load",()=>navigator.serviceWorker.register("./sw.js").catch(()=>{}));
  }
  setup();
  return {showView,refresh,renderCharts,renderHistory};
})();
