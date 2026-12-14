'use strict';
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const num=n=>Number(n).toLocaleString();
const date=t=>new Date(t*1000).toLocaleString(undefined,{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'});
const labels={monitor:'Command Center checks',login:'SSH sign-in',failure:'Failed sign-in',restart:'Restart',change:'File changed',agent:'Agent online',gap:'Reporting gap',peer:'Tailnet change',service:'Service stopped',recovery:'Service restored',collection:'Check unavailable'};
const caution=['failure','change','gap','service','collection','peer'];
let data=null,tab='Overview',generation=0,download;
const metric=(name,n)=>`<div class="metric"><small>${esc(name)}</small><strong>${num(n)}</strong></div>`;
const row=(title,sub,value,cls='')=>`<div class="row"><div>${esc(title)}${sub?`<small>${esc(sub)}</small>`:''}</div><span class="${cls}">${esc(value)}</span></div>`;
const fold=(id,title,sub,value,inner,cls='')=>`<details id="${id}"><summary><div>${esc(title)}${sub?`<small>${esc(sub)}</small>`:''}</div><span class="${cls}">${esc(value)}</span></summary>${inner}</details>`;
function feed(events){
  return events.map(([ts,id,kind,info])=>row(labels[kind]+' · '+data.devices.find(d=>d.id===id).name,info,date(ts),caution.includes(kind)?'warn':'sub')).join('')||'<p class="empty">No matching events in this period.</p>';
}
const count=kind=>data.devices.reduce((n,d)=>n+(d.counts[kind]||0),0);
const stats=()=>'<div class="grid">'+metric('SSH sign-ins',count('login'))+metric('Failed logins',count('failure'))+metric('File changes',count('change'))+'</div>';
const stamp=d=>d.seen?'Last seen '+date(d.seen):'Awaiting first check-in';
function overview(){
  const online=data.devices.filter(d=>d.online).length;
  const issues=data.devices.filter(d=>!d.online||d.issues.length);
  const alerts=data.review.filter(e=>caution.includes(e[2]));
  const n=issues.length;
  return `<div class="card hero"><div class="pair"><div><p class="eyebrow">LIVE COVERAGE</p>
  <strong>${n?n+(n===1?' device needs attention':' devices need attention'):online+' of '+data.devices.length+' reporting'}</strong>
  <small>${n?online+' of '+data.devices.length+' reporting':'All current checks passing'}</small></div>
  <div class="ring ${n?'warn':'ok'}">${n?'!':'✓'}</div></div>
  ${issues.map(d=>row(d.name,d.issues.join(' · ')||stamp(d),d.online?'Review':'Stale','warn')).join('')}</div>
  <h2>For review · ${alerts.length}</h2>
  <div class="card">${alerts.length?feed(alerts.slice(0,5)):'<p class="empty">No alerts in this period.</p>'}</div>
  ${alerts.length>5?'<button id="all-reviews">View reports →</button>':''}
  ${stats()}
  ${fold('activity','Recent activity','Latest 100 events','',feed(data.events))}`;
}
function devices(){
  return data.devices.map(d=>fold('device-'+d.id,d.name,stamp(d),!d.online?'Stale':d.issues.length?'Review':'Online',
    d.issues.map(i=>row(i,'','!','warn')).join('')+
    Object.entries(d.checks).map(([k,v])=>row(k,'',v?'Active':'Inactive',v?'ok':'warn')).join('')+
    row('Watched files','Account and SSH settings',d.watched)+
    row('Failed sign-ins','',d.counts.failure||0)+row('File changes','',d.counts.change||0)+
    feed(data.events.filter(e=>e[1]===d.id).slice(0,5)),d.online&&!d.issues.length?'ok':'warn')).join('');
}
let selectedHour=23;
const localTime=t=>new Date(t*1000).toLocaleTimeString([],{hour:'numeric',minute:'2-digit'});
function hourlyGraph(hours){
  if(!hours||hours.length!==24)return '';
  const values=hours.map(h=>Number(h[1])),peak=Math.max(...values);
  const ceiling=Math.max(2,Math.ceil(peak/20)*20);
  const x=i=>38+i*12,y=n=>130-112*n/ceiling;
  const points=values.map((v,i)=>x(i)+','+y(v)).join(' ');
  const ticks=[0,1,2].map(i=>{
    const v=ceiling*i/2;
    return `<line x1="38" x2="314" y1="${y(v)}" y2="${y(v)}"/><text x="32" y="${y(v)+4}" text-anchor="end">${num(v)}</text>`;
  }).join('');
  const times=[0,8,16,23].map(i=>`<text x="${x(i)}" y="150" text-anchor="${i===0?'start':i===23?'end':'middle'}">${esc(localTime(hours[i][0]))}</text>`).join('');
  return `<section class="card hourly"><div class="pair"><strong>Blocks per hour</strong><small>Peak ${num(peak)}</small></div>
    <svg id="hour-chart" viewBox="0 0 324 160" role="img" aria-label="Blocked DNS queries per hour, last 24 hours. Peak ${num(peak)}.">
      <defs><linearGradient id="shade" x1="0" x2="0" y1="0" y2="1"><stop stop-color="#b58aff" stop-opacity=".35"/><stop offset="1" stop-color="#b58aff" stop-opacity=".01"/></linearGradient></defs>
      ${ticks}${times}
      <polygon points="38,130 ${points} 314,130" fill="url(#shade)"/>
      <polyline points="${points}" stroke-linejoin="round" stroke-linecap="round" stroke-width="2.5" fill="none"/>
      ${values.map((v,i)=>`<circle cx="${x(i)}" cy="${y(v)}" r="2.4"/>`).join('')}
    </svg>
    <div class="row"><output id="hour-readout" for="hour-select"></output><strong id="hour-count"></strong></div>
    <input id="hour-select" type="range" min="0" max="23" value="${selectedHour}" aria-label="Hour to inspect">
  </section>`;
}
function bindGraph(){
  const chart=$('hour-chart'),slider=$('hour-select');
  if(!chart)return;
  const hours=data.devices.find(d=>d.id==='pi').dns.hourly;
  const dots=chart.querySelectorAll('circle');
  function select(i){
    selectedHour=i;slider.value=i;
    dots.forEach((dot,n)=>dot.classList.toggle('selected',n===i));
    const [t,count]=hours[i];
    $('hour-readout').textContent=localTime(t)+' – '+localTime(t+3600);
    $('hour-count').textContent=num(count)+' blocked';
    slider.setAttribute('aria-valuetext',$('hour-readout').textContent+', '+$('hour-count').textContent);
  }
  slider.oninput=()=>select(Number(slider.value));
  function pick(event){
    const p=new DOMPoint(event.clientX,event.clientY).matrixTransform(chart.getScreenCTM().inverse());
    select(Math.min(23,Math.max(0,Math.round((p.x-38)/12))));
  }
  chart.onpointerdown=e=>{chart.setPointerCapture(e.pointerId);pick(e)};
  chart.onpointermove=e=>{if(chart.hasPointerCapture(e.pointerId))pick(e)};
  select(selectedHour);
}
function network(){
  const pi=data.devices.find(d=>d.id==='pi'),dns=pi.dns;
  let body='<h2>Pi-hole · Last 24 hours</h2>';
  if(dns){
    const pct=(100*dns.blocked/Math.max(1,dns.total)).toFixed(1);
    body+=`<section class="card hero"><div class="pair"><div><p class="eyebrow">BLOCKED DNS QUERIES</p><strong>${num(dns.blocked)}</strong></div><strong>${pct}%</strong></div>
      <progress max="${Number(dns.total)||1}" value="${Number(dns.blocked)}"></progress><small>${num(dns.total)} queries · ${pi.online?'':'Stale · '}${stamp(pi)}</small></section>`;
    body+=hourlyGraph(dns.hourly);
    body+=fold('blocked','Top blocked domains','','',dns.top.map(([domain,n])=>row(domain,'',num(n))).join('')||'None');
    body+=fold('requests','Recently blocked','','',dns.recent.map(([t,domain,ip])=>row(domain,ip,date(t))).join('')||'None');
  }else body+='<div class="card">Pi-hole data unavailable</div>';
  body+='<h2>Tailscale</h2>';
  for(const d of data.devices.filter(d=>['pi','gateway'].includes(d.id))){
    const t=d.tail;
    body+=fold('tail-'+d.id,d.name,t?[t.ip,stamp(d)].join(' · '):stamp(d),!d.online?'Stale':t?.state||'Unavailable',
      (t?.peers||[]).map(([name,ip,up])=>row(name,ip,up?'Online':'Offline',up?'ok':'sub')).join('')||'No visible peers',
      d.online&&t?.state==='Running'?'ok':'warn');
  }
  return body;
}
function reports(){
  const stride=data.days===1?1:24,values=[];
  for(let i=0;i<data.trend.length;i+=stride)values.push(data.trend.slice(i,i+stride).reduce((a,b)=>a+b,0));
  const peak=Math.max(1,...values);
  return stats()+`<h2>Failed sign-ins</h2><div class="card"><div class="chart" aria-hidden="true">${values.map(n=>`<i data-height="${100*n/peak}" ${n?'':'data-empty'}></i>`).join('')}</div>
  <small>${stride===1?'Hourly':'Daily'} · oldest to newest · peak ${Math.max(...values)}</small></div>`+
  fold('breakdown','Activity by device','','',data.devices.map(d=>row(d.name,Object.entries(d.counts).map(([k,v])=>labels[k]+' × '+v).join(' · ')||'No events','')).join(''))+
  fold('changes','Review log','Latest 60 changes and alerts','',feed(data.review))+
  '<a class="download" id="download">Download JSON report</a>';
}
function render(){
  if(!data)return;
  const opened=new Set(Array.from(document.querySelectorAll('details[open]'),x=>x.id));
  $('heading').textContent=tab;
  $('range').hidden=tab==='Network';
  document.querySelectorAll('nav button').forEach(b=>b.setAttribute('aria-current',b.dataset.tab===tab?'page':'false'));
  $('content').innerHTML=({Overview:overview,Devices:devices,Network:network,Reports:reports})[tab]();
  if($('all-reviews'))$('all-reviews').onclick=()=>document.querySelector('[data-tab="Reports"]').click();
  bindGraph();
  document.querySelectorAll('details').forEach(el=>el.open=opened.has(el.id));
  document.querySelectorAll('[data-height]').forEach(el=>el.style.height=el.dataset.height+'%');
  if(download)URL.revokeObjectURL(download);
  if($('download')){
    download=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));
    $('download').href=download;
    $('download').download='sentinal-'+data.days+'d-'+data.now+'.json';
  }
  $('updated').textContent='Updated '+new Date(data.now*1000).toLocaleTimeString([],{hour:'numeric',minute:'2-digit'});
}
function locked(){
  generation++;data=null;
  if(download)URL.revokeObjectURL(download);
  $('content').replaceChildren();$('updated').textContent='';
  $('app').hidden=$('lock').hidden=true;$('login').hidden=false;
}
function error(msg){$('error').textContent=msg;$('error').hidden=!msg}
async function api(path,body){
  return fetch('./api/'+path,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{cache:'no-store'});
}
async function refresh(){
  const request=++generation;
  try{
    const r=await api('report?days='+$('range').value);
    if(request!==generation)return;
    if(r.status===401)return locked();
    if(!r.ok)throw Error();
    const report=await r.json();
    if(request!==generation)return;
    data=report;render();error('');$('login').hidden=true;$('app').hidden=$('lock').hidden=false;
  }catch{error('Report unavailable. Readings may be stale.');}
}
$('login').onsubmit=async e=>{
  e.preventDefault();
  try{
    const r=await api('login',{code:$('code').value});$('code').value='';
    if(!r.ok)return error(r.status===401?'Incorrect code.':'Sign-in unavailable.');
    await refresh();
  }catch{error('Sign-in unavailable.')}
};
$('lock').onclick=async()=>{
  locked();
  try{if(!(await api('logout',{})).ok)throw Error();}catch{error('Could not end the server session. Reconnect and lock again.')}
};
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>{tab=b.dataset.tab;render();window.scrollTo(0,0)});
$('range').onchange=refresh;
refresh();
setInterval(()=>{if(data&&!document.hidden)refresh()},30000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&data)refresh()});
