'use strict';
const APP_BASE=location.pathname.startsWith('/command/magnet/')?'/command/magnet':location.pathname.startsWith('/magnet/')?'/magnet':'';
const $ = (id) => document.getElementById(id);
let unlocked = false;
let pendingRemoval = null;
async function api(path, data) {
  const response = await fetch(APP_BASE+path, {credentials:'same-origin', ...(data === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)})});
  const result = await response.json();
  if (response.status === 401 && path !== '/api/login') showApp(false);
  if (!response.ok) throw new Error(result.error || 'Something went wrong. Please try again.');
  return result;
}
function message(id, text, error = false) { $(id).textContent = text; $(id).classList.toggle('error', error); }
function showApp(value) { unlocked = value; $('lock').hidden = !value; document.body.classList.toggle('unlocked',value); if (!value) pendingRemoval=null; $('login').hidden = value; $('app').hidden = !value; if(value){loadStorage();loadLibrary();} }
function size(n) { if (!n) return '0 B'; const units=['B','KB','MB','GB','TB']; const i=Math.min(4,Math.floor(Math.log(n)/Math.log(1000))); return (n/1000**i).toFixed(i>1?1:0)+' '+units[i]; }
function status(row) {
  if (row.state === 'error' || row.state === 'missingFiles') return 'Needs attention in qBittorrent';
  if (row.progress >= 1) return 'Downloaded · Plex scan requested';
  if (/meta/i.test(row.state)) return 'Finding download details';
  if (/stalled/i.test(row.state)) return 'Waiting for peers';
  if (/paused|stopped/i.test(row.state)) return 'Paused';
  if (/check/i.test(row.state)) return 'Checking files';
  if (/queued/i.test(row.state)) return 'Queued';
  return row.dlspeed ? size(row.dlspeed)+'/s' : 'Connecting to peers';
}
async function refresh() {
  if (!unlocked || pendingRemoval) return;
  try {
    const data = await api('/api/downloads');
    if (pendingRemoval) return;
    $('queue-count').textContent = data.downloads.length;
    const summary=data.summary;
    $('queue-summary').textContent=summary.total ? summary.downloading+' downloading · '+summary.queued+' queued · '+size(summary.download_speed)+'/s' : '';
    if (!data.downloads.length) {
      $('queue').innerHTML='<div class="empty"><span class="empty-icon" aria-hidden="true">↓</span><p>A little quiet here.</p><span>Your next download will appear here.</span></div>';
    } else {
      const fragment=document.createDocumentFragment();
      for (const row of data.downloads) {
        const item=document.createElement('article'); item.className='queue-item';
        const title=document.createElement('h3'); title.textContent=row.name;
        const meta=document.createElement('div'); meta.className='queue-meta';
        const state=document.createElement('span'); state.textContent=status(row);
        const progress=document.createElement('span'); const pct=Math.max(0,Math.min(100,Math.round(row.progress*100))); progress.textContent=pct+'%';
        meta.append(state,progress);
        const track=document.createElement('div'); track.className='progress-track'; track.setAttribute('role','progressbar'); track.setAttribute('aria-label',row.name); track.setAttribute('aria-valuenow',pct); track.setAttribute('aria-valuemin','0'); track.setAttribute('aria-valuemax','100');
        const fill=document.createElement('div'); fill.className='progress-fill'; fill.style.width=pct+'%'; track.append(fill);
        const actions=document.createElement('div'); actions.className='queue-actions';
        const remove=document.createElement('button'); remove.type='button'; remove.className='remove-button'; remove.textContent='Remove'; remove.setAttribute('aria-label','Remove '+row.name+' from queue');
        remove.addEventListener('click',()=>{
          if (pendingRemoval) return;
          pendingRemoval=row.hash;
          const confirmation=document.createElement('div'); confirmation.className='remove-confirmation';
          const explanation=document.createElement('p'); explanation.textContent='Remove from the queue? Downloaded files will be kept.';
          const buttons=document.createElement('div'); buttons.className='confirm-buttons';
          const keep=document.createElement('button'); keep.type='button'; keep.className='keep-button'; keep.textContent='Keep in queue';
          const confirm=document.createElement('button'); confirm.type='button'; confirm.className='remove-button'; confirm.textContent='Remove from queue';
          keep.addEventListener('click',()=>{pendingRemoval=null; confirmation.remove();remove.hidden=false;remove.focus();refresh();});
          confirm.addEventListener('click',async()=>{
            keep.disabled=true;confirm.disabled=true;confirm.textContent='Removing…';
            try{await api('/api/downloads/remove',{hash:row.hash});pendingRemoval=null;item.remove();await refresh();}
            catch(error){pendingRemoval=null;keep.disabled=false;confirm.disabled=false;confirm.textContent='Remove from queue';message('queue-error',error.message,true);}
          });
          buttons.append(keep,confirm);confirmation.append(explanation,buttons);item.append(confirmation);remove.hidden=true;keep.focus();
        });
        actions.append(remove);item.append(title,meta,track,actions); fragment.append(item);
      }
      $('queue').replaceChildren(fragment);
    }
    message('queue-error','');
  } catch (error) {message('queue-error', error.message, true);}
}
$('login-form').addEventListener('submit',async event => {
  event.preventDefault(); $('unlock').disabled=true; message('login-error','');
  try {await api('/api/login',{code:$('code').value.trim()}); $('code').value=''; showApp(true); await refresh();}
  catch(error){message('login-error',error.message,true);}
  finally{$('unlock').disabled=false;}
});
$('magnet').addEventListener('input',()=>{$('link-count').textContent=String($('magnet').value.split(/\r?\n/).filter(v=>v.trim()).length||1).padStart(2,'0')+' / 10';});
$('magnet-form').addEventListener('submit',async event => {
  event.preventDefault();
  const links=$('magnet').value.split(/\r?\n/).map(v=>v.trim()).filter(Boolean);
  if (!links.length || links.length>10 || links.some(v=>!/^magnet:\?/i.test(v))) return message('message','Paste a magnet link, one per line (up to 10).',true);
  $('submit').disabled=true; $('submit').textContent='Sending…'; message('message','');
  try {
    const category=document.querySelector('input[name="category"]:checked').value;
    const result=await api('/api/magnets',{links,category});
    $('magnet').value=''; $('link-count').textContent='01 / 10';
    message('message',result.count===1?'Link sent. Watch your queue below.':result.count+' links sent. Watch your queue below.');
    await refresh();
  }catch(error){message('message',error.message,true);}
  finally{$('submit').disabled=false; $('submit').innerHTML='Send to library <span aria-hidden="true">↗</span>';}
});
$('refresh').addEventListener('click',refresh);
$('lock').addEventListener('click',async()=>{try{await api('/api/logout',{}); showApp(false);}catch(error){message('queue-error',error.message,true);}});
api('/api/session').then(data=>{showApp(data.authenticated);if(data.authenticated)refresh();}).catch(()=>{showApp(false);message('login-error','Unable to connect. Check your home Wi-Fi and try again.',true);});
setInterval(()=>{if(!document.hidden)refresh();},5000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});

