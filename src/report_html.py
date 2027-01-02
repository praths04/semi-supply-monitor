"""
The HTML page for the monthly report (see src/report.py). One self-contained file: the
report's numbers are embedded as JSON, and a small script draws the cards, tabs and
charts (Chart.js from cdnjs). render(data) -> the page as a string.
"""

import html
import json

CSS = """
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  color:#1a1a1a;background:#f6f6f4;line-height:1.55}
.wrap{max-width:1040px;margin:0 auto;padding:32px 24px 64px}
.top{font-size:13px;color:#666}
h1{font-size:28px;font-weight:600;margin:8px 0 6px}
h2{font-size:20px;font-weight:600;margin:0 0 6px}
.lead{color:#555;margin:0}
.hint{font-size:13px;color:#666;margin:4px 0 0}
.tabs{display:flex;gap:6px;margin:28px 0 8px;border-bottom:1px solid #e2e2de}
.tab{background:none;border:none;border-bottom:2px solid transparent;padding:10px 14px;font-size:15px;color:#555;cursor:pointer}
.tab[aria-selected=true]{color:#1a1a1a;border-bottom-color:#1a1a1a;font-weight:600}
section{margin-top:48px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px;margin-top:18px}
.tile{background:#fff;border:1px solid #e6e6e2;border-radius:10px;padding:16px 18px}
.tile .l{font-size:13px;color:#666}.tile .v{font-size:26px;font-weight:600;margin-top:4px}
.tile .s{font-size:12px;color:#666;margin-top:4px}
.card{background:#fff;border:1px solid #e6e6e2;border-radius:12px;padding:20px 22px;margin-top:16px}
.row{display:flex;justify-content:space-between;gap:16px;align-items:flex-start}
.badge{font-size:12px;padding:3px 9px;border-radius:6px;margin-right:8px;white-space:nowrap}
.b-new{background:#fcebeb;color:#a32d2d}.b-old{background:#faeeda;color:#854f0b}
.b-med{background:#eee;color:#444}
.title{font-size:17px;font-weight:600}
.meta{font-size:13px;color:#666}
.sentence{font-size:15px;margin:12px 0 0}
ol.steps{margin:10px 0 0;padding-left:22px;color:#444;font-size:14px;line-height:1.9}
.note{font-size:13px;color:#854f0b;background:#fdf6ea;border-radius:8px;padding:8px 12px;margin-top:12px}
button{font:inherit;font-size:14px;border:1px solid #cfcfca;background:#fff;border-radius:8px;padding:6px 12px;cursor:pointer}
button:hover{background:#f2f2ef}
.plus{width:38px;font-size:18px;line-height:1;padding:6px 0}
.more{margin-top:16px;border-top:1px solid #eee;padding-top:14px}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{text-align:left;padding:7px 6px;border-top:1px solid #eee;vertical-align:top}
th{color:#666;font-weight:500}
.chartbox{position:relative;height:230px;margin-top:10px}
.legend{display:flex;flex-wrap:wrap;gap:16px;font-size:12px;color:#666;margin-top:12px}
.legend i{display:inline-block;width:18px;height:0;border-top:2px solid;margin-right:6px;vertical-align:middle}
.snippet{font-family:ui-monospace,Menlo,monospace;font-size:12px;background:#f4f4f1;border-radius:8px;padding:12px;white-space:pre;overflow-x:auto;margin-top:10px}
.muted{color:#777;font-size:13px}
select{font:inherit;font-size:14px;padding:6px 10px;border-radius:8px;border:1px solid #cfcfca;background:#fff}
ul.shifts{margin:10px 0 0;padding-left:20px;line-height:1.9;font-size:14px}
"""

