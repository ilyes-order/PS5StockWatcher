const $ = (id) => document.getElementById(id);
const labels = {available:"Disponible",unavailable:"Indisponible",uncertain:"Incertain",error:"Erreur"};
let dataset = {checks:[]};
const dateFmt = new Intl.DateTimeFormat("fr-FR",{dateStyle:"medium",timeStyle:"medium",timeZone:"Europe/Paris"});
const shortFmt = new Intl.DateTimeFormat("fr-FR",{day:"2-digit",month:"2-digit",hour:"2-digit",minute:"2-digit",timeZone:"Europe/Paris"});
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const price = (n) => n !== null && n !== undefined && Number.isFinite(Number(n)) ? `${Number(n).toFixed(2).replace(".",",")} €` : "—";
const fmtDate = (s, compact=false) => { const d=new Date(s); return Number.isNaN(d.valueOf())?"Date inconnue":(compact?shortFmt:dateFmt).format(d); };
function statusText(row){return labels[row.status]||"Inconnu"}
function drawLineChart(node, points, empty, format){
  if(!points.length){node.innerHTML=`<div class="empty">${empty}</div>`;return;}
  const w=600,h=170,l=46,r=12,t=12,b=29, vals=points.map(p=>p.value), min=Math.min(...vals),max=Math.max(...vals), span=max-min||1;
  const x=i=>l+i*(w-l-r)/Math.max(1,points.length-1), y=v=>t+(max-v)*(h-t-b)/span;
  const coords=points.map((p,i)=>`${x(i)},${y(p.value)}`), area=`${l},${h-b} ${coords.join(" ")} ${x(points.length-1)},${h-b}`;
  let grid="";for(let i=0;i<4;i++){let gy=t+i*(h-t-b)/3,gv=max-i*span/3;grid+=`<line class="gridline" x1="${l}" x2="${w-r}" y1="${gy}" y2="${gy}"/><text class="chart-label" x="0" y="${gy+3}">${esc(format(gv))}</text>`;}
  const dots=points.map((p,i)=>`<circle cx="${x(i)}" cy="${y(p.value)}" r="3" fill="#aaa0ff"><title>${esc(p.label)} · ${esc(format(p.value))}</title></circle>`).join("");
  const labelsX=points.length<9?points.map((p,i)=>`<text class="chart-label" x="${x(i)}" y="${h-5}" text-anchor="middle">${esc(p.label)}</text>`).join(""):[0,Math.floor((points.length-1)/2),points.length-1].map(i=>`<text class="chart-label" x="${x(i)}" y="${h-5}" text-anchor="middle">${esc(points[i].label)}</text>`).join("");
  node.innerHTML=`<svg viewBox="0 0 ${w} ${h}" role="img" aria-label="Graphique"><defs><linearGradient id="fill" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="#a99cff" stop-opacity=".28"/><stop offset="1" stop-color="#a99cff" stop-opacity="0"/></linearGradient></defs>${grid}<polygon points="${area}" fill="url(#fill)"/><polyline points="${coords.join(" ")}" fill="none" stroke="#aa9bff" stroke-width="2"/>${dots}${labelsX}</svg>`;
}
function paintCharts(rows){
  const prices=rows.filter(r=>r.status==="available"&&r.price!==null&&r.price!==undefined&&Number.isFinite(Number(r.price))).slice(-30).map(r=>({value:Number(r.price),label:shortFmt.format(new Date(r.timestamp))}));
  drawLineChart($("price-chart"),prices,"Aucun prix de disponibilité enregistré.",v=>`${Number(v).toFixed(0)} €`);
  const parisDate=d=>new Intl.DateTimeFormat("sv-SE",{timeZone:"Europe/Paris",year:"numeric",month:"2-digit",day:"2-digit"}).format(d);
  const days=[];for(let i=6;i>=0;i--){let d=new Date();d.setDate(d.getDate()-i);let key=parisDate(d),n=rows.filter(r=>r.timestamp&&parisDate(new Date(r.timestamp))===key).length;days.push({value:n,label:new Intl.DateTimeFormat("fr-FR",{weekday:"short",day:"numeric",timeZone:"Europe/Paris"}).format(d),key});}
  drawLineChart($("activity-chart"),days,"Aucun contrôle n’est encore enregistré.",v=>`${Math.round(v)}`);
  const palette={available:"#79e2b0",unavailable:"#8390a0",uncertain:"#efc274",error:"#ff8190"};
  const w=600,h=170,l=14,r=12,t=14,b=29, max=Math.max(1,...days.map(day=>rows.filter(x=>x.timestamp&&parisDate(new Date(x.timestamp))===day.key).length));
  let bars="";days.forEach((day,i)=>{const x=l+i*(w-l-r)/7,bw=(w-l-r)/7-12,dayRows=rows.filter(item=>item.timestamp&&parisDate(new Date(item.timestamp))===day.key);let y=h-b;for(const status of ["available","unavailable","uncertain","error"]){const count=dayRows.filter(item=>item.status===status).length,hh=count/max*(h-t-b);y-=hh;if(count)bars+=`<rect x="${x+6}" y="${y}" width="${bw}" height="${hh}" rx="2" fill="${palette[status]}"><title>${esc(day.label)} · ${labels[status]} : ${count}</title></rect>`;}bars+=`<text class="chart-label" x="${x+bw/2+6}" y="${h-5}" text-anchor="middle">${esc(day.label)}</text>`;});
  $("status-chart").innerHTML=`<svg viewBox="0 0 ${w} ${h}" role="img" aria-label="Évolution quotidienne des statuts"><line class="gridline" x1="${l}" x2="${w-r}" y1="${h-b}" y2="${h-b}"/>${bars}</svg>`;
}
function render(){
  const rows=[...dataset.checks].sort((a,b)=>new Date(b.timestamp)-new Date(a.timestamp));
  const latest=rows[0],available=rows.filter(r=>r.status==="available").length,uncertain=rows.filter(r=>["uncertain","error"].includes(r.status)).length;
  $("total-count").textContent=rows.length.toLocaleString("fr-FR");$("available-count").textContent=available.toLocaleString("fr-FR");$("uncertain-count").textContent=uncertain.toLocaleString("fr-FR");
  $("current-status").textContent=latest?statusText(latest):"Aucun contrôle";$("latest-price").textContent=latest?price(latest.price):"—";$("latest-time").textContent=latest?fmtDate(latest.timestamp):"—";
  $("status-description").textContent=latest?(latest.error?`Erreur réseau ou analyse : ${latest.error}`:latest.status_text||"Résultat du dernier contrôle"):"Aucune donnée disponible.";
  $("status-dot").style.background=latest?.status==="available"?"var(--green)":latest?.status==="error"?"var(--red)":latest?.status==="uncertain"?"var(--amber)":"#8390a0";
  $("next-check").textContent="Horaire externe";$("history-note").textContent=dataset.history_limit===null?`${rows.length} contrôles archivés depuis ${dataset.archived_since?fmtDate(dataset.archived_since):"le premier enregistrement"}. Avant l’activation de l’archive, seules les données encore présentes (au plus 1 000) ont pu être reprises.`:`${rows.length} contrôles présents dans watcher-state (fenêtre maximale : 1 000). L’horaire du prochain déclenchement externe n’est pas exposé.`;
  $("updated-at").textContent=`Flux actualisé ${fmtDate(dataset.generated_at)}`;paintCharts(rows);filterAndRender();
}
function filterAndRender(){
  const q=$("search").value.trim().toLocaleLowerCase("fr"),st=$("status-filter").value,days=Number($("period-filter").value),cut=days?Date.now()-days*86400000:0;
  const rows=[...dataset.checks].sort((a,b)=>new Date(b.timestamp)-new Date(a.timestamp)).filter(r=>(st==="all"||r.status===st)&&(!cut||new Date(r.timestamp).valueOf()>=cut)&&(!q||JSON.stringify(r).toLocaleLowerCase("fr").includes(q)));
  $("shown-count").textContent=`${rows.length} contrôle${rows.length===1?"":"s"}`;$("empty-state").hidden=rows.length>0;
  $("history-body").innerHTML=rows.map(r=>`<tr data-id="${esc(r.run_id||r.attempt)}"><td class="mono">#${String(r.attempt).padStart(4,"0")}</td><td>${esc(fmtDate(r.timestamp))}</td><td><span class="badge ${esc(r.status)}">${esc(statusText(r))}</span></td><td>${esc(price(r.price))}</td><td class="confidence">${esc(r.confidence||"—")}</td><td class="mono">${Number.isFinite(Number(r.duration_ms))?`${Math.round(r.duration_ms)} ms`:"—"}</td><td>${r.evidence_image?`<a class="link evidence-link" href="${esc(r.evidence_image)}" target="_blank" rel="noreferrer">Capture ↗</a>`:"<span class='subtle'>Indisponible</span>"}</td><td>${r.run_url?`<a class="link run-link" href="${esc(r.run_url)}" target="_blank" rel="noreferrer">↗</a>`:""}</td></tr>`).join("");
  document.querySelectorAll("#history-body tr").forEach((tr,i)=>tr.addEventListener("click",e=>{if(e.target.closest("a"))return;showDetail(rows[i]);}));
}
async function showDetail(r){
  let evidence=null;if(r.evidence_json){try{const res=await fetch(r.evidence_json);if(res.ok)evidence=await res.json()}catch{}}
  const signals=JSON.stringify(r.signals||{},null,2);
  $("detail-content").innerHTML=`<p class="eyebrow">TENTATIVE #${String(r.attempt).padStart(4,"0")}</p><h2 class="detail-title">${esc(statusText(r))}</h2><p class="subtle">${esc(fmtDate(r.timestamp))} · source : ${esc(r.source||"inconnue")}</p><div class="detail-grid"><div class="detail-cell"><span>PRIX</span><strong>${esc(price(r.price))}</strong></div><div class="detail-cell"><span>CONFIANCE</span><strong>${esc(r.confidence||"—")}</strong></div><div class="detail-cell"><span>DURÉE</span><strong>${Number.isFinite(Number(r.duration_ms))?`${Math.round(r.duration_ms)} ms`:"Non enregistrée"}</strong></div><div class="detail-cell"><span>CONCLUSION</span><strong>${esc(r.status_text||r.error||"—")}</strong></div></div><h3>Signaux enregistrés</h3><pre class="signals">${esc(signals)}</pre>${evidence?`<h3>Preuve visuelle Playwright</h3><img class="evidence-img" src="${esc(evidence.image)}" alt="Capture réelle de la page produit"><p class="evidence-meta">Capture faite le ${esc(fmtDate(evidence.captured_at))}, ${esc(evidence.seconds_after_check)} s après le contrôle. Page et URL source : <a class="link" href="${esc(evidence.source_url)}" target="_blank" rel="noreferrer">PlayStation.com ↗</a></p>`:`<p class="subtle">Aucune capture visuelle conservée pour cette tentative. Le résultat du contrôle reste disponible.</p>`}${r.run_url?`<p><a class="product-link" href="${esc(r.run_url)}" target="_blank" rel="noreferrer">Ouvrir l’exécution GitHub Actions ↗</a></p>`:""}`;
  $("detail-dialog").showModal();
}
$("search").addEventListener("input",filterAndRender);$("status-filter").addEventListener("change",filterAndRender);$("period-filter").addEventListener("change",filterAndRender);document.querySelector(".close").addEventListener("click",()=>$("detail-dialog").close());$("detail-dialog").addEventListener("click",e=>{if(e.target===e.currentTarget)e.currentTarget.close()});
fetch("./dashboard.json",{cache:"no-store"}).then(r=>{if(!r.ok)throw Error("flux indisponible");return r.json()}).then(d=>{dataset=d;$("feed-status").textContent="Données synchronisées";render()}).catch(()=>{$("feed-status").textContent="Flux indisponible";$("current-status").textContent="Données non publiées";$("status-description").textContent="Le flux public sera disponible après le premier déploiement.";$("history-body").innerHTML=""});