let libraryName='@@library.collection@@';
let libraryPath='';
let libraryOffset=0;
let libraryPageSize=100;
let libraryRequest=0;
async function loadStorage() {
  if(!unlocked) return;
  try{
    const data=await api('/api/storage');
    $('storage-free').textContent=size(data.free)+' free';
    $('storage-total').textContent='of '+size(data.total)+' total';
    $('storage-used').textContent=size(data.used)+' used';
    $('storage-percent').textContent=data.used_percent+'% used';
    $('storage-fill').style.width=Math.min(100,data.used_percent)+'%';
    $('storage-track').setAttribute('aria-valuenow',data.used_percent);
    message('storage-error','');
  }catch(error){$('storage-free').textContent='Storage unavailable';$('storage-total').textContent='';$('storage-percent').textContent='';message('storage-error',error.message,true);}
}
function folderButton(label,path){
  const button=document.createElement('button');button.type='button';button.className='breadcrumb-button';button.textContent=label;
  button.addEventListener('click',()=>{libraryPath=path;libraryOffset=0;$('library-search').value='';loadLibrary();});return button;
}
async function loadLibrary(){
  if(!unlocked)return;
  const request=++libraryRequest;
  $('library-list').setAttribute('aria-busy','true');
  message('library-error','');
  try{
    const params=new URLSearchParams({library:libraryName,path:libraryPath,offset:String(libraryOffset),search:$('library-search').value.trim()});
    const data=await api('/api/library?'+params);
    if(request!==libraryRequest||!unlocked)return;
    libraryPageSize=data.page_size;
    document.querySelectorAll('[data-library]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.library===data.library)));
    const crumbs=document.createDocumentFragment();crumbs.append(folderButton(data.library,''));
    let partial='';
    for(const part of data.path.split('/').filter(Boolean)){
      partial+=(partial?'/':'')+part;const separator=document.createElement('span');separator.textContent='/';separator.setAttribute('aria-hidden','true');crumbs.append(separator,folderButton(part,partial));
    }
    $('library-breadcrumbs').replaceChildren(crumbs);
    const fragment=document.createDocumentFragment();
    for(const entry of data.entries){
      const row=document.createElement(entry.directory?'button':'div');row.className='library-entry';
      if(entry.directory){row.type='button';row.addEventListener('click',()=>{libraryPath=(data.path?data.path+'/':'')+entry.name;libraryOffset=0;$('library-search').value='';loadLibrary();});}
      const icon=document.createElement('span');icon.className='file-icon';icon.textContent=entry.directory?'▱':'▤';icon.setAttribute('aria-hidden','true');
      const copy=document.createElement('div');copy.className='file-copy';
      const name=document.createElement('strong');name.textContent=entry.name;
      const info=document.createElement('span');const modified=new Date(entry.modified*1000).toLocaleDateString(undefined,{year:'numeric',month:'short',day:'numeric'});info.textContent=(entry.directory?'Folder':size(entry.size))+' · '+modified;
      copy.append(name,info);row.append(icon,copy);
      if(entry.directory){const arrow=document.createElement('span');arrow.className='folder-arrow';arrow.textContent='›';row.append(arrow);row.setAttribute('aria-label','Open folder '+entry.name);}
      fragment.append(row);
    }
    if(!data.entries.length){const empty=document.createElement('p');empty.className='library-empty';empty.textContent=$('library-search').value.trim()?'No matching items in this folder.':'No completed files in this folder yet.';fragment.append(empty);}
    $('library-list').replaceChildren(fragment);
    $('library-count').textContent=data.total?(data.offset+1)+'–'+(data.offset+data.entries.length)+' of '+data.total+' items':'0 items';
    $('library-prev').disabled=data.offset===0;$('library-next').disabled=data.offset+data.page_size>=data.total;
  }catch(error){if(request===libraryRequest){$('library-list').replaceChildren();$('library-count').textContent='';$('library-prev').disabled=true;$('library-next').disabled=true;message('library-error',error.message,true);}}
  finally{if(request===libraryRequest)$('library-list').setAttribute('aria-busy','false');}
}
document.querySelectorAll('[data-library]').forEach(button=>button.addEventListener('click',()=>{libraryName=button.dataset.library;libraryPath='';libraryOffset=0;$('library-search').value='';loadLibrary();}));
$('library-refresh').addEventListener('click',()=>{loadLibrary();loadStorage();});
$('library-search-form').addEventListener('submit',event=>{event.preventDefault();libraryOffset=0;loadLibrary();});
$('library-search').addEventListener('search',()=>{libraryOffset=0;loadLibrary();});
$('library-prev').addEventListener('click',()=>{libraryOffset=Math.max(0,libraryOffset-libraryPageSize);loadLibrary();});
$('library-next').addEventListener('click',()=>{libraryOffset+=libraryPageSize;loadLibrary();});
setInterval(()=>{if(!document.hidden)loadStorage();},30000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)loadStorage();});