SCRIPT = r"""
const $=(h)=>{const d=document.createElement('div');d.innerHTML=h.trim();return d.firstChild};
const esc=(s)=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const money=(v)=>v==null?'-':Math.abs(v)>=1e9?'$'+(v/1e9).toFixed(1)+'B':Math.abs(v)>=1e6?'$'+(v/1e6).toFixed(1)+'M':Math.abs(v)>=1e3?'$'+Math.round(v/1e3)+'K':'$'+Math.round(v);
const mlabel=(m)=>{const [y,mo]=m.split('-');return new Date(+y,+mo-1,1).toLocaleString('en-US',{month:'short',year:'2-digit'})};
const C={blue:'#257de0',orange:'#f47230',aqua:'#00b894',gray:'#b3b3b3',grid:'#ececea',text:'#666'};
const charts={};

function csv(name,cols,rows){const q=v=>'"'+String(v??'').replace(/"/g,'""')+'"';
  const blob=new Blob([[cols.map(q).join(','),...rows.map(r=>r.map(q).join(','))].join('\n')],{type:'text/csv'});
  const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=name.replace(/\W+/g,'_')+'.csv';a.click()}
function table(cols,rows){return '<table><tr>'+cols.map(c=>'<th>'+esc(c)+'</th>').join('')+'</tr>'+rows.map(r=>'<tr>'+r.map(c=>'<td>'+esc(c)+'</td>').join('')+'</tr>').join('')+'</table>'}
function dataBlock(id,name,cols,rows){return `<div style="margin-top:12px"><button data-show="${id}">View data</button> <button data-csv="${id}">Download CSV</button><div id="${id}" hidden style="margin-top:10px">${table(cols,rows)}</div></div>`}
const DATA={};

function lineChart(canvas,labels,sets,opts={}){return new Chart(canvas,{type:'line',data:{labels:labels.map(mlabel),datasets:sets},
  options:{responsive:true,maintainAspectRatio:false,interaction:{mode:'index',intersect:false},
  plugins:{legend:{display:false},tooltip:{callbacks:{label:opts.label||(t=>t.dataset.label+': '+t.parsed.y)}}},
  scales:{x:{grid:{display:false},ticks:{color:C.text,maxTicksLimit:8,maxRotation:0}},y:{grid:{color:C.grid},ticks:{color:C.text,callback:opts.y||(v=>v)},min:opts.min}}}})}

function warningChart(w,canvas){const c=w.chart;const base=a=>{const v=a.slice(0,12).filter(x=>x!=null);const m=v.reduce((s,x)=>s+x,0)/(v.length||1);return a.map(x=>x==null||!m?null:Math.round(100*x/m))};
  const sets=[{label:'Dollars',data:base(c.value),raw:c.value.map(money),borderColor:C.blue,borderWidth:2,pointRadius:0}];
  if(c.weight_ok){sets.push({label:'Kilos',data:base(c.weight),raw:c.weight.map(v=>v==null?'-':(v/1000).toFixed(1)+' t'),borderColor:C.orange,borderDash:[10,4],borderWidth:2,pointRadius:0});
    sets.push({label:'Price per kg',data:base(c.price),raw:c.price.map(v=>v==null?'-':'$'+Math.round(v).toLocaleString()+'/kg'),borderColor:C.aqua,borderDash:[2,3],borderWidth:2,pointRadius:0})}
  lineChart(canvas,c.months,sets,{min:0,y:v=>v+'%',label:t=>t.dataset.label+': '+t.dataset.raw[t.dataIndex]+' ('+t.parsed.y+'% of first-year average)'})}

function warningCard(w,i){const id='w'+i;
  const badge=w.new?'<span class="badge b-new">New</span>':`<span class="badge b-old">Month ${w.months}</span>`;
  const tier=w.tier!=='Low'?` · ${esc(w.tier)} risk`:'';
  const rows=w.chart.months.map((m,k)=>[m,money(w.chart.value[k]),w.chart.weight?((w.chart.weight[k]??0)/1000).toFixed(1)+' t':'-',w.chart.price&&w.chart.price[k]!=null?'$'+Math.round(w.chart.price[k]).toLocaleString():'-',w.chart.share[k]!=null?w.chart.share[k].toFixed(1)+'%':'-']);
  DATA[id+'d']={name:w.country+' '+w.product,cols:['Month','Dollars','Kilos (air + ship)','Price per kg','Share'],rows};
  const legend='<div class="legend"><span><i style="border-color:'+C.blue+'"></i>Dollars</span>'+(w.chart.weight_ok?'<span><i style="border-color:'+C.orange+';border-top-style:dashed"></i>Kilos</span><span><i style="border-color:'+C.aqua+';border-top-style:dotted"></i>Price per kg</span>':'<span class="muted">Kilos not shown: under 80% travels by air or ship</span>')+'</div>';
  return $(`<div class="card"><div class="row"><div>${badge}<span class="title">${esc(w.country)} · ${esc(w.product)}</span>
  <div class="meta" style="margin-top:4px">${w.share}% of U.S. imports${tier}</div></div>
  <div style="display:flex;gap:8px;flex-shrink:0"><button class="plus" aria-label="Show evidence" data-more="${id}">+</button><button data-verify="${i}">Verified</button></div></div>
  <p class="sentence">${esc(w.sentence)}</p><ol class="steps">${w.steps.map(s=>'<li>'+esc(s)+'</li>').join('')}</ol>
  ${w.notes.map(n=>'<div class="note">'+esc(n)+'</div>').join('')}
  <div id="${id}" class="more" hidden><div class="muted">Kinds of signal agreeing: ${esc(w.kinds)} (${w.n_kinds} of 5)</div>
  ${table(['Signal','This month','Normal','Change'],w.evidence)}
  <p class="muted" style="margin:16px 0 0">Last 24 months, as % of their first-year average (hover for the real values)</p>${legend}
  <div class="chartbox"><canvas id="${id}c" role="img" aria-label="Trend of dollars${w.chart.weight_ok?', kilos and price per kilo':''} for ${esc(w.country)} ${esc(w.product)}"></canvas></div>
  ${dataBlock(id+'d','',DATA[id+'d'].cols,rows)}</div><div id="${id}v" hidden></div></div>`)}

function verifyLink(w){const repo=(R.links||{}).Project;if(!repo)return null;
  const q=new URLSearchParams({template:'verify.yml',title:'Verified: '+w.country+' · '+w.product+' ('+R.month+')',
    product:w.hs6,country:w.country_raw,data_month:R.month,kinds:String(w.n_kinds)});
  return repo.replace(/\/$/,'')+'/issues/new?'+q.toString()}
function verifySnippet(w){const today=new Date().toLocaleDateString('en-CA');const link=verifyLink(w);
  const online=link?`<p style="margin:0 0 10px;font-size:14px"><a href="${esc(link)}" target="_blank" rel="noopener" style="font-weight:600;color:#185fa5">Record this check on GitHub →</a><br><span class="muted">Opens a form already filled in; add what you checked and submit. The warning moves to the Verified tab a few minutes later, and comes back if it gets worse. Needs a GitHub account with access to the project.</span></p>`:'';
  return `<div class="more">${online}<div class="muted">${link?'Or add it by hand: ':'To record this check, '}add this entry to <b>reports/verified.yaml</b> (on GitHub: open the file, press the pencil, paste it under <code>verified:</code>).</div>
  <div class="snippet">- product: "${w.hs6}"\n  country: "${w.country_raw}"\n  data_month: "${R.month}"\n  kinds: ${w.n_kinds}\n  verified_by: ""\n  verified_on: "${today}"\n  note: ""</div></div>`}

function renderMonth(){const root=document.getElementById('t-month');const main=R.warnings.filter(w=>!w.small),small=R.warnings.filter(w=>w.small);
  const sec=$(`<section style="margin-top:28px"><h2>Needs attention</h2><p class="hint">Largest suppliers first. Each warning has at least ${R.settings.kinds} kinds of signal agreeing. Press + for the evidence and the trend.</p></section>`);
  if(!R.warnings.length)sec.appendChild($('<div class="card">No warnings this month.</div>'));
  main.forEach(w=>sec.appendChild(warningCard(w,R.warnings.indexOf(w))));
  if(small.length){const s=$(`<div class="card"><div class="row"><div class="meta" style="font-size:14px">Also flagged, smaller suppliers (under ${R.settings.small}% of imports): ${small.length}</div><button class="plus" data-more="small" aria-label="Show smaller suppliers">+</button></div><div id="small" hidden></div></div>`);
    small.forEach(w=>s.querySelector('#small').appendChild(warningCard(w,R.warnings.indexOf(w))));sec.appendChild(s)}
  root.appendChild(sec);
  const m=R.market;const ms=$(`<section><h2>Market at a glance</h2><p class="hint">U.S. imports over the 12 months to ${R.month_name}, in dollars. The % under each value is the change against the 12 months before.</p><div class="grid">${m.products.map(p=>`<div class="tile"><div class="l">${esc(p.product)}</div><div class="v">${p.imports_12m_label}</div><div class="s">${p.change} vs a year earlier</div></div>`).join('')}</div>
  <div class="card"><div class="title" style="font-size:16px">Who supplies each product</div><p class="hint">Each country's share of U.S. imports of that product over the last 12 months, by dollar value.</p>
  <div class="chartbox" style="height:${m.products.length*44+60}px"><canvas id="dom" role="img" aria-label="Stacked bars of the top three suppliers' shares for each product"></canvas></div>${dataBlock('domd','',['Product','1st','2nd','3rd'],m.products.map(p=>[p.product,...p.top.map(t=>t.country+' '+t.share+'%')]))}</div>
  <div class="card"><div class="row"><div class="title" style="font-size:16px">Who supplies it, month by month</div><select id="prodsel" aria-label="Product">${m.products.map((p,i)=>`<option value="${i}">${esc(p.product)}</option>`).join('')}</select></div><p class="hint">Monthly U.S. imports of the chosen product, by its top three suppliers today.</p><div class="legend" id="trendleg"></div><div class="chartbox"><canvas id="trend" role="img" aria-label="Monthly imports by supplier for the chosen product"></canvas></div><div id="trenddata"></div></div>
  <div class="card"><div class="title" style="font-size:16px">Biggest shifts in a year</div><ul class="shifts">${m.shifts.map(s=>'<li>'+esc(s)+'</li>').join('')}</ul></div></section>`);
  DATA.domd={name:'who supplies each product',cols:['Product','1st','2nd','3rd'],rows:m.products.map(p=>[p.product,...p.top.map(t=>t.country+' '+t.share+'%')])};
  root.appendChild(ms);
  const c=R.context;const cs=$(`<section><h2>Context</h2><div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(300px,1fr))">
  <div class="card" style="margin-top:0"><div class="title" style="font-size:16px">U.S. chip-industry capacity use</div><p class="hint">Federal Reserve, % of capacity in use, monthly.</p><div class="chartbox"><canvas id="util" role="img" aria-label="Capacity utilization over 24 months, latest ${c.utilization.latest}%"></canvas></div>${dataBlock('utild','',['Month','% of capacity'],c.utilization.months.map((mm,k)=>[mm,c.utilization.values[k]]))}</div>
  <div class="card" style="margin-top:0"><div class="title" style="font-size:16px">Days of inventory</div><p class="hint">How many days each company's inventory would last, by quarter. Micron in blue; hover for the others.</p><div class="chartbox"><canvas id="dio" role="img" aria-label="Days of inventory by company over 12 quarters; Micron latest ${c.dio.mu_latest} days"></canvas></div>${dataBlock('diod','',['Quarter',...Object.keys(c.dio.companies)],c.dio.quarters.map((q,k)=>[q,...Object.values(c.dio.companies).map(a=>a[k]??'-')]))}</div></div></section>`);
  DATA.utild={name:'capacity use',cols:['Month','% of capacity'],rows:c.utilization.months.map((mm,k)=>[mm,c.utilization.values[k]])};
  DATA.diod={name:'days of inventory',cols:['Quarter',...Object.keys(c.dio.companies)],rows:c.dio.quarters.map((q,k)=>[q,...Object.values(c.dio.companies).map(a=>a[k]??'-')])};
  root.appendChild(cs);
  const f=R.freshness;const fs=$(`<section><div class="card"><div class="title" style="font-size:16px">How fresh is this?</div>
  <table style="margin-top:8px"><tr><th>Trade data through</th><td>${R.month_name} (month ended ${f.month_end})</td></tr>
  <tr><th>Published by Census</th><td>${f.released||'not recorded'}${f.census_days!=null?' · '+f.census_days+' days after the month ended':''}</td></tr>
  <tr><th>First pulled by our pipeline</th><td>${f.pulled||'not recorded'}${f.our_days!=null?' · '+f.our_days+' days after Census published':''}</td></tr>
  <tr><th>Detection latency</th><td>${f.total_days!=null?'<b>'+f.total_days+' days</b> from the end of the month to our data':'not recorded'}</td></tr>
  <tr><th>Report made</th><td>${f.report}</td></tr>
${(R.not_refreshed||[]).length?'<tr><th>Not refreshed this run</th><td>'+R.not_refreshed.map(n=>esc(n.source)+': using the pull from '+esc(n.last_pulled)+' ('+esc(n.step)+' failed)').join('; ')+'</td></tr>':''}
  <tr><th>Revised since the previous pull</th><td>${esc(R.revision_line)}${R.revisions.some(r=>r.revised)?' <button class="plus" data-more="revs" aria-label="Show revisions">+</button>':''}</td></tr></table>
  <div id="revs" hidden class="more"><p class="muted" style="margin:0 0 8px">Sources sometimes update earlier months as fuller information arrives (late or corrected paperwork, fuller survey data, restated filings). Numbers from those months may differ from last month's report.</p>${table(['Source','Item','Month','Values changed','Net change','Pulls compared'],R.revisions.flatMap(r=>r.months.map(m=>[r.source,m.item,m.month,m.records,m.net_change==null?'-':(Math.abs(m.net_change)>=1000?money(m.net_change):(+m.net_change).toFixed(2)),r.old+' vs '+r.new])))}</div>
  <p class="muted" style="margin:10px 0 0">Values are in dollars, so a jump can reflect price more than volume. Weight covers air and ship only.</p></div></section>`);
  root.appendChild(fs)}

function renderVerified(){const root=document.getElementById('t-verified');
  const h=R.verified_hidden;root.appendChild($(`<section style="margin-top:28px"><h2>Verified</h2><p class="hint">Warnings someone has checked (from reports/verified.yaml). A verified warning stays here while it holds steady, and goes back to "Needs attention" if more kinds of signal agree, or if it clears and fires again.</p></section>`));
  const s=root.querySelector('section');
  s.appendChild($(`<div class="card"><div class="title" style="font-size:16px">Verified and still quiet this month: ${h.length}</div>${h.length?table(['Product','Country','Kinds now','Verified by','On','Note'],h.map(w=>[w.product,w.country,w.n_kinds,w.check.verified_by,w.check.verified_on,w.check.note||''])):'<p class="muted">None.</p>'}</div>`));
  const log=R.verification_log;s.appendChild($(`<div class="card"><div class="title" style="font-size:16px">All checks</div>${log.length?table(['Product','Country','Report month','Kinds then','Verified by','On','Note'],log.map(e=>[e.product,e.country,e.data_month,e.kinds,e.verified_by,e.verified_on,e.note||''])):'<p class="muted">No checks recorded yet. Press Verified on a warning to see how to add one.</p>'}</div>`))}

function renderTables(){const root=document.getElementById('t-data');const s=$(`<section style="margin-top:28px"><h2>Data and tables</h2><p class="hint">Every table behind this report. Definitions: kpis/kpis.yaml.</p></section>`);
  Object.entries(R.tables).forEach(([name,t],i)=>{DATA['t'+i]={name,cols:t.cols,rows:t.rows};
    s.appendChild($(`<div class="card"><div class="row"><div class="title" style="font-size:16px">${esc(name)}</div><button data-csv="t${i}">Download CSV</button></div><div style="margin-top:8px">${table(t.cols,t.rows)}</div></div>`))});
  root.appendChild(s)}

function drawMarket(){const m=R.market;const cols=[C.blue,'#85b7eb','#b5d4f4','#dcdcd8'];
  new Chart(document.getElementById('dom'),{type:'bar',data:{labels:m.products.map(p=>p.product.split(' (')[0]),datasets:[0,1,2,3].map(i=>({label:['1st','2nd','3rd','All others'][i],
    data:m.products.map(p=>i<3?(p.top[i]?.share??0):Math.max(0,100-p.top.reduce((s,t)=>s+t.share,0))),backgroundColor:cols[i],borderColor:'#fff',borderWidth:{right:2},barThickness:22}))},
    options:{indexAxis:'y',responsive:true,maintainAspectRatio:false,plugins:{legend:{display:false},tooltip:{callbacks:{label:t=>(t.datasetIndex<3?m.products[t.dataIndex].top[t.datasetIndex]?.country:'All others')+': '+t.parsed.x.toFixed(1)+'%'}}},
    scales:{x:{stacked:true,max:100,grid:{color:C.grid},ticks:{color:C.text,callback:v=>v+'%'}},y:{stacked:true,grid:{display:false},ticks:{color:C.text}}}},
    plugins:[{id:'lbl',afterDatasetsDraw(ch){const x=ch.ctx;x.save();x.font='12px sans-serif';x.fillStyle='#fff';x.textBaseline='middle';ch.getDatasetMeta(0).data.forEach((b,i)=>{const t=m.products[i].top[0];if(t&&t.share>=14)x.fillText(t.country+' '+Math.round(t.share)+'%',ch.scales.x.getPixelForValue(0)+6,b.y)});x.restore()}}]});
  const sel=document.getElementById('prodsel');const draw=()=>{const p=m.products[+sel.value];const palette=[C.blue,C.orange,C.aqua,C.gray];const names=Object.keys(p.series);
    if(charts.trend)charts.trend.destroy();
    charts.trend=lineChart(document.getElementById('trend'),p.months,names.map((n,i)=>({label:n,data:p.series[n],borderColor:palette[i],borderWidth:2,pointRadius:0,borderDash:[[],[10,4],[2,3],[6,2,2,2]][i]})),{min:0,y:v=>money(v),label:t=>t.dataset.label+': '+money(t.parsed.y)});
    document.getElementById('trendleg').innerHTML=names.map((n,i)=>`<span><i style="border-color:${palette[i]};border-top-style:${['solid','dashed','dotted','dashed'][i]}"></i>${esc(n)}</span>`).join('');
    DATA.trendd={name:p.product+' by supplier',cols:['Month',...names],rows:p.months.map((mm,k)=>[mm,...names.map(n=>p.series[n][k])])};
    document.getElementById('trenddata').innerHTML=dataBlock('trendd','',DATA.trendd.cols,DATA.trendd.rows)};
  sel.onchange=draw;draw();
  const c=R.context;lineChart(document.getElementById('util'),c.utilization.months,[{label:'Capacity use',data:c.utilization.values,borderColor:C.blue,borderWidth:2,pointRadius:0}],{y:v=>v+'%',label:t=>'Capacity use: '+t.parsed.y+'%'});
  new Chart(document.getElementById('dio'),{type:'line',data:{labels:c.dio.quarters,datasets:Object.entries(c.dio.companies).map(([k,v])=>({label:k,data:v,borderColor:k==='MU'?C.blue:C.gray,borderWidth:k==='MU'?2.5:1.5,pointRadius:0}))},
    options:{responsive:true,maintainAspectRatio:false,interaction:{mode:'index',intersect:false},plugins:{legend:{display:false}},scales:{x:{grid:{display:false},ticks:{color:C.text,maxTicksLimit:6,maxRotation:0}},y:{grid:{color:C.grid},ticks:{color:C.text}}}}})}

document.addEventListener('click',e=>{const b=e.target.closest('button');if(!b)return;
  if(b.dataset.more){const p=document.getElementById(b.dataset.more);p.hidden=!p.hidden;b.textContent=p.hidden?'+':'−';
    const i=b.dataset.more.slice(1);if(!p.hidden&&b.dataset.more!=='small'&&!charts[b.dataset.more]){charts[b.dataset.more]=1;warningChart(R.warnings[+i],document.getElementById(b.dataset.more+'c'))}}
  if(b.dataset.verify){const w=R.warnings[+b.dataset.verify];const p=document.getElementById('w'+b.dataset.verify+'v');if(!p.innerHTML)p.innerHTML=verifySnippet(w);p.hidden=!p.hidden}
  if(b.dataset.show){const p=document.getElementById(b.dataset.show);p.hidden=!p.hidden;b.textContent=p.hidden?'View data':'Hide data'}
  if(b.dataset.csv){const d=DATA[b.dataset.csv];csv(d.name,d.cols,d.rows)}
  if(b.dataset.tab){document.querySelectorAll('.tab').forEach(t=>t.setAttribute('aria-selected',t===b));document.querySelectorAll('.panel').forEach(p=>p.hidden=p.id!==b.dataset.tab)}});

renderMonth();renderVerified();renderTables();drawMarket();
"""


