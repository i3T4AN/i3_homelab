'use strict';
const $ = s => document.querySelector(s);
const el = (tag, cls='', text='') => {
  const node = document.createElement(tag);
  node.className = cls;
  node.textContent = text;
  return node;
};
const click = (name, fn, cls='') => {
  const b = el('button',cls,name);
  b.onclick = fn;
  return b;
};
const copy = value => JSON.parse(JSON.stringify(value));
const definitions = {
  service:['⌂','Lab services','Plex, TV, qBittorrent, backups, Pi-hole, guests, downloads, saved pages and incidents',{action:'Backup publication',argument:'-',as:'service'}],
  approve:['✓','Request approval','Wait for Approve or Deny in Telegram',{text:'Continue with these actions?'}],
  transform:['ƒ','Transform','Math, percentages, get dictionary, JSON, filter, sort, count, split, join, replace, dates, units, random',{operation:'add',source:'1',argument:'2',as:'result'}],
  logic:['&','Logic','Combine boolean fields with AND, OR, NOT',{operator:'AND',fields:'a,b',as:'condition'}],
  switch:['⑂','Switch / Case','Map a field to a new value',{field:'pi.state',cases:'{"online":"Ready"}',fallback:'Check',as:'result'}],
  parallel:['⇉','Parallel reads','Ask LAPI for up to three results at once',{queries:'pi status, lab health',as:'readings'}],
  counter:['#','Counter','Increment, decrement or reset',{key:'count',operation:'increment',amount:'1',as:'count'}],
  connection:['↗','Connections','Ping, check website, HTTPS GET or POST, read, write, download',{operation:'Ping',target:'pi',body:'-',as:'response'}],
  workflow:['▷','Manage automation','Enable, disable or read a recent result',{target:'',operation:'latest',as:'job'}],
  report:['◎','Read lab report','Use a check summary and flag in a workflow',{name:'Storage watchdog',as:'report'}],
  until:['↻','Repeat until','Check a condition after each iteration',{count:'3',as:'index',field:'index',compare:'=',value:'2'}],
  call:['ƒ','Call function','Pass input to a manual workflow and get a result',{target:'',text:'Hello',as:'output'}],
  return:['↵','Return result','End with a value',{text:'{{input}}'}],
  stop:['■','Stop automation','End this run with a message',{text:'Stopped here'}],
  comment:['✎','Comment','Document a section',{text:'Notes'}],
  send:['⇥','Send command','Run a diagnostic on a device',{target:'pi',command:'hostname',as:'output'}],
  query:['↗','Ask LAPI','Read a device or service',{target:'pi',op:'status',as:'pi'}],
  changed:['∆','On change','Compare with the last run',{field:'pi.state'}],
  if:['⑂','Only if','Stop if the check fails',{field:'pi.state',compare:'=',value:'online'}],
  note:['✎','Log a note','Write to run history',{text:'Pi is {{pi.state}}'}],
  notify:['✉','Send Telegram message','Message your paired private chat',{text:'Lab alert at {{now}}'}],
  search:['⌕','i3nternet Search','Search the offline archive',{query:'Python list comprehension',source:'docs',as:'search'}],
  health_summary:['≡','Summarize lab health','Group device statuses for a report',{field:'lab',as:'summary'}],
  monitor:['◉','Monitor and notify','Message you in Telegram on faults and recoveries',{check:'backup'}],
  set:['≔','Set variable','Name a value for later',{as:'message',text:'Checked at {{now}}'}],
  wait:['◷','Wait','Pause up to five minutes',{seconds:'10'}],
  command:['›_','Custom command','LAPI pipeline or local tool',{text:'lapi backup jobs',as:'jobs'}],
  backup:['⇧','Full lab backup','Queue all sources in Backups',{}],
  restart:['⟳','Restart service','Restart a service after Telegram approval',{target:'tv'}],
  if_else:['⑂','If / Else','Take one of two paths',{field:'pi.state',compare:'=',value:'online'}],
  else:['↳','Otherwise','Runs when the condition is false',{}],
  end_if:['↳','End If','Continue after either path',{}],
  check:['◎','Lab check','Inspect lab health or recover failed services',{name:'Storage watchdog'}],
  launch:['▶','Run automation','Start a saved manual workflow',{target:''}],
  remember:['↓','Remember','Persist a value between runs',{key:'last',text:'{{now}}'}],
  recall:['↑','Recall','Read a saved value',{key:'last',fallback:'First run',as:'previous'}],
  retry:['⟳','Retry','Place before Ask LAPI',{attempts:'3'}],
  repeat:['↻','Repeat','Repeat read blocks a fixed number of times',{count:'3',as:'index'}],
  for_each:['↻','For Each','Run blocks for each item in a list',{field:'search.items',as:'item'}],
  end_for:['↳','End loop','Continue after the list',{}],
  wait_until:['◴','Wait Until','Recheck until true or time runs out',{field:'pi.state',compare:'=',value:'online',seconds:'60',as:'ready'}],
  cooldown:['◶','Cooldown','Skip repeats for the same key',{key:'alert:pi',seconds:'900'}],
  backup_device:['⇧','Back Up One Device','Request a snapshot of one source',{target:'media',as:'backup_job'}],
  plex_scan:['▷','Plex: Scan Library','Request a scan and optionally check for one item in Plex',{library:'@@library.films@@',as:'scan'}],
  qbit_queue:['↓','qBittorrent: Read Queue','Read progress, speed and ETA',{category:'all',state:'all',as:'queue'}],
  pihole_resolve:['⌘','Pi-hole: Resolve Name','Look up a DNS record',{hostname:'pi.hole',record:'A',as:'dns'}],
  disk_smart:['◉','Disk: Read SMART','Read health counters without starting a test',{drive:'/dev/nvme0n1',as:'smart'}],
  restic_find:['⌕','Restic: Find File in Snapshot','Check for a file without restoring it',{source:'media',snapshot:'latest',path:'/etc/hostname',as:'file'}]
};
const block = (type, extra={}) => ({type,...definitions[type][3],...extra});
const recipes = [
  ['Morning lab check','Daily at 8 AM','0 8 * * *',[block('query',{target:'lab',op:'health',as:'lab'}),block('note',{text:'Pi · {{lab.pi.state}}    Media · {{lab.media.state}}    Backup · {{lab.backup.state}}'})]],
  ['Pi offline','Every 15 minutes','*/15 * * * *',[block('query'),block('if',{value:'offline'}),block('note',{text:'Pi offline at {{now}}'})]],
  ['Backup review','Mondays at 9 AM','0 9 * * 1',[block('command'),block('note',{text:'Latest job · {{jobs.0.device}} / {{jobs.0.state}}'})]]
];
const groupEnds={until:'end_for',repeat:'end_for',if_else:'end_if',for_each:'end_for'};
const markers=new Set(['else','end_if','end_for']);
const magnetCatalogPath='/var/lib/magnet-drop/magnet-catalog.sqlite3';
const loopUnsafe=new Set(['service','approve','until','counter','workflow','report','call','return','stop','connection','repeat','launch','check','inbox','remember','retry','wait','wait_until','cooldown','notify','restart','backup','backup_device','plex_scan','send','command','monitor','changed','for_each']);
const compares=['=','!=','>','>=','<','<=','contains','exists','missing','is null','is not null'];
const noRhs=new Set(['exists','missing','is null','is not null']);
const typedValues=['auto','text','json'];
const mathOps=new Set(['add','subtract','multiply','divide','percent']);
const noArgOps=new Set(['json','count','random']);
const functionsAllowed=new Set(['transform','logic','switch','parallel','comment','query','if','if_else','else','end_if','for_each','repeat','until','end_for','set','note','return','recall','report','search']);
const labDefaults={
  libraries:['@@library.films@@','@@library.series@@','@@library.collection@@','@@library.extra_films@@','@@library.extra_series@@'],
  sources:['media','proxmox','mac','linux','workstation','pi','gateway','backup','sentinal','lapi','network'],
  queue_states:['all','downloading','completed','paused','active','stalled','error'],
  dns_records:['A','AAAA','CNAME','MX','TXT','NS','PTR','SRV']
};
function labLists(key){
  const values=catalog.lab_options?.[key];
  return Array.isArray(values)&&values.length?values:labDefaults[key]||[];
}
const riskyTypes=['approve','workflow','connection','check','launch','restart','command','send','backup','notify','monitor','backup_device','plex_scan'];
const riskyLabel=s=>s.type==='approve'?'request approval in Telegram':
  s.type==='connection'?s.operation+' '+s.target:
  s.type==='workflow'?s.operation+' '+(flows.find(f=>f.id===s.target)?.name||'workflow'):
  s.type==='notify'?'send a Telegram message':
  s.type==='monitor'?'check '+s.check+' and notify on changes':s.type==='check'?s.name:s.type==='launch'?'start '+(flows.find(f=>s.target.startsWith(f.id))?.name||'child workflow'):s.type==='backup_device'?'back up '+s.target:
  s.type==='plex_scan'?'scan Plex library '+s.library:
  s.text || s.type+' '+(s.target||'')+' '+(s.command||'');
