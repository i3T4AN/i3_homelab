'use strict';
const $ = id => document.getElementById(id);
const showError = e => { $('error').textContent = e.message; $('error').scrollIntoView(); };
const element = (tag, text, cls) => {
  const el = document.createElement(tag);
  el.textContent = text;
  if (cls) el.className = cls;
  return el;
};
// Command Center owns the return button when it hosts the console.
if(window.self!==window.top) document.querySelector('header a').hidden=true;
let token = '';
async function api(data, endpoint='run', bearer=token, keepalive=false) {
  if(endpoint!=='terminal') $('error').textContent = '';
  const response = await fetch('v1/'+endpoint, {
    method:'POST', keepalive, headers:{'Authorization':'Bearer '+bearer, 'Content-Type':'application/json'},
    body:JSON.stringify(data)
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || 'Request failed');
  return payload;
}
const access = data => api(data,'access').then(v=>v.result);
const query = (target,op) => api({target,op}).then(v=>v.result);
const date = t => new Date(t*1000).toLocaleString();
function tab(name) {
  $('issued').hidden = true;
  $('issued').textContent = '';
  for (const item of document.querySelectorAll('[data-tab]')) {
    const selected = item.dataset.tab === name;
    item.classList.toggle('active',selected);
    item.setAttribute('aria-current',selected?'page':'false');
    $(item.dataset.tab).hidden = !selected;
  }
  if(name==='access') loadAccess().catch(showError);
  window.scrollTo(0,0);
  if(name==='shells') shells.layout();
}
async function loadAccess() {
  const clients = await access({op:'clients'});
  $('clients').replaceChildren();
  for (const c of clients) {
    const row = element('article',c.name+' · '+c.role,'row');
    if (c.role!=='admin') {
      const revoke = element('button','Revoke');
      revoke.onclick = async () => {
        if (!confirm('Revoke '+c.name+'?')) return;
        try { await access({op:'revoke',id:c.id,confirm:true}); await loadAccess(); }
        catch(e) { showError(e); }
      };
      row.append(revoke);
    }
    $('clients').append(row);
  }
  const history=await access({op:'audit'});
  $('audit').replaceChildren(...history.map(r=>{
    const card=element('article',r.client+' · '+r.target+' / '+r.op);
    card.append(element('br',''),element('small',date(r.ts)+' · HTTP '+r.status+' · '+r.elapsed_ms+' ms'));
    return card;
  }));
}
async function refresh() {
  const {role,result} = await api({target:'lab',op:'registry'});
  const health = await query('lab','health');
  const entries=Object.entries(result.devices);
  $('refreshed').textContent='Updated '+new Date().toLocaleTimeString([], {hour:'numeric',minute:'2-digit'});
  $('role').textContent = role;
  $('count').textContent = Object.values(health).filter(v=>v.state==='online').length+'/'+entries.length;
  $('units').textContent = entries.reduce((sum,[,d])=>sum+Object.keys(d.units).length,0);
  $('devices').replaceChildren();
  const targets=new Set(['lab','repo']);
  for (const [id,d] of entries) {
    targets.add(id);
    Object.keys(d.units).forEach(k=>targets.add(k));
    const {state,age_s}=health[id];
    const detail = element('details','');
    const summary = element('summary',id);
    summary.append(element('small',state+' · '+(age_s===null?'–':age_s+'s'),state));
    detail.append(summary,element('p',[d.name,d.lan,d.tail,...d.aliases].filter(Boolean).join(' · ')));
    for (const [k,u] of Object.entries(d.units)) detail.append(element('p',k+' → '+u));
    detail.dataset.device=id;
    $('devices').append(detail);
  }
  shells.registry(result.devices,health);
  $('target').replaceChildren(...Array.from(targets,k=>new Option(k,k)));
  $('operation').replaceChildren();
  $('ops').replaceChildren();
  for (const [op,description] of Object.entries(result.operations)) {
    $('ops').append(element('article',op+' · '+description));
    if (op!=='restart' && (role!=='read'||op!=='logs')) $('operation').add(new Option(op,op));
  }
  $('operation').value='health';
  archiveFields();
  document.querySelector('[data-tab=access]').hidden=role!=='admin';
  if(!token)return;
  $('login').hidden=true;
  $('console').hidden=$('lock').hidden=false;
  tab('overview');
}
$('signin').onsubmit=async e=>{
  e.preventDefault();
  if($('token').disabled)return;
  const code=$('token').value.trim();
  $('token').disabled=true;
  $('token').value='';
  try { token=(await api({code},'login')).result; await refresh(); shells.unlock(code); } catch(e) { token='';showError(e); }
  finally { $('token').disabled=false; }
};
function archiveFields() {
  const search=$('operation').value==='search';
  $('archive-fields').hidden=!search;
  $('archive-query').disabled=$('archive-source').disabled=!search;
  $('archive-query').required=search;
  if(search) $('target').value='i3';
  $('target').disabled=search;
}
$('operation').onchange=archiveFields;
$('run').onsubmit=async e=>{
  e.preventDefault();
  $('result').hidden=true;
  try {
    const op=$('operation').value;
    const result=op==='search'
      ? (await api({target:'i3',op,query:$('archive-query').value,source:$('archive-source').value||'all'})).result
      : await query($('target').value,op);
    $('result').textContent=JSON.stringify(result,null,2);
    $('result').hidden=false;
  } catch(e) { showError(e); }
};
$('issue').onsubmit=async e=>{
  e.preventDefault();
  try {
    const data=await access({op:'issue',role:$('scope').value,name:$('name').value});
    $('issued').textContent='Copy once\n'+data.token;
    $('issued').hidden=false;
    $('name').value='';
    await loadAccess();
  } catch(e) { showError(e); }
};
const embedded=window.self!==window.top&&location.pathname==='/lapi/embedded';
if(embedded){
  document.documentElement.classList.add('in-viewer');
  $('login').hidden=true;
  let pending=true, locking=false;
  const fallback=setTimeout(()=>{pending=false;$('login').hidden=false;},8000);
  window.addEventListener('message',async event=>{
    if(event.origin!=='https://@@address.media@@'||event.source!==parent)return;
    if(event.data==='lock-lapi'){
      locking=true;
      pending=false;
      clearTimeout(fallback);
      await lockConsole();
      return;
    }
    if(!pending||event.data?.type!=='lapi-login')return;
    pending=false;
    clearTimeout(fallback);
    try{
      const session=(await api({ticket:event.data.ticket},'launch')).result;
      if(locking){
        await Promise.allSettled([session.console,session.terminal].map(key=>api({},'logout',key,true)));
        return;
      }
      token=session.console;
      shells.unlock(null,session.terminal);
      await refresh();
    }catch(e){$('login').hidden=false;showError(e);}
  });
  parent.postMessage('lapi-ready','https://@@address.media@@');
  window.addEventListener('pagehide',()=>{if(token)api({},'logout',token,true).catch(()=>{});});
}
async function lockConsole(){
  $('console').hidden=true;
  try {
    await Promise.allSettled([shells.lock(),token && api({},'logout',token,true)]);
  } finally {
    token='';
    if(embedded){
      $('login').hidden=false;
      parent.postMessage('lapi-locked','https://@@address.media@@');
    } else location.reload();
  }
}
$('lock').onclick=lockConsole;
$('refresh').onclick=()=>refresh().catch(showError);
for (const btn of document.querySelectorAll('[data-tab]')) btn.onclick=()=>tab(btn.dataset.tab);
fetch('v1').then(r=>r.json()).then(v=>{ $('version').textContent='v'+v.version; }).catch(showError);
