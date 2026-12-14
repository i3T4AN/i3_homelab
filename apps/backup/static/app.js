'use strict';
let state=null,timer=null;
const $=s=>document.querySelector(s);
const node=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;};
const bytes=n=>{if(!n)return '0 GB';return (n/1e9).toFixed(n>1e11?0:1)+' GB';};
const date=t=>t?new Date(t*1000).toLocaleString(undefined,{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}):'Never backed up';
async function api(path,data){const r=await fetch('./api/'+path,{credentials:'same-origin',headers:data?{'Content-Type':'application/json'}:{},method:data?'POST':'GET',body:data?JSON.stringify(data):undefined});const x=await r.json();if(!r.ok)throw new Error(x.error||'Request failed');return x;}
function toast(text){$('#toast').textContent=text;$('#toast').hidden=false;setTimeout(()=>$('#toast').hidden=true,6500);}
function modal(title){$('#modal-title').textContent=title;$('#modal-body').replaceChildren();$('#modal').showModal();return $('#modal-body');}
function button(text,action,cls='secondary'){const b=node('button',text,cls);b.type='button';b.onclick=action;return b;}
function selectTab(name,focus=false){
 for(const tab of document.querySelectorAll('.dashboard-tabs [role="tab"]')){
  const selected=tab.id==='tab-'+name;tab.setAttribute('aria-selected',String(selected));tab.tabIndex=selected?0:-1;
  document.getElementById(tab.getAttribute('aria-controls')).hidden=!selected;
  if(selected&&focus)tab.focus();
 }
}
for(const tab of document.querySelectorAll('.dashboard-tabs [role="tab"]')){
 tab.onclick=()=>selectTab(tab.id.slice(4));
 tab.onkeydown=e=>{if(!['ArrowLeft','ArrowRight','Home','End'].includes(e.key))return;e.preventDefault();selectTab(e.key==='Home'?'overview':e.key==='End'?'devices':tab.id==='tab-overview'?'devices':'overview',true);};
}
function showLogin(){clearInterval(timer);$('#login').hidden=false;$('#dashboard').hidden=true;$('#lock').hidden=true;}
async function refresh(){try{state=await api('status');render();}catch(e){$('#recovery-summary').textContent='Update failed · Readings may be stale';toast(e.message);}}
function progressBox(job){
 const box=node('div',undefined,'job-progress'),p=job.progress||{};
 const known=typeof p.percent==='number'&&Number.isFinite(p.percent);
 const value=known?Math.max(0,Math.min(1,p.percent)):null;
 const label=node('div',undefined,'progress-label');label.append(node('span',p.phase||(job.status==='queued'?'Waiting to start':'Working…')),node('span',known?(job.action==='export'?(value*100).toFixed(1):Math.round(value*100))+'%':'…'));
 const bar=node('progress');bar.max=1;if(known)bar.value=value;bar.setAttribute('aria-label',(job.action==='export'?'Copy':'Backup')+' progress');
 box.append(label,bar);
 if(job.action==='export'&&typeof p.source_percent==='number')box.append(node('small',(p.source_name||'Current device')+' · '+(p.source_percent*100).toFixed(1)+'% · '+bytes(p.bytes_done)+' / '+bytes(p.total_bytes)+(p.estimated?' · estimated':''),'fine'));
 return box;
}
function render(){
 $('#notice').hidden=state.activated;$('#notice').textContent=state.activated?'':state.notice;
 const lastFull=state.last_full_backup;
 $('#last-full').textContent=lastFull?new Date(lastFull*1000).toLocaleString(undefined,{timeZone:state.timezone||'@@site.timezone@@',month:'short',day:'numeric',year:'numeric',hour:'numeric',minute:'2-digit'}):'Not completed yet';
 $('#last-full-detail').textContent=lastFull?'All '+Object.keys(state.generations.latest.sources).length+' sources · '+(state.timezone||'@@site.timezone@@'):'Your first full-lab backup will appear here';
 $('#free').textContent=state.storage.ready?bytes(state.storage.free)+' free':'Drive unavailable';$('#capacity').textContent=state.storage.ready?bytes(state.storage.used)+' used of '+bytes(state.storage.total):'Storage identity check failed';$('#used-bar').style.width=(state.storage.total?100*state.storage.used/state.storage.total:0)+'%';
 const verified=state.devices.filter(d=>d.last_verified).length,online=state.devices.filter(d=>d.online).length;
 const published=Object.values(state.generations?.latest?.sources||{});
 const warnings=published.filter(item=>item.status==='partial'||item.warnings?.length).length;
 $('#recovery-summary').textContent=!state.storage.ready?'Primary backup drive unavailable':
   !published.length?'No published generation yet':
   published.length+' sources published'+(warnings?' · '+warnings+' with coverage notes':'');
 $('#coverage').textContent=verified+' / '+state.devices.length+' backed up';$('#coverage-sub').textContent=online+' sources online · warnings shown per device';$('#schedule').textContent='Backup dispatch · '+(state.activated?'enabled':'paused for review');$('#backup-all').disabled=!state.activated;$('#updated').textContent='Updated '+new Date().toLocaleTimeString();
 const runningJobs=state.jobs.filter(j=>j.status==='running'),running=runningJobs[0],pending=state.generations?.pending,overall=$('#backup-progress');overall.replaceChildren();overall.hidden=!running&&!pending;
 if(pending){const done=Object.keys(pending.sources).length,total=Object.keys(pending.jobs).length;const heading=node('strong',(pending.blocked?'Backup paused · click Back up all to resume · ':'Full-lab backup · ')+done+' / '+total+' sources finished');overall.append(heading,progressBox({action:'backup',progress:{phase:running?.progress?.phase||'Waiting for next device',percent:(done+(typeof running?.progress?.percent==='number'?Math.min(.99,running.progress.percent):0))/total}}));}
 else if(running){overall.append(node('strong',running.action==='export'?'Copying saved backups to external drive':'Backing up '+(state.devices.find(d=>d.id===running.device)?.name||running.device)),progressBox(running));}
 if(runningJobs.length>1){for(const other of runningJobs.slice(1))overall.append(node('strong','Also backing up '+(state.devices.find(d=>d.id===other.device)?.name||other.device)),progressBox(other));}
 const devices=$('#devices');devices.replaceChildren();
 for(const d of state.devices){const card=node('article',undefined,'device');const top=node('div',undefined,'device-top');top.append(node('span',d.kind==='mac'?'⌘':d.kind==='network'?'⌁':'▤','device-icon'),node('span',d.online?(d.kind==='network'?'Records online':'Agent online'):'Agent offline','badge '+(d.online?'online':'offline')));card.append(top,node('h3',d.name),node('p',d.address,'address'),node('p','LAST BACKUP','last-label'),node('div',date(d.last_backup),'last-time'));if(d.last_status!=='never')card.append(node('span',(d.last_status==='partial'&&d.last_data_complete?'Complete with exclusions':d.last_status.replaceAll('_',' ')),'badge '+d.last_status));card.append(node('p',d.coverage,'scope'));
  const activeJob=state.jobs.find(j=>j.device===d.id&&['running','queued'].includes(j.status));if(activeJob)card.append(progressBox(activeJob));
  const actions=node('div',undefined,'actions');const backup=button('Back up',()=>startBackup(d));backup.disabled=!state.activated||!d.online;actions.append(backup);card.append(actions);const coverage=button(d.warnings.length?'Coverage · '+d.warnings.length+' warning'+(d.warnings.length===1?'':'s'):'View coverage',()=>coverageDialog(d),'coverage-button');card.append(coverage);devices.append(card);
 }
 const selected=$('#drive').value;const placeholder=node('option','Select an external drive');placeholder.value='';$('#drive').replaceChildren(placeholder);
 for(const d of state.external_drives){const o=node('option',(d.model||'External drive')+' · '+bytes(d.size)+' · '+d.filesystem+(d.eligible?'':' (unsupported)'));o.value=d.uuid;o.disabled=!d.eligible;$('#drive').append(o);}const preferred=selected||state.preferred_export_uuid;if([...$('#drive').options].some(o=>o.value===preferred))$('#drive').value=preferred;
 const exportJob=state.jobs.find(j=>j.action==='export'),exportActive=!!exportJob&&['running','queued'].includes(exportJob.status);
 const copied=state.jobs.find(j=>j.action==='export'&&['success','partial'].includes(j.status)&&j.finished);
 const days=copied?Math.max(0,Math.floor((Date.now()/1000-copied.finished)/86400)):0;
 $('#copy-age').textContent=copied?(copied.status==='partial'?'Copy with coverage warnings · ':'Last successful copy · ')+date(copied.finished)+' · '+(days?days+(days===1?' day ago':' days ago'):'Within 24 hours'):'No completed copy in recent activity';
 const exportProgress=$('#export-progress');exportProgress.replaceChildren();exportProgress.hidden=false;
 if(exportActive){
  exportProgress.append(node('strong',exportJob.status==='queued'?'External copy queued':'Transferring to external drive'),progressBox(exportJob));
  const fraction=exportJob.progress?.percent,total=Object.keys(state.generations?.latest?.sources||{}).length;
  if(typeof fraction==='number'&&total)exportProgress.append(node('small',(exportJob.progress.sources_done??Math.floor(fraction*total))+' / '+total+' sources copied','fine'));
 }else if(exportJob){exportProgress.append(node('strong','Last copy · '+exportJob.status),node('small',date(exportJob.finished||exportJob.created),'fine'));if(exportJob.result?.error)exportProgress.append(node('p',exportJob.result.error,'warning'));}
 else exportProgress.append(node('strong','Ready to copy'));
 $('#export').disabled=exportActive||!state.activated||!state.external_drives.some(d=>d.eligible);$('#drive-note').hidden=state.external_drives.some(d=>d.eligible);$('#drive-note').textContent='Connect the external backup drive.';
 const activity=$('#activity');activity.replaceChildren();if(!state.jobs.length)activity.append(node('div','No backups have run yet. Your first recovery point will appear here.','activity-empty'));
 for(const j of state.jobs.slice(0,14)){const d=state.devices.find(d=>d.id===j.device);const row=node('div',undefined,'activity-row'),left=node('div');left.append(node('strong',(d?.name||j.device)+' · '+j.action));let detail=j.progress.phase||date(j.finished||j.created);if(j.progress.bytes_done)detail+=' · '+bytes(j.progress.bytes_done);if(j.result.error)detail=j.result.error;if(j.result.destination)detail='Restored to '+j.result.destination;if(j.result.warnings?.length)detail+=' · '+j.result.warnings.length+' coverage warnings';left.append(node('p',detail));if(['running','queued'].includes(j.status))left.append(progressBox(j));row.append(left,node('span',j.status==='partial'&&j.result.data_complete?'Complete with exclusions':j.status,'badge '+j.status));row.onclick=()=>jobDialog(j,d);activity.append(row);}
}
async function startBackup(d){try{await api('backup',{device:d.id});toast(d.name+' queued');await refresh();}catch(e){toast(e.message);}}
function coverageDialog(d){const body=modal(d.name+' coverage');body.append(node('p',d.coverage));for(const warning of d.warnings)body.append(node('p',warning,'warning'));const source=d.sources.find(s=>s.id===d.id);if(source){body.append(node('h3','Included source roots'));for(const p of source.roots)body.append(node('div',p,'path'));}body.append(node('p','Last verified backup of selected scope: '+date(d.last_verified)));body.append(node('p','Operating systems are reinstalled using the recovery guide. Data and configuration restore into a recovery folder before you apply them.'));}
function jobDialog(j,d){const body=modal((d?.name||j.device)+' · '+j.action);body.append(node('p','Status: '+(j.status==='partial'&&j.result.data_complete?'Complete with exclusions':j.status)),node('p','Started: '+date(j.started)),node('p','Finished: '+date(j.finished)));for(const warning of j.result.warnings||[])body.append(node('p',warning,'warning'));if(j.result.error)body.append(node('p',j.result.error,'warning'));if(j.result.destination)body.append(node('div',j.result.destination,'path'));if(j.result.message)body.append(node('p',j.result.message));if(j.result.snapshot)body.append(node('div','Snapshot '+j.result.snapshot,'path'));}
$('#login-form').onsubmit=async e=>{e.preventDefault();try{await api('login',{code:$('#code').value});$('#code').value='';$('#login').hidden=true;$('#dashboard').hidden=false;$('#lock').hidden=false;await refresh();timer=setInterval(refresh,8000);}catch(error){$('#login-error').textContent=error.message;}};
$('#lock').onclick=async()=>{await api('logout',{});showLogin();};$('#close').onclick=()=>$('#modal').close();$('#modal').onclick=e=>{if(e.target===$('#modal'))$('#modal').close();};
$('#backup-all').onclick=async()=>{try{await api('backup-all',{});toast('Backup queued; up to two devices run at once');await refresh();}catch(e){toast(e.message);}};
$('#export').onclick=async()=>{const uuid=$('#drive').value;if(!uuid){toast('Select an external backup drive');return;}if(!window.confirm('Copy backup files to the external drive?'))return;try{await api('export',{uuid});toast('External export queued');await refresh();}catch(e){toast(e.message);}};
$('#kit').onclick=()=>{if(!window.confirm('This private recovery kit contains backup unlock passwords. Save it somewhere secure and independent of the lab. Download it?'))return;const a=node('a');a.href='./api/recovery-kit';a.download='homelab-recovery-kit.zip';document.body.append(a);a.click();a.remove();};
(async()=>{try{const session=await api('session');if(!session.authenticated){showLogin();return;}$('#dashboard').hidden=false;$('#lock').hidden=false;await refresh();timer=setInterval(refresh,8000);}catch(e){showLogin();$('#login-error').textContent=e.message;}})();