let catalog, flows=[], flow, ref={}, original, undo=[], dragging, toastTimer, tracking, poll, addAt;
const changed = () => JSON.stringify(flow)!==original;
const abandon = () => !changed() || confirm('Discard unsaved edits?');
function toast(message){
  $('#toast').textContent=message;
  $('#toast').hidden=false;
  clearTimeout(toastTimer);
  toastTimer=setTimeout(()=>$('#toast').hidden=true,4200);
}
function locked(){
  clearTimeout(poll);
  clearTimeout(draftTimer);
  $('#studio').hidden=true;
  $('#login').hidden=false;
  clearTimeout(outputTimer);
  clearTimeout(jobTimer); $('#sender').close(); $('#choose').close();
}
async function api(op, fields={}){
  const response=await fetch('api',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({op,...fields})});
  if(response.status===401) locked();
  const result=await response.json();
  if(!response.ok) throw Error(result.error || 'Request failed');
  return result;
}
function page(name){
  clearTimeout(outputTimer);
  clearTimeout(jobTimer);
  $('main').hidden=name!=='editor';
  $('#home').hidden=name!=='home';
  $('#jobs').hidden=name!=='jobs';
  if(name==='jobs') jobs();
  if(name==='home') loadHome();
  $('main').dataset.page=name;
  document.querySelectorAll('#tabs button').forEach(b=>b.classList.toggle('active',b.dataset.page===name));
}
document.querySelectorAll('#tabs button').forEach(b=>b.onclick=()=>page(b.dataset.page));
function status(){
  $('#redo').disabled=!redo.length;
  scheduleDraft();
  $('#state').textContent=changed()?'Unsaved':!ref.id?'Draft':flow.enabled?'Scheduled':flow.cron||flow.options?.watch||flow.options?.extra?'Paused':'Manual';
  $('#undo').disabled=!undo.length;
  $('#remove').hidden=!ref.id;
  $('#run').disabled=!ref.id || changed();
  $('#save').disabled=!!ref.id && !changed();
  builderDiagnostics();
}
function remember(){
  redo=[];
  undo.push(copy(flow));
  if(undo.length>40) undo.shift();
}
function select(data, saved=false){
  const {id,rev,...body}=copy(data);
  flow=body; ref=id?{id,rev}:{};
  original=saved || !flow.steps.length ? JSON.stringify(body) : '';
  redo=[]; folded.clear();inspectData={};$('#debug-tools').hidden=true;
  undo=[]; tracking=null; clearTimeout(poll);
  $('#result').hidden=true;
  $('#canvas').scrollTop=0;
  page('editor'); render(); library();
}
const blank=()=>select({name:'Untitled automation',cron:'',enabled:false,steps:[]});
function automaticSection(item){
  const types=item.steps.map(s=>s.type);
  const groups={
    'Backup & recovery':['backup','offsite','Backup verification','Backup capacity forecast'],
    'Hardware & storage':['thermal','mounts','Temperature watchdog','Storage watchdog'],
    'Network & security':['command','pihole','sentinal','warp','Device offline'],
    'Maintenance':['Certificate expiration','Deployment drift','Update inventory','Offline library refresh','Service recovery'],
    'Media & downloads':['plex']
  };
  if(item.steps.length===1 && ['monitor','check'].includes(types[0])){
    const block=item.steps[0];
    const group=Object.keys(groups).find(key=>groups[key].includes(block.check||block.name));
    if(group)return group;
  }
  if(types.includes('backup') || types.includes('backup_device')) return 'Backup & recovery';
  if(types.includes('monitor')) return 'Monitors';
  if(types.includes('check') || types.includes('health_summary')) return 'Lab checks';
  return 'General';
}
const sectionName=item=>item.options?.folder?.trim() || automaticSection(item);
function sectionPicker(){
  const picker=$('#destination'), current=flow.options?.folder?.trim() || '';
  const names=new Set(flows.map(sectionName));
  if(current) names.add(current);
  picker.replaceChildren(new Option('Automatic · '+automaticSection(flow),''),
    ...[...names].sort().map(name=>new Option(name,name)),new Option('＋ New section…',''));
  picker.value=current;
  picker.onchange=()=>{
    let name=picker.value;
    if(picker.selectedIndex===picker.length-1){
      name=prompt('New section name')?.trim();
      if(!name || name.length>80){
        if(name) toast('Use 80 characters or fewer.');
        picker.value=current;
        return;
      }
      name=[...names].find(n=>n.toLowerCase()===name.toLowerCase()) || name;
    }
    if(name!==current) change(()=>{
      if(name) (flow.options??={}).folder=name;
      else delete flow.options.folder;
    });
    else picker.value=current;
  };
}
function sectionList(list){
  const prior=new Map([...list.querySelectorAll(':scope > details')].map(g=>[g.dataset.name,g.beforeFilter??g.open]));
  const groups=new Map();
  for(const item of flows){
    const name=sectionName(item);
    if(!groups.has(name)) groups.set(name,[]);
    groups.get(name).push(item);
  }
  list.replaceChildren();
  const sections=new Map();
  for(const name of [...groups.keys()].sort((a,b)=>a.localeCompare(b))){
    const members=groups.get(name), group=el('details','block-section flow-section');
    group.dataset.name=name;
    group.open=(prior.get(name)??groups.size===1) || (list.id==='saved' && members.some(f=>f.id===ref.id));
    group.append(el('summary','',name+' · '+members.length));
    list.append(group);
    sections.set(name,group);
  }
  return sections;
}
function library(){
  $('#count').textContent=flows.length;
  const sections=sectionList($('#saved'));
  if(!flows.length) $('#saved').append(el('p','','Save your first stack here.'));
  for(const item of flows){
    const b=click('',()=>{if(abandon()) select(item,true)},'saved'+(ref.id===item.id?' active':''));
    const title=el('span','',item.name);
    title.append(el('small','',(item.enabled?item.cron:item.cron?'Paused':'Manual')+' · '+item.steps.length+' blocks'));
    b.append(el('i','dot'+(item.enabled?' on':'')),title);
    sections.get(sectionName(item)).append(b);
  }
}
function change(fn){
  remember(); folded.clear(); fn(); render();
}
function topology(steps){
  const lanes=[[]], groups=[], rows=[];
  for(const [i,{type}] of steps.entries()){
    const lane=lanes.at(-1);
    if(type==='else' && groups.at(-1)?.type==='if_else'){
      rows.push({depth:groups.length-1,lane:null,opener:groups.at(-1).i});
      groups.at(-1).otherwise=i;
      lanes[lanes.length-1]=[];
    }else if(groups.at(-1) && type===groupEnds[groups.at(-1).type]){
      const group=groups.pop();lanes.pop();
      rows[group.i].end=i;
      if(group.otherwise!==undefined)rows[group.otherwise].end=i;
      rows.push({depth:groups.length,lane:null,opener:group.i,otherwise:group.otherwise});
    }else{
      const movable=!markers.has(type);
      rows.push({depth:groups.length,lane:movable?lane:null,end:i});
      if(movable) lane.push(i);
      if(groupEnds[type]){groups.push({i,type});lanes.push([])}
    }
  }
  return rows;
}
function builderDiagnostics(error=''){
  if(!flow)return;
  const steps=flow.steps, problems=[];
  const wait=steps.reduce((sum,s)=>sum+
    (['wait','wait_until'].includes(s.type)?(Number(s.seconds)||0):s.action==='Wait for backup'?backupWaitBudget(s.argument):s.type==='plex_scan'&&String(s.expected_hash||'').trim()?(Number(s.verify_seconds)||30):0),0);
  const budget=$('#builder-budget');
  if(budget)budget.textContent=steps.length+' / 24 steps · '+wait+' / 300 s total wait budget';
  if(wait>300)problems.push([null,'Total wait exceeds five minutes.']);
  const watch=flow.options?.watch;
  if(watch&&watcherTargets[watch]&&!['Sunrise','Sunset'].includes(watch)&&!flow.options?.target)
    problems.push([null,'Choose a target for '+watch+'.']);
  if(steps.filter(s=>['call','launch'].includes(s.type)).length>1)problems.push([null,'Use only one Call function or Run automation block.']);
  const writes=steps.filter(s=>s.type==='notify').length;
  if(writes>4)problems.push([null,'Use at most four Telegram messages.']);
  for(const [i,s] of steps.entries()){
    if(s.disabled)continue;
    if((s.type==='retry' && (steps[i+1]?.type!=='query'||steps[i+1]?.disabled)))problems.push([i,'Put Retry immediately before an enabled Ask LAPI.']);
    if((s.type==='call'||s.type==='launch')&&(!s.target||!childFlows(s.type).some(f=>s.target===f.id+':'+f.rev)))
      problems.push([i,'Select an eligible saved workflow revision.']);
    if(s.type==='workflow'&&(!s.target||!manageable(s.operation).some(f=>f.id===s.target)))problems.push([i,'Choose a workflow available for this operation.']);
    if(s.type==='switch'){
      try{const cases=JSON.parse(s.cases);if(!cases||typeof cases!=='object'||Array.isArray(cases))throw Error();}
      catch{problems.push([i,'Switch cases must be a JSON object.']);}
    }
    if(s.type==='logic'&&s.operator==='NOT'&&String(s.fields||'').split(',').length!==1)problems.push([i,'NOT needs exactly one boolean path.']);
    if(s.type==='wait_until' && !steps.slice(0,i).some(x=>!x.disabled&&x.as===String(s.field||'').split('.')[0]&&
      (['query','search','parallel','report','qbit_queue','pihole_resolve','disk_smart','restic_find'].includes(x.type)||(x.type==='service'&&!['Wait for backup','Verify Magnet restore'].includes(x.action)&&(
        catalog.service_options?.[x.action]?.readonly===true || (catalog.service_options?.[x.action]&&!/^Pause|^Resume|limit$|^Refresh|guest$|^Acknowledge/.test(x.action))))||
        (x.type==='connection'&&['Read','Ping','GET','Check website'].includes(x.operation))||(x.type==='command'&&!/^\s*local\s/.test(x.text)))))
      problems.push([i,'Choose a named read block above Wait Until.']);
  }
  const panel=$('#builder-errors');
  if(error)problems.unshift([null,error]);
  panel.hidden=!problems.length;
  panel.replaceChildren(...problems.map(([i,message])=>i===null?el('small','',message):click('Block '+(i+1)+' · '+message,()=>seek(i))));
}
function backupWaitBudget(argument){
  if(String(argument).includes('{{'))return 300;
  try{const value=JSON.parse(argument);return Number(value?.timeout_seconds)||300;}catch{return 300;}
}
function childFlows(type){
  return flows.filter(f=>!f.cron&&!f.enabled&&!f.options?.watch&&!f.options?.extra&&f.id!==ref.id&&(type==='launch'?!f.steps.some(b=>b.type==='launch'):
    f.steps.some(b=>b.type==='return'&&!b.disabled)&&f.steps.every(b=>functionsAllowed.has(b.type))));
}
function manageable(op){
  return flows.filter(f=>f.id!==ref.id&&(op==='latest'||f.cron||f.options?.watch||f.options?.extra));
}
function seek(index){
  const canvas=$('#canvas'), bounds=canvas.getBoundingClientRect();
  const item=document.querySelectorAll('#blocks .block')[index];
  if(!item) return;
  const rect=item.getBoundingClientRect();
  canvas.scrollTop+=Math.min(0,rect.top-bounds.top) || Math.max(0,rect.bottom-bounds.bottom);
}
function structureError(steps){
  const open=[];
  if(steps.length>24) return 'Use up to 24 blocks, including group markers.';
  for(const {type} of steps){
    if((open.includes('for_each')||open.includes('repeat')||open.includes('until')) && loopUnsafe.has(type))
      return 'For Each only repeats read and transform blocks.';
    if(groupEnds[type]){
      if(open.length===4) return 'Nest at most four control blocks.';
      open.push(type);
    }
    if(type==='end_if'||type==='end_for') open.pop();
  }
  return '';
}
function nextLoopVar(){
  const taken=new Set(flow.steps.flatMap(s=>s.as?[s.as,s.as.replace(/_results$/,'')]:[]));
  for(let i=1;i<25;i++){
    const name=i===1?'item':'item'+i;
    if(!taken.has(name)) return name;
  }
  return 'loop_item';
}
function insert(value, index=flow.steps.length){
  const steps=[...flow.steps];
  if(typeof value==='number'){
    const row=topology(steps)[value];
    if(!row?.lane || (index>=value && index<=row.end+1)) return;
    const length=row.end-value+1, moved=steps.splice(value,length);
    if(index>value) index-=length;
    steps.splice(index,0,...moved);
  } else {
    if(!definitions[value] || markers.has(value)) return;
    const items=[block(value)];
    if(value==='if_else') items.push(block('else'),block('end_if'));
    if(value==='for_each'||value==='repeat'||value==='until'){
      items[0].as=nextLoopVar();
      if(value==='until')items[0].field=items[0].as;
      items.push(block('end_for'));
    }
    steps.splice(index,0,...items);
  }
  const error=structureError(steps);
  if(error){toast(error);return}
  change(()=>flow.steps=steps);
  page('editor');
  seek(index);
}
function chooseAt(index=flow.steps.length){
  addAt=index;
  $('#block-search').value='';
  filterChoices();
  $('#choose').showModal();
}
$('#palette-search').oninput=()=>filterChoices('choices');
function filterChoices(target='picker'){
  if(typeof target!=='string') target='picker';
  const q=$(target==='picker'?'#block-search':'#palette-search').value.trim().toLowerCase();
  let count=0;
  for(const node of document.querySelectorAll('#'+target+' .choice')){
    node.hidden=!!q && !node.textContent.toLowerCase().includes(q);
    if(!node.hidden) count++;
  }
  for(const section of document.querySelectorAll('#'+target+' .block-section')){
    section.hidden=!section.querySelector('.choice:not([hidden])');
    if(q && !section.dataset.search) section.dataset.search=section.open?'open':'closed';
    if(q) section.open=!section.hidden;
    else if(section.dataset.search){section.open=section.dataset.search==='open';delete section.dataset.search}
  }
  if(target==='picker') $('#no-blocks').hidden=!!count;
}
function dropAt(y){
  const blocks=[...document.querySelectorAll('#blocks .block')];
  const i=blocks.findIndex(b=>{if(b.hidden)return false;const r=b.getBoundingClientRect();return y<r.top+r.height/2});
  const index=i<0?blocks.length:i;
  document.querySelectorAll('.slot').forEach((s,j)=>s.classList.toggle('over',j===index));
  return index;
}
function stopDrag(){
  dragging=undefined;
  document.querySelectorAll('.over').forEach(n=>n.classList.remove('over'));
}
function draggable(node, value){
  node.draggable=true;
  node.ondragstart=e=>{dragging=value;e.dataTransfer.setData('text/plain',String(value))};
  node.ondragend=stopDrag;
}
$('#canvas').ondragover=e=>{
  if(dragging===undefined) return;
  e.preventDefault(); dropAt(e.clientY);
};
$('#canvas').ondrop=e=>{
  if(dragging===undefined) return;
  e.preventDefault(); insert(dragging,dropAt(e.clientY)); stopDrag();
};
function handle(index){
  const grip=el('span','grip','⠿');
  grip.title='Drag to reorder';
  draggable(grip,index);
  grip.onpointerdown=e=>{
    if(e.pointerType==='mouse') return;
    grip.setPointerCapture(e.pointerId); dragging=index;
  };
  grip.onpointermove=e=>{
    if(!grip.hasPointerCapture(e.pointerId)) return;
    const r=$('#canvas').getBoundingClientRect();
    $('#canvas').scrollTop+=e.clientY<r.top+48?-14:e.clientY>r.bottom-48?14:0;
    dropAt(e.clientY);
  };
  grip.onpointerup=e=>{
    if(grip.hasPointerCapture(e.pointerId)){insert(index,dropAt(e.clientY));stopDrag()}
  };
  grip.onpointercancel=stopDrag;
  return grip;
}
function input(label, value, update, options, wide=false, record=true){
  const wrap=el('label',wide?'wide':'',label);
  const control=el(options?'select':wide?'textarea':'input');
  if(options){
    options.forEach(v=>control.add(new Option(v,v)));
    if(value && !options.includes(value)) control.add(new Option(value,value));
  }
  control.value=value;
  if(!options) control.onfocus=remember;
  control[options?'onchange':'oninput']=()=>{
    if(options && record) remember();
    update(control.value); status();
  };
  wrap.append(control); return wrap;
}
const presets={'Manual':'','Every 15 min':'*/15 * * * *','Hourly':'0 * * * *','Daily':'0 8 * * *','Weekdays':'0 8 * * 1-5','Weekly':'0 8 * * 1'};
let custom=false;
function trigger(){
  const bar=el('div','bar');
  bar.append(el('i','icon','◷'),el('span','','When to run'));
  const toggle=el('label','switch',flow.enabled?'Enabled':'Paused');
  const check=el('input'); check.type='checkbox'; check.checked=flow.enabled;
  check.onchange=()=>change(()=>flow.enabled=check.checked);
  toggle.append(check);
  const fields=el('div','inputs');
  let preset=flow.cron==='webhook'?'Webhook':custom?'Custom':Object.keys(presets).find(k=>presets[k]===flow.cron) || 'Custom';
  const sources=flows.filter(f=>f.id!==ref.id && !f.cron.startsWith('event:'));
  if(flow.cron.startsWith('event:')) preset='Event';
  if(flow.cron.startsWith('telegram:')) preset='Telegram';
  const schedule=flow.cron.split(' ');
  if(!custom && /^([0-9]|[1-5][0-9]) ([0-9]|1[0-9]|2[0-3]) [*] [*] ([*]|1-5|[0-6])$/.test(flow.cron)){
    preset=schedule[4]==='*'?'Daily':schedule[4]==='1-5'?'Weekdays':'Weekly';
  }
  fields.append(input('Trigger',preset,v=>{
    custom=v==='Custom';
    flow.cron=custom?(flow.cron||'0 8 * * *'):presets[v];
    if(v==='Telegram') flow.cron='telegram:';
    if(v==='Webhook') flow.cron='webhook';
    if(v==='Event') flow.cron='event:failed:'+(sources[0]?.id||'');
    if(!flow.cron && !flow.options?.watch && !flow.options?.extra) flow.enabled=false;
    trigger();
  },[...Object.keys(presets),'Custom','Telegram','Webhook',...(sources.length?['Event']:[])]));
  if(['Daily','Weekly','Weekdays'].includes(preset)){
    bar.append(toggle);
    const time=input('@@site.timezone@@ time',schedule[1].padStart(2,'0')+':'+schedule[0].padStart(2,'0'),v=>{
      if(!v) return;
      const [hour,minute]=v.split(':').map(Number);
      flow.cron=minute+' '+hour+' * * '+flow.cron.split(' ')[4];
    });
    time.lastChild.type='time';
    fields.append(time);
    if(preset==='Weekly'){
      const days=['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'];
      fields.append(input('Day',days[Number(schedule[4])],v=>flow.cron=flow.cron.slice(0,-1)+days.indexOf(v),days));
    }
  }else if(preset==='Event'){
    bar.append(toggle);
    const [,outcome,id]=flow.cron.split(':');
    fields.append(input('On completion',outcome,v=>{flow.cron='event:'+v+':'+id;trigger()},['failed','success']));
    const source=input('Automation',id,v=>{flow.cron='event:'+outcome+':'+v;trigger()},sources.map(f=>f.id));
    sources.forEach((f,i)=>source.lastChild.options[i].textContent=f.name);
    fields.append(source);
  }else if(preset==='Telegram'){
    bar.append(toggle);
    const command=input('Telegram command',flow.cron.slice(9),v=>flow.cron='telegram:'+v.trim().replace(/^\//,'').toLowerCase());
    command.lastChild.placeholder='morning_check';
    command.lastChild.maxLength=32;
    fields.append(command,el('small','block-hint','Enable and save, then send /morning_check or tap its button in the bot. Use {{event.args}} for text after the command. Only your paired chat can trigger it.'));
  }else if(preset==='Webhook'){
    bar.append(toggle);
    fields.append(el('small','block-hint','Call the authenticated LAPI automation endpoint. The data you send is available as {{event}}.'));
    if(ref.id){
      const wrap=el('label','wide','Copy webhook data'), sample=el('textarea');
      sample.readOnly=true;sample.rows=5;
      sample.value=JSON.stringify({op:'webhook',id:ref.id,confirm:true,event:{}},null,2);
      sample.onclick=()=>sample.select();wrap.append(sample);fields.append(wrap);
    }else fields.append(el('small','block-hint','Save the workflow first to get its ID and copyable request.'));
  }
  else if(preset!=='Manual'){
    bar.append(toggle);
    fields.append(input('Cron · @@site.timezone@@ time',flow.cron,v=>flow.cron=v));
  }
  if(!flow.cron && (flow.options?.watch||flow.options?.extra)){
    bar.append(toggle);
    fields.append(el('small','',flow.options.watch||'Extra schedule in workflow settings'));
  }
  $('#trigger').replaceChildren(bar,fields);
  if(preset==='Custom') $('#trigger').append(el('small','','Minute · hour · day · month · weekday (0 = Sun)'));
}
function render(){
  status(); sectionPicker(); properties(); $('#name').value=flow.name; custom=false; trigger();
  const list=$('#blocks'); list.replaceChildren();
  const rows=topology(flow.steps);
  flow.steps.forEach((s,i)=>{
    const [icon,title,blockDescription]=definitions[s.type] || ['?','Unsupported block','Reload i3mation for the current block library'];
    const row=rows[i], at=row.lane?.indexOf(i), prev=row.lane?.[at-1], next=row.lane?.[at+1];
    const card=el('article','block '+s.type), bar=el('div','bar'), actions=el('div','actions');
    card.dataset.depth=String(Math.min(row.depth,4));card.dataset.index=String(i);
    bar.append(...(row.lane?[handle(i)]:[]),el('i','icon',icon),el('span','block-title',title),actions);
    if(row.lane) for(const [text,label,fn,disabled] of [
      ['↑','Move up',()=>insert(i,prev),prev===undefined],
      ['↓','Move down',()=>insert(i,rows[next].end+1),next===undefined],
      ['×',groupEnds[s.type]?'Remove group and its blocks':'Remove block',()=>change(()=>flow.steps.splice(i,row.end-i+1)),false]]){
      const b=click(text,fn); b.title=label; b.setAttribute('aria-label',label); b.disabled=disabled; actions.append(b);
    }
    if(markers.has(s.type)){
      const label=s.type==='else'||(s.type==='end_if'&&row.otherwise===undefined)?'Add to If true':s.type==='end_if'?'Add to Otherwise':'Add to loop';
      const nested=click('＋ '+label,()=>chooseAt(i),'add-nested');
      list.append(el('div','slot'),nested);
      nested.dataset.depth=String(Math.min(row.depth+1,4));
      if(s.type==='end_if'&&row.otherwise===undefined&&row.opener!==undefined)
        actions.append(click('Add Otherwise',()=>change(()=>flow.steps.splice(i,0,block('else'))),'inline-action'));
      if(s.type==='else'&&row.end===i+1)
        actions.append(click('Omit empty branch',()=>change(()=>flow.steps.splice(i,1)),'inline-action'));
      card.classList.add('delimiter'); card.append(bar);
      list.append(card);return;
    }
    if(!definitions[s.type]){card.append(bar,el('small','',blockDescription));list.append(el('div','slot'),card);return;}
    const fields=el('div','inputs');
    const make=(key,label,choices,wide,meta={})=>{
      const wrap=input(label,s[key]??meta.default??'',v=>{
        if(v===' ' && meta.optional)return;
        if(meta.optional && !v)delete s[key];
        else s[key]=v;
        if(s.type==='service' && key==='action')s.argument=catalog.service_options?.[v]?.default||'-';
        if(s.type==='connection' && key==='operation'){
          s.target=v==='Ping'?'pi':v==='Read'||v==='Write'?'notes.json':catalog.connection_options?.endpoints?.[0]||'';
          s.body=v==='POST'?'{}':v==='Download'?'download.json':'-';
        }
        if(['monitor','check','report'].includes(s.type) && ['check','name'].includes(key))delete s.config;
        if(s.type==='query' && key==='target'){
          if(s.as==='pi' || Object.keys(catalog.queries).includes(s.as)) s.as=v;
          s.op=catalog.queries[v][0];
        }
        if(meta.after)meta.after();
        if(meta.rerender||['action','operation','compare','operator'].includes(key)||
           (s.type==='query' && key==='target')||(['monitor','check','report'].includes(s.type)&&['check','name'].includes(key)))render();
      },choices,wide);
      const control=wrap.querySelector('input,textarea,select');
      control.dataset.fieldName=key;
      return configureControl(wrap,{mode:choices?undefined:meta.mode||(
        key==='field'?'path':key==='fields'?'path-list':
        ['text','source','argument','query','value','fallback','body'].includes(key)?'template':undefined),...meta});
    };
    const prop=(key,label,options,wide,meta)=>fields.append(make(key,label,options,wide,meta));
    const pick=(key,label,choices,meta={})=>{
      const wrap=make(key,label,null,false,meta);
      if(choices.length){
        const list=el('datalist');list.id='lab-'+i+'-'+key;
        for(const value of choices) list.append(new Option(value,value));
        wrap.querySelector('input').setAttribute('list',list.id);
        wrap.append(list);
      }
      fields.append(wrap);
    };
    const hint=text=>fields.append(el('small','block-hint',text));
    const numeric=(key,label,min,max,optional=false)=>prop(key,label,null,false,{type:'integer',min,max,optional,
      mode:['offset','limit','start'].includes(key)?'template':'literal',placeholder:optional?(key==='interval'?'5':key==='limit'?'25':key==='backoff'?'1':key==='timeout'?'10':'0'):undefined,hint:min+'–'+max});
    const valueMode=(fallback='text')=>prop('value_type','Value format',typedValues,false,{optional:true,default:fallback});
    const comparison=(label='Result path')=>{
      prop('field',label);
      prop('compare','Compare',catalog.comparisons?.length?catalog.comparisons:compares);
      if(!noRhs.has(s.compare)){
        prop('value','Compare to');
        valueMode('auto');
      }
    };
    const serviceArgs=(id,fieldsMeta)=>{
      const raw=s.argument||'-';
      let settings;
      try{settings=raw.startsWith('{')?JSON.parse(raw):{[id]:raw};}
      catch{prop('argument','Action input (JSON or name)',null,true);hint('Fix this saved input to use the structured fields.');return;}
      if(!settings||Array.isArray(settings)||typeof settings!=='object'){
        prop('argument','Action input (JSON or name)',null,true);return;
      }
      for(const [key,m] of Object.entries(fieldsMeta)){
        const wrap=input(m.label,String(settings[key]??''),v=>{
          if(!v&&key!==id)delete settings[key];
          else settings[key]=m.type==='integer'&&/^\d+$/.test(v)?Number(v):v;
          s.argument=Object.keys(settings).length===1&&settings[id]!==undefined?
            String(settings[id]||'-'):JSON.stringify(settings);
        },undefined,false);
        configureControl(wrap,m);
        const control=wrap.querySelector('input');control.dataset.fieldName=key;
        if(m.choices?.length){
          const list=el('datalist');list.id='service-'+i+'-'+key;
          for(const v of m.choices)list.append(new Option(v?.label??v,v?.value??v));
          control.setAttribute('list',list.id);wrap.append(list);
        }
        fields.append(wrap);
      }
    };
    const settings=meta=>{
      if(!meta || !Object.keys(meta).length)return;
      let cfg={};
      try{cfg=JSON.parse(s.config||'{}');if(!cfg||Array.isArray(cfg)||typeof cfg!=='object')throw Error();}
      catch{hint('This saved block has invalid options. Edit the advanced JSON field to recover it.');prop('config','Advanced settings JSON',null,true);return;}
      for(const [key,m] of Object.entries(meta)){
        const opts=Array.isArray(m.options)?m.options.map(v=>String(v?.value??v)):[];
        const labels=Array.isArray(m.options)?m.options.map(v=>v?.label):[];
        const has=Object.hasOwn(cfg,key);
        const kind=m.type;
        if(kind==='boolean'){
          const wrap=el('label','check-option',m.label||key), control=el('input');
          control.type='checkbox';control.checked=has?cfg[key]===true:m.default===true;
          control.onchange=()=>{
            remember();
            if(control.checked===m.default)delete cfg[key];else cfg[key]=control.checked;
            if(Object.keys(cfg).length)s.config=JSON.stringify(cfg);
            else delete s.config;
            status();
          };
          wrap.append(control);fields.append(wrap);continue;
        }
        const initial=has?String(cfg[key]):kind==='select'?String(m.default??''):'';
        const wrap=input(m.label||key,initial,v=>{
          if(!v||String(m.default??'')===v)delete cfg[key];
          else cfg[key]=(kind==='number'||kind==='integer')&&Number.isFinite(Number(v))?Number(v):v;
          if(Object.keys(cfg).length)s.config=JSON.stringify(cfg);
          else delete s.config;
          if(key==='target'&&meta.sensor)render();
        },kind==='select'?(m.default===undefined?['',...opts]:opts):undefined);
        if(kind==='select'&&labels.some(Boolean)){
          const select=wrap.querySelector('select');
          for(const [j,key] of opts.entries())for(const option of select.options)
            if(option.value===key&&labels[j])option.textContent=labels[j];
        }
        const configured=configureControl(wrap,{...m,placeholder:kind==='select'?undefined:String(m.default??m.placeholder??'')});
        fields.append(key==='sensor'?sensorHints(configured,cfg.target||meta.target?.default,'check-sensors-'+i):configured);
      }
    };
    const formatText=(label,help,type=false)=>{
      prop('text',label,null,true);
      if(type)valueMode();
      if(help)hint(help);
    };
    switch(s.type){
      case 'send':
        prop('target','Device',catalog.devices);
        prop('command','Live command',Object.keys(catalog.diagnostics));
        for(const option of fields.lastChild.lastChild.options) option.textContent=catalog.diagnostics[option.value];
        prop('format','Diagnostic output',['text','details'],false,{optional:true,default:'text'});break;
      case 'query':prop('target','Target',Object.keys(catalog.queries));prop('op','Operation',catalog.queries[s.target]);break;
      case 'backup':fields.append(el('small','','Use this block alone. Test checks readiness. Run requests one full backup per @@site.timezone@@ day.'));break;
      case 'search':
        prop('query','Search terms',null,true);prop('source','Archive or source ID');numeric('start','Results offset (optional)',0,5000,true);break;
      case 'health_summary':
        prop('field','Lab health result');
        pick('target','Device (or all)',['all',...(catalog.devices||[])],{optional:true,default:'all'});
        prop('format','Output format',['text','structured'],false,{optional:true,default:'text'});
        break;
      case 'check':
        prop('name','Standalone check',catalog.checks);
        settings(catalog.check_options?.[s.name]);
        hint(s.name==='Service recovery'?'Can restart eligible services when run. Test only reads.':'Use this check alone. Test reads data without sending a message.');
        break;
      case 'service':{
        prop('action','Lab action',catalog.services);
        const meta=catalog.service_options?.[s.action];
        if(meta){
          if(s.action==='Wait for backup'){
            serviceArgs('job',{
              job:{label:'Backup job ID',mode:'template',placeholder:'{{backup_job.job}}'},
              timeout_seconds:{label:'Timeout (seconds)',type:'integer',mode:'literal',placeholder:'300',hint:'1–300'},
              poll_seconds:{label:'Poll every (seconds)',type:'integer',mode:'literal',placeholder:'10',hint:'2–30'}
            });
          }else if(s.action==='Verify Magnet restore'){
            serviceArgs('snapshot',{
              snapshot:{label:'Published snapshot',mode:'template',choices:['latest','previous'],placeholder:'latest',
                        hint:'Use latest, previous, or a published snapshot ID prefix.'},
              magnet_hash:{label:'Expected Magnet hash (optional)',mode:'template',
                           hint:'40 or 64 hex characters, or an output variable. Returns only whether the sample was present.'}
            });
            hint('Checks a scratch copy of the Magnet SQLite catalog. It never replaces the live catalog or restores media.');
          }else if(s.action==='Recent downloads'){
            serviceArgs('category',{
              category:{label:'Magnet category',mode:'template',choices:['all',...labLists('libraries')],placeholder:'all'},
              state:{label:'Catalog state (optional)',mode:'literal',choices:[
                {value:'all',label:'Completed or archived'}, {value:'completed',label:'Completed'},
                {value:'archived',label:'Archived'}, {value:'awaiting_archive',label:'Awaiting archive'},
                {value:'pending',label:'Pending'}
              ],placeholder:'all'},
              offset:{label:'Skip entries (optional)',type:'integer',mode:'literal',min:0,max:5000,placeholder:'0',hint:'0–5000'},
              limit:{label:'Maximum entries (optional)',type:'integer',mode:'literal',min:1,max:25,placeholder:'25',hint:'1–25'}
            });
            hint('Reads saved Magnet history, including entries no longer in qBittorrent. Use Read Queue for active transfer progress.');
          }else if(s.action==='Plex recently added'){
            serviceArgs('library',{
              library:{label:'Plex library',mode:'template',choices:meta.choices,placeholder:'- for all'},
              limit:{label:'Maximum items',type:'integer',mode:'literal',placeholder:'10',hint:'1–25'}
            });
          }else if(meta.kind!=='none')pick('argument',meta.label||'Input',meta.choices||[],{type:meta.kind,mode:'template',placeholder:meta.default});
          if(meta.help)hint(meta.help);
          if(meta.ready===false)hint('Not set up on this lab. Enroll the target or install its helper before use.');
          if(meta.ready===null)hint('Setup is not verified yet. Reload after the lab capability check completes.');
        }else prop('argument','Action input');
        break;
      }
      case 'transform':{
        const labels={get:'Object path',filter:'Field=value',sort:'Sort by path (or -)',split:'Separator',join:'Separator',
          replace:'JSON pair [search, replacement]','format date':'Date format','seconds between':'End timestamp',
          convert:'Units (e.g. GiB MiB)'};
        prop('operation','Operation',catalog.transforms);
        prop('source',s.operation==='json'?'JSON text':'Value or named result',null,true);
        if(!noArgOps.has(s.operation))prop('argument',labels[s.operation]||(mathOps.has(s.operation)?'Second value':'Argument'),null,true);
        hint(hints[s.operation]||'Use a literal or select an available variable.');
        break;
      }
      case 'logic':
        prop('operator','Operator',['AND','OR','NOT']);
        prop('fields',s.operator==='NOT'?'Boolean path':'Boolean paths (comma separated)',null,false,{mode:s.operator==='NOT'?'path':'path-list'});
        hint('Use true/false output values, not the text “true” or “false”.');break;
      case 'switch':
        prop('field','Result path');prop('cases','Value → result (JSON object)',null,true,{mode:'literal',placeholder:'{"online":"Ready"}'});
        prop('fallback','Default if none match');
        hint('Returns a value. Use If / Else to run different blocks.');break;
      case 'parallel':{
        const entries=s.queries.split(',').map(x=>x.trim().split(/\s+/));
        const supported=entries.length<=3&&entries.every(([t,o,...rest])=>!rest.length&&catalog.queries[t]?.includes(o));
        if(!supported){prop('queries','LAPI reads · target operation, comma separated',null,true,{mode:'literal'});break;}
        const sync=()=>{
          s.queries=entries.map(p=>p.join(' ')).join(', ');
          render();
        };
        for(const [j,pair] of entries.entries()){
          fields.append(input('Read '+(j+1)+' · Target',pair[0],v=>{
            pair[0]=v;pair[1]=catalog.queries[v][0];sync();
          },Object.keys(catalog.queries)));
          fields.append(input('Operation',pair[1],v=>{pair[1]=v;sync()},catalog.queries[pair[0]]));
          if(entries.length>1)fields.append(click('Remove read '+(j+1),()=>change(()=>{entries.splice(j,1);sync()}),'inline-action'));
        }
        const extra=Object.entries(catalog.queries).flatMap(([target,ops])=>ops.map(op=>[target,op]))
          .find(([target,op])=>!entries.some(([t,o])=>t===target&&o===op));
        if(entries.length<3&&extra)fields.append(click('＋ Add a read',()=>change(()=>{entries.push(extra);sync()}),'inline-action'));
        hint('Runs up to three reads at once. Results are grouped by target and operation.');
        break;
      }
      case 'counter':
        prop('key','Counter key',null,false,{mode:'literal'});prop('operation','Operation',['increment','decrement','reset']);
        if(s.operation!=='reset')numeric('amount','Amount',0,1000000);
        hint('Stores an integer between runs. Choose Global to share this key with a different workflow.');break;
      case 'connection':{
        prop('operation','Operation',['Ping','Check website','GET','POST','Read','Write','Download']);
        const op=s.operation, aliases=catalog.connection_options?.endpoints||[];
        if(op==='Ping')pick('target','Lab device',Object.keys(catalog.queries).filter(k=>catalog.queries[k].includes('status')),{mode:'literal'});
        else if(['Read','Write'].includes(op))prop('target','i3mation filename',null,false,{mode:'literal',placeholder:'notes.json'});
        else{
          pick('target','Configured HTTPS alias',aliases,{mode:'literal'});
          if(catalog.connection_options?.ready===false)hint('No HTTPS aliases are configured. Set up a named endpoint before running this block.');
          else hint('Use a configured alias, not a URL. Only approved endpoints are available.');
        }
        if(op==='POST')prop('body','JSON request body',null,true);
        if(op==='Write')prop('body','Text to write',null,true);
        if(op==='Download')prop('body','Save as filename',null,false,{mode:'literal',placeholder:'download.json'});
        if(['GET','POST','Download','Check website'].includes(op))numeric('timeout','Timeout (seconds, optional)',1,30,true);
        if(['GET','POST'].includes(op))prop('response_format','Response as',['json','text'],false,{optional:true,default:'json'});
        if(['Write','Download'].includes(op))prop('overwrite','Allow overwrite',['yes','no'],false,{optional:true,default:'yes'});
        break;
      }
      case 'report':
        prop('name','Read-only report',catalog.checks.filter(v=>v!=='Service recovery'));
        settings(catalog.check_options?.[s.name]);
        hint('Returns a summary and a flag without sending a message.');break;
      case 'workflow':{
        const other=manageable(s.operation);
        prop('target','Workflow',['',...other.map(f=>f.id)]);
        const options=fields.lastChild.lastChild.options;
        options[0].textContent='Choose workflow';
        other.forEach((f,j)=>options[j+1].textContent=f.name);
        if(s.target&&!other.some(f=>f.id===s.target))options[options.length-1].textContent='Unavailable workflow';
        prop('operation','Operation',['latest','enable','disable']);
        hint(s.operation==='latest'?'Returns the latest saved job record.':'Only workflows with a configured trigger can be enabled or disabled.');break;
      }
      case 'until':
        numeric('count','Maximum iterations',1,20);comparison('After each iteration · result path');
        hint('Runs the read-only body before each comparison. Outputs include results, iteration count, and whether it matched.');break;
      case 'approve':
        prop('text','Decision requested',null,true);
        hint('Tap Approve in Telegram to continue, or Deny to stop. Requests stay pending until decided or stopped in Jobs. Test stops here without sending or waiting.');
        break;
      case 'call':
      case 'launch':{
        const children=childFlows(s.type);
        const ids=children.map(f=>f.id+':'+f.rev);
        prop('target','Manual workflow',['',...ids]);
        const options=fields.lastChild.lastChild.options;
        options[0].textContent='Choose a workflow';
        children.forEach((f,i)=>options[i+1].textContent=f.name);
        if(s.target&&!ids.includes(s.target))options[options.length-1].textContent='Changed or unavailable · select again';
        if(s.type==='call'){
          prop('text','Input for {{input}}');hint('Runs a saved, read-only manual workflow and waits for Return result.');
        }else{
          prop('as','Save queued job as (optional)',null,false,{optional:true,mode:'literal'});
          hint('Queues a separate job and continues without waiting. Re-select after changing the target workflow.');
        }
        break;
      }
      case 'retry':prop('attempts','Total attempts',['2','3']);numeric('backoff','Initial retry delay (seconds)',1,10,true);hint('Place immediately before Ask LAPI. Test performs only one read.');break;
      case 'repeat':numeric('count','Iterations',1,20);hint('The read-only body gets a 1-based iteration number. Afterward, use the iterator’s _results and _iterations outputs.');break;
      case 'remember':prop('key','Persistent key',null,false,{mode:'literal'});formatText('Value to remember','Test does not store it for later runs.',true);break;
      case 'recall':{
        prop('key','Persistent key',null,false,{mode:'literal'});prop('fallback','Initial value if unset',null,false,{mode:s.expand_fallback?'template':'literal'});
        fields.append(input('Fallback mode',s.expand_fallback?'Expand variables':'Literal text',v=>{
          if(v==='Expand variables')s.expand_fallback='yes';else delete s.expand_fallback;
          render();
        },['Literal text','Expand variables']));
        hint('Use the same key and scope as Remember or Counter.');break;
      }
      case 'monitor':
        prop('check','Check',Object.keys(catalog.monitor_options||{}).length?Object.keys(catalog.monitor_options):['backup','mounts','pihole','plex','offsite','warp','sentinal','command']);
        settings(catalog.monitor_options?.[s.check]);
        hint('Use alone. Test probes without sending a message or changing alert state.');break;
      case 'notify':
        prop('text','Telegram message',null,true);
        prop('heading','Heading (optional)',null,false,{optional:true,mode:'template',maxLength:80});
        prop('severity','Message style',['auto','status','alert','recovery','plain'],false,{optional:true,default:'auto'});
        fields.append(el('small','','Delivered to your paired private chat in Telegram. Test sends nothing.'));
        break;
      case 'restart':
        prop('target','Service',catalog.restart);
        fields.append(input('Check status afterward',s.verify?'Yes':'No',v=>{if(v==='Yes')s.verify='yes';else delete s.verify},['No','Yes']));
        prop('as','Save restart result as (optional)',null,false,{optional:true,mode:'literal'});
        hint('Add a Request approval block earlier in this workflow. Restart only runs after approval in Telegram; Test never restarts the service.');break;
      case 'changed':
        prop('field','Result path');prop('when_same','First run or unchanged',['stop','continue'],false,{optional:true,default:'stop'});
        prop('as','Save comparison as (optional)',null,false,{optional:true,mode:'literal'});
        hint('The first run records a baseline. Editing blocks resets saved baselines and cooldowns.');break;
      case 'if':
      case 'if_else':
      case 'wait_until':
        comparison();
        if(s.type==='wait_until'){
          numeric('seconds','Timeout (seconds)',1,300);numeric('interval','Poll every (seconds)',1,60,true);
          hint('Use an earlier named read. Test checks once without waiting; use the saved matched or timed_out result to branch.');
        }
        if(s.type==='if_else')hint('Runs one branch, then continues after End If.');
        if(s.type==='if'){
          const inLoop=flow.steps.some((step,j)=>['for_each','repeat','until'].includes(step.type)&&j<i&&i<rows[j].end);
          if(inLoop)prop('on_false','If this does not match',['stop','skip_item'],false,{optional:true,default:'stop'});
          hint(s.on_false==='skip_item'?'A false comparison skips this iteration.':'If false, stops the whole run.');
        }
        break;
      case 'for_each':
        prop('field','List path');hint('Up to 20 items. The loop keeps the last result from each iteration in the item variable’s _results output. Side-effect blocks cannot run in the loop.');
        break;
      case 'cooldown':
        prop('key','Cooldown key',null,false,{mode:'template'});numeric('seconds','Cooldown (seconds)',1,604800);
        prop('when_blocked','When cooldown is active',['stop','continue'],false,{optional:true,default:'stop'});
        prop('start_on','Start cooldown on',['entry','success'],false,{optional:true,default:'entry'});
        prop('as','Save status as (optional)',null,false,{optional:true,mode:'literal'});
        hint('Entry starts before later actions; success starts only after the run succeeds.');break;
      case 'backup_device':
        pick('target','Backup source',labLists('sources'));
        fields.append(el('small','block-hint','Requests a snapshot when run. Test never starts a backup.'));break;
      case 'plex_scan':{
        const wait=make('verify_seconds','Check for item for (seconds)',null,false,{
          type:'integer',optional:true,mode:'literal',min:5,max:120,placeholder:'30',hint:'5–120 seconds; defaults to 30.'
        });
        const showWait=()=>{
          const enabled=!!s.expected_hash?.trim();
          wait.hidden=!enabled;
          if(!enabled){
            delete s.verify_seconds;
            wait.querySelector('input').value='';
          }
        };
        pick('library','Plex library name',labLists('libraries'));
        prop('expected_hash','Expected Magnet hash (optional)',null,false,{
          optional:true,mode:'template',after:showWait,
          hint:'40 or 64 hex characters, or a variable. Use this to verify one item appears in Plex.'
        });
        wait.hidden=!s.expected_hash?.trim();fields.append(wait);
        hint('A scan request is not proof the library scan finished. When a hash is set, use the item_verified result. Test never scans or waits.');
        break;
      }
      case 'qbit_queue':
        pick('category','Category (or all)',['all',...labLists('libraries')]);pick('state','Queue state',labLists('queue_states'));
        prop('filter','Title or exact hash (optional)',null,false,{optional:true,mode:'template'});
        numeric('offset','Offset (optional)',0,5000,true);numeric('limit','Results (optional)',1,25,true);break;
      case 'pihole_resolve':
        prop('hostname','Hostname');pick('record','Record type',labLists('dns_records'));break;
      case 'disk_smart':
        pick('drive','Drive identifier',labLists('drives'));fields.append(el('small','block-hint','Use a whole Proxmox disk, such as /dev/sda. Does not start a self-test.'));break;
      case 'restic_find':{
        const magnet=make('magnet_hash','Magnet hash (optional)',null,false,{
          optional:true,mode:'template',
          hint:'Enter a 40- or 64-character hex hash or a variable. Returns whether it is present without restoring anything or revealing the link.'
        });
        const updateMagnet=()=>{
          const available=s.source==='media'&&s.path===magnetCatalogPath;
          magnet.hidden=!available;
          if(!available){
            delete s.magnet_hash;
            magnet.querySelector('input').value='';
          }
        };
        pick('source','Backup source',labLists('sources'),{after:updateMagnet});
        pick('snapshot','Snapshot',['latest','previous']);
        pick('path','Absolute file path',s.source==='media'?[magnetCatalogPath]:[],{mode:'template',after:updateMagnet});
        magnet.hidden=!(s.source==='media'&&s.path===magnetCatalogPath);
        fields.append(magnet);
        hint('For a magnet link check, select media and the Magnet catalog path.');break;
      }
      case 'wait':numeric('seconds','Pause (seconds)',1,300);hint('Shares the five-minute wait budget. Test does not sleep.');break;
      case 'note':formatText('Text for Jobs history','Supports variables. Do not put secrets in job history.');break;
      case 'set':formatText('Value to save','Use auto to keep the original type of a whole variable, or enter valid JSON.',true);break;
      case 'comment':prop('text','Builder-only comment',null,true,{mode:'literal'});hint('Never executes or appears in Jobs.');break;
      case 'stop':formatText('Reason for stopping','Stops the entire run and marks the job Stopped.');break;
      case 'return':formatText('Value to return','Ends the run successfully. A calling workflow receives this value.',true);break;
      default:prop('text',s.type==='command'?'Command':'Text',null,true);
    }
    if('as' in s&&!['launch','restart','changed','cooldown'].includes(s.type)) prop('as',s.type==='for_each'?'Item variable':['repeat','until'].includes(s.type)?'Iteration variable':'Save as',null,false,{mode:'literal'});
    if(['counter','remember','recall'].includes(s.type)) fields.append(input('Scope',s.global?'Global':'Workflow',v=>{if(v==='Global')s.global='yes';else delete s.global},['Workflow','Global']));
    card.append(bar,fields);
    blockExtras(card,s,i,row);
    if(s.type==='send') card.append(el('small','', 'Live via LAPI · Test stops before this block.'));
    if(s.type==='command'){
      card.append(el('small','','Try lapi lab health | get pi.state · Filters: first, get path, count, keys'));
      const local=el('div','local');
      for(const name of catalog.local){
        local.append(click('local '+name,()=>change(()=>s.text='local '+name)));
      }
      card.append(local);
    }
    list.append(el('div','slot'),card);
  });
  list.append(el('div','slot'));
  applyFolds(rows);
  builderDiagnostics();
}
$('#name').onfocus=remember;
$('#name').oninput=e=>{flow.name=e.target.value;status()};
$('#new').onclick=()=>{if(abandon()){blank();$('#name').select()}};
$('#undo').onclick=()=>{if(undo.length){redo.push(copy(flow));flow=undo.pop();render()}};
$('#copy').onclick=()=>select({...flow,name:flow.name.slice(0,65)+' copy',enabled:false});
$('#add').onclick=()=>chooseAt();
$('#cancel').onclick=()=>$('#choose').close();
$('#block-search').oninput=filterChoices;
const blockSections={
  'Decisions & approvals':['approve','logic','switch','until','stop','comment'],
  'Values & functions':['transform','counter','parallel','call','return','workflow'],
  'Connections & reports':['connection','report'],
  'Workflow logic':['repeat','retry','remember','recall','if_else','for_each','wait_until','cooldown','if','changed','set','wait','note'],
  'Homelab actions':['service','check','launch','backup_device','plex_scan','qbit_queue','pihole_resolve','disk_smart','restic_find','backup','restart'],
  'Queries and Telegram':['query','search','health_summary','monitor','notify','send','command']
};
for(const target of ['#choices','#picker']){
  for(const [group,types] of Object.entries(blockSections)){
    const section=el('details','block-section');
    section.append(el('summary','',group+' · '+types.length));
    for(const type of types){
      const [icon,name,hint]=definitions[type];
      const button=click('',()=>{$('#choose').close();insert(type,target==='#picker'?addAt:undefined)},'choice '+type);
      const title=el('span','',name); title.append(el('small','',hint));
      button.append(el('i','icon',icon),title);
      if(target==='#choices') draggable(button,type);
      section.append(button);
    }
    $(target).append(section);
  }
}
recipes.forEach(([name,cronLabel,cron,steps],i)=>{
  const b=click('',()=>{if(abandon()) select({name,cron,steps,enabled:false})},'recipe '+['time','if','command'][i]);
  const text=el('span','',name);
  text.append(el('small','',cronLabel));
  b.append(el('i','icon',['☼','⑂','↺'][i]),text);
  $('#templates').append(b);
  const starter=b.cloneNode(true);starter.onclick=b.onclick;
  $('#starters').append(starter);
});
function report(run){
  const item=el('details'), title=el('summary');
  title.append(el('b','','#'+run.id+' · '+run.name+' · '),el('span',run.status,run.status),
    el('small','',' · '+run.source+' · '+new Date(run.started*1000).toLocaleString()));
  item.append(title,el('pre','',run.log.join('\n\n') || 'Working…'));
  return item;
}
async function refreshRun(){
  const id=tracking, result=$('#result');
  const row=(await api('history')).find(r=>r.id===id);
  if(tracking!==id || !row) return;
  traceRun(row);
  const item=report(row); item.open=true;
  result.hidden=false; result.replaceChildren(item);
  if(live(row) && !$('#studio').hidden) poll=setTimeout(()=>refreshRun().catch(e=>toast(e.message)),1200);
  else toast('Run '+row.status);
}
async function act(op){
  if(flow.steps.some(s=>['notify','monitor'].includes(s.type)) && (op==='run'||(op==='save'&&flow.enabled)) &&
    !confirm(op==='run'?'Allow this workflow to send a Telegram message now?':'Allow this workflow to send Telegram messages on schedule?')) return;
  if((op==='run'||(op==='save'&&flow.enabled)) && !confirmSend(flow)) return;
  if(flow.steps.some(s=>s.type==='backup') && (op==='run'||(op==='save'&&flow.enabled)) &&
     !confirm(op==='run'?'Request a full lab backup now?':'Enable full backups? A missed time today will run now.')) return;
  const labWrites=flow.steps.filter(s=>!s.disabled && ['backup_device','plex_scan','launch','check','approve','workflow','connection'].includes(s.type));
  if(labWrites.length && (op==='run'||(op==='save'&&flow.enabled)) &&
     !confirm((op==='run'?'Run now: ':'Allow on schedule: ')+labWrites.map(riskyLabel).join(', ')+'?')) return;
  const restart=flow.steps.find(s=>s.type==='restart');
  const local=flow.steps.filter(s=>s.type==='command' && /^\s*local\s/.test(s.text));
  if(local.length && (op==='run'||(op==='save'&&flow.enabled)) &&
    !confirm('Run '+local.map(s=>s.text).join(', ')+(op==='run'?' once?':' on schedule?'))) return;
  if(op==='delete' && !confirm('Delete '+flow.name+'?')) return;
  if(restart && (op==='run'||(op==='save'&&flow.enabled)) &&
     !confirm('This will restart '+restart.target+(op==='run'?' once':' on schedule')+'. Continue?')) return;
  if(op==='save'||op==='delete'){
    const result=await api(op,{...ref,flow,confirm:true});
    clearTimeout(draftTimer);await api('draft',{flow:null,confirm:true});
    flows=await api('list');
    if(op==='save') select(flows.find(f=>f.id===result.id),true);
    else blank();
    toast(op==='save'?'Saved':'Deleted');
  }else{
    const result=await api(op,op==='preview'?{flow}:{...ref,confirm:true});
    tracking=result.run; clearTimeout(poll);
    await refreshRun();
  }
}
for(const [key,op] of Object.entries({save:'save',remove:'delete',run:'run',test:'preview'})){
  $('#'+key).onclick=async e=>{
    const b=e.currentTarget; b.disabled=true;
    let failure='';
    try{await act(op)}catch(error){failure=error.message;toast(failure)}
    finally{b.disabled=false;status();if(failure)builderDiagnostics(failure)}
  };
}
let jobTimer, outputTimer, outputRequest=0, jobRequest=0;
const live = row => ['waiting','stepping','running','queued','paused','stopping'].includes(row.status);
function confirmSend(item){
  const sends=item.steps.filter(s=>s.type==='send');
  return !sends.length || confirm('Send live commands? '+sends.map(s=>s.target+' · '+catalog.diagnostics[s.command]).join(', '));
}
async function action(button, task){
  button.disabled=true;
  try{await task()}catch(error){toast(error.message)}
  finally{button.disabled=false}
}
function taskButton(label, task, cls=''){
  return click(label,e=>action(e.currentTarget,task),cls);
}
$('#create').onclick=$('#new').onclick;
function scheduleText(item){
  if(item.cron.startsWith('telegram:'))return 'Telegram · /'+item.cron.slice(9);
  if(item.cron.startsWith('event:')){
    const [,status,id]=item.cron.split(':');
    return (flows.find(f=>f.id===id)?.name||'Missing workflow')+' · '+status;
  }
  if(!item.cron) return item.options?.watch || item.options?.extra || 'Manual only';
  const [m,h,d,month,day]=item.cron.trim().split(/\s+/);
  if(/^\d+$/.test(h) && /^\d+$/.test(m) && d==='*' && month==='*'){
    const days={'*':'Daily','1-5':'Weekdays',0:'Sunday',1:'Monday',2:'Tuesday',3:'Wednesday',4:'Thursday',5:'Friday',6:'Saturday',7:'Sunday'};
    if(days[day]) return days[day]+' at '+h.padStart(2,'0')+':'+m.padStart(2,'0');
  }
  return Object.keys(presets).find(k=>presets[k]===item.cron) || item.cron;
}
async function showHistory(panel){
  if(!panel.open) return;
  const history=panel.lastElementChild;
  try{
    const rows=await api('history',{id:panel.dataset.flow});
    if(!panel.isConnected || !panel.open) return;
    const open=new Set([...history.querySelectorAll('details[open]')].map(node=>node.dataset.id));
    history.replaceChildren(...rows.map((row,i)=>{
      const node=report(row);
      node.dataset.id=row.id;
      node.open=i===0 || open.has(String(row.id));
      return node;
    }));
    if(!rows.length) history.textContent='No runs yet.';
  }catch(error){history.textContent=error.message}
}
function consolePanel(id){
  const panel=el('details','console'), summary=el('summary');
  panel.dataset.flow=id;
  summary.append(el('b','','Latest output'),el('small','',' · History'),el('pre','','Loading…'));
  panel.append(summary,el('div','history'));
  panel.ontoggle=()=>showHistory(panel);
  return panel;
}
async function refreshOutputs(){
  clearTimeout(outputTimer);
  const ticket=++outputRequest;
  let active=false;
  try{
    const results=await api('results');
    if(ticket!==outputRequest || $('#home').hidden) return;
    for(const panel of document.querySelectorAll('.console')){
      const row=results[panel.dataset.flow];
      if(row && live(row)) active=true;
      const key=JSON.stringify(row || null);
      if(panel.dataset.key===key) continue;
      panel.dataset.key=key;
      const title=panel.querySelector('b');
      title.className=row?.status || '';
      title.textContent=row?'#'+row.id+' · '+row.status+' · '+new Date(row.started*1000).toLocaleString():'Latest output';
      panel.querySelector('pre').textContent=row?(row.output || (live(row)?'Working…':'No output')):'No runs yet.';
      showHistory(panel);
    }
  }catch(error){toast(error.message)}
  finally{
    if(ticket===outputRequest && !$('#home').hidden && !$('#studio').hidden)
      outputTimer=setTimeout(refreshOutputs,active?1200:8000);
  }
}
async function loadHome(){
  try{
    const [entries,stats]=await Promise.all([api('list'),api('overview')]);
    if($('#home').hidden) return;
    flows=entries;
    library();
    $('#summary').textContent=flows.length+' saved · '+flows.filter(f=>f.enabled).length+' enabled · @@site.timezone@@ time';
    const list=$('#automation-list');
    const sections=sectionList(list);
    if(!flows.length) list.append(el('p','empty','No saved automations yet. Start with a recipe or build your own.'));
    manageHome(stats);
    for(const item of [...flows].sort((a,b)=>Number(b.options?.favorite==='yes')-Number(a.options?.favorite==='yes'))){
      const card=el('article','automation');
      const info=el('div','info');
      info.append(el('b','',item.name),el('small','',scheduleText(item)+' · '+item.steps.length+' blocks'));
      decorate(card,info,item,stats.flows[item.id]);
      const controls=el('div','controls');
      if(item.cron || item.options?.watch || item.options?.extra){
        const toggle=taskButton(item.enabled?'On':'Off',async()=>{
          if(ref.id===item.id && changed()) return toast('Save your Builder edits first.');
          if(!item.enabled && !confirm('Turn on '+item.name+'? '+item.steps.filter(s=>riskyTypes.includes(s.type)).map(riskyLabel).join(', '))) return;
          const res=await api('toggle',{id:item.id,rev:item.rev,enabled:!item.enabled,confirm:true});
          if(ref.id===item.id && !changed()){
            flow.enabled=res.enabled;ref.rev=res.rev;original=JSON.stringify(flow);undo=[];render();
          }
          toast(res.enabled?'Schedule on':'Schedule off · active jobs continue');
          await loadHome();
        },'switcher');
        toggle.setAttribute('role','switch');
        toggle.setAttribute('aria-checked',String(item.enabled));
        toggle.setAttribute('aria-label','Schedule for '+item.name);
        controls.append(toggle);
      }else controls.append(el('small','','Manual'));
      controls.append(click('Edit',()=>{if(abandon()) select(item,true)}),
        taskButton('▶ Run',async()=>{
          if(ref.id===item.id && changed()) return toast('Save your Builder edits first.');
          const actions=item.steps.filter(s=>riskyTypes.includes(s.type));
          if(actions.length && !confirm('Run '+item.name+' now? '+actions.map(riskyLabel).join(', '))) return;
          await api('run',{id:item.id,rev:item.rev,confirm:true});
          await refreshOutputs();
        }));
      card.append(el('i','dot'+(item.enabled?' on':'')),info,controls);
      card.append(consolePanel(item.id));
      sections.get(sectionName(item)).append(card);
    }
    filterHome();if(entries.length) await refreshOutputs();
  }catch(error){toast(error.message)}
}
function jobCard(row){
  const card=el('article','automation');
  const info=el('div','info');
  info.append(el('b','',row.name),el('small','', '#'+row.id+' · '+row.source+' · '+row.status+' · '+(row.status==='waiting'?(row.step?.includes('/approvals')?row.step:'Waiting for your decision in Telegram'):row.step||'Waiting for a worker')));
  const controls=el('div','controls');
  const button=(op,label)=>taskButton(label,async()=>{
    if(op==='stop' && !confirm('Stop job #'+row.id+'? Its schedule stays unchanged.')) return;
    await api(op,{run:row.id,confirm:true});await jobs();
  });
  if(row.status==='stepping') controls.append(button('step','Next'));
  if(row.status==='paused') controls.append(button('resume','Resume'));
  if(row.status==='running') controls.append(button('pause','Pause'));
  if(row.status!=='stopping') controls.append(button('stop','Stop'));
  card.append(el('i','dot'+(row.status==='running'?' on':'')),info,controls);
  return card;
}
async function jobs(){
  const ticket=++jobRequest;
  clearTimeout(jobTimer);
  try{
    const rows=await api('history');
    if(ticket!==jobRequest || $('#jobs').hidden) return;
    const running=rows.filter(live), recent=rows.filter(r=>!live(r));
    $('#job-count').textContent='Active · '+running.length;
    const active=$('#active');
    const view=JSON.stringify(running);
    if(active.dataset.view!==view){
      active.dataset.view=view;
      active.replaceChildren(...(running.length?running.map(jobCard):[el('p','empty','No jobs running.')]));
    }
    const logs=$('#logs');
    const key=recent.map(r=>r.id).join(',');
    if(logs.dataset.view!==key){
      const open=new Set([...logs.querySelectorAll('details[open]')].map(n=>n.dataset.id));
      logs.dataset.view=key;
      logs.replaceChildren(...(recent.length?recent.map(row=>{
        const node=report(row);node.dataset.id=row.id;node.open=open.has(String(row.id));return node;
      }):[el('p','','Completed jobs will appear here.')]));
    }
  }catch(e){toast(e.message)}
  if(ticket===jobRequest && !$('#jobs').hidden && !$('#studio').hidden) jobTimer=setTimeout(jobs,2500);
}
$('#reload').onclick=jobs;
$('#dismiss').onclick=()=>$('#sender').close();
const customText=$('#custom-text');
const diagnosticHelp=$('#send-help').textContent;
let reviewWindow, pendingDraft;
$('#sender').onclose=()=>{
  reviewWindow=pendingDraft=null;
  customText.value='';
};
window.addEventListener('message',event=>{
  if(!reviewWindow || event.source!==reviewWindow || event.origin!==location.origin ||
     event.data!=='i3mation-ready' || !$('#sender').open) return;
  if(!pendingDraft || reviewWindow.location.pathname!=='/command/') return;
  reviewWindow.postMessage(pendingDraft,location.origin);
  $('#sender').close();
});
$('#quick').onclick=()=>{
  const step=block('send');
  const target=input('Device',step.target,v=>step.target=v,catalog.devices,false,false);
  function mode(command){
    step.command=command;
    const custom=command==='custom';
    $('#to-builder').hidden=custom;
    $('#custom-field').hidden=!custom;
    $('#send-help').textContent=custom?'One-time command. Review and send in Command Center. Some devices run as root.':diagnosticHelp;
    $('#send-error').textContent='';
    $('#send').textContent=custom?'Review in terminal ↗':'Send now';
    $('#send').disabled=custom && !customText.value.trim();
    if(custom) customText.focus();
  }
  const cmd=input('Command',step.command,mode,Object.keys(catalog.diagnostics),false,false);
  for(const option of cmd.lastChild.options) option.textContent=catalog.diagnostics[option.value];
  cmd.lastChild.add(new Option('Custom','custom'));
  customText.oninput=()=>$('#send').disabled=!customText.value.trim();
  $('#sender').oninput=()=>{reviewWindow=pendingDraft=null};
  mode(step.command);
  $('#options').replaceChildren(target,cmd);
  $('#sender').showModal();
  $('#to-builder').onclick=()=>{
    $('#sender').close();page('editor');change(()=>flow.steps.push(copy(step)));
    $('#canvas').scrollTop=$('#canvas').scrollHeight;
  };
  $('#send').onclick=e=>{
    const {target,command}=step;
    if(command==='custom'){
      if(!customText.value.trim()) return;
      const guests={media:'ct-@@container.media@@',gateway:'ct-@@container.gateway@@',sentinal:'ct-@@container.sentinal@@',lapi:'ct-@@container.lapi@@'};
      pendingDraft={type:'i3mation-draft',device:guests[target]||target,text:customText.value};
      reviewWindow=window.open('/command/#i3mation','_blank');
      if(!reviewWindow) $('#send-error').textContent='Allow pop-ups for Command Center and try again.';
      return;
    }
    action(e.currentTarget,async()=>{
      await api('send',{target,command,confirm:true});
      $('#sender').close();page('jobs');
    });
  };
};
$('#lock').onclick=async()=>{if(abandon()){await api('logout');locked();location.reload()}};
window.onbeforeunload=e=>{if(!$('#studio').hidden && changed()){e.preventDefault();e.returnValue=true}};
async function boot(){
  catalog=await api('catalog'); flows=await api('list');
  $('#login').hidden=true; $('#studio').hidden=false;
  if(location.pathname.startsWith('/command/')) $('#lock').hidden=true;
  blank();page('home');
}
$('#login').onsubmit=async e=>{
  e.preventDefault();
  try{await api('login',{code:e.target.elements.code.value});e.target.reset();await boot()}
  catch(error){$('output').textContent=error.message}
};
initWorkbench();
boot().catch(error=>{locked();$('output').textContent=error.message});