def render(data: dict) -> str:
    payload = json.dumps(data, default=str).replace("</", "<\\/")
    f, ctx = data["freshness"], data["context"]
    typical = ctx["typical_warnings"]
    util = ctx["utilization"]
    dio = ctx["dio"]
    cleared = data["cleared"]
    change = f"{data['new_count']} new" if data["new_count"] else "no new warnings"
    cleared_txt = f"{len(cleared)} cleared: {', '.join(cleared)}" if cleared else "none cleared"
    tiles = [
        ("Open warnings", str(len(data["warnings"])), f"typical month: {typical:g}"),
        ("Compared with last month", change, cleared_txt),
        ("U.S. chip capacity use", f"{util['latest']}%",
         f"{util['latest_month']}" + (f", {util['change']:+.1f} pts vs a year ago" if util["change"] is not None else "")),
        ("Micron days of inventory", str(dio["mu_latest"]),
         f"{dio['mu_quarter']}" + (f"; {dio['mu_year_ago']} a year earlier" if dio["mu_year_ago"] else "")),
    ]
    tile_html = "".join(f'<div class="tile"><div class="l">{html.escape(a)}</div><div class="v">{html.escape(b)}</div>'
                        f'<div class="s">{html.escape(c)}</div></div>' for a, b, c in tiles)
    verified_n = len(data["verified_hidden"])
    links_html = " · ".join(f'<a href="{html.escape(u)}" style="color:#555">{html.escape(n)}</a>'
                            for n, u in (data.get("links") or {}).items())
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Semiconductor supply risk: {html.escape(data['month_name'])}</title>
<style>{CSS}</style></head>
<body><div class="wrap">
<div class="top">Semiconductor supply risk monitor · {html.escape(data['month_name'])} trade data · made {html.escape(data['generated'])}</div>
<h1>{html.escape(data['headline'])}</h1>
<p class="lead">{html.escape(data['subheadline'])}</p>
<div class="grid" style="margin-top:24px">{tile_html}</div>
<div class="tabs" role="tablist">
<button class="tab" role="tab" aria-selected="true" data-tab="t-month">This month</button>
<button class="tab" role="tab" aria-selected="false" data-tab="t-verified">Verified ({verified_n})</button>
<button class="tab" role="tab" aria-selected="false" data-tab="t-data">Data and tables</button>
</div>
<div id="t-month" class="panel"></div>
<div id="t-verified" class="panel" hidden></div>
<div id="t-data" class="panel" hidden></div>
<p class="muted" style="margin-top:48px">{links_html}<br>Built by the pipeline from public U.S. Census, Federal Reserve and SEC data. Wording from reports/templates.yaml; warning rules from kpis/kpis.yaml (chosen by backtest, docs/backtest.md).</p>
</div>
<script>const R={payload};</script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.js"></script>
<script>{SCRIPT}</script>
</body></html>
"""
