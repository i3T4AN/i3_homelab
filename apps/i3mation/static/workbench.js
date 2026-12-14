'use strict';
let redo=[],draftTimer,clipboard,inspectData={},lastField,draftReady=false;
const folded=new Set();
const hints={filter:'Match key=value',get:'Use a dotted path such as items.0.title',sort:'Use a field path or - for simple values',
  replace:'Use a pair such as ["old","new"]',convert:'Use units such as B GiB or C F','format date':'Use %Y-%m-%d %H:%M',
  'seconds between':'Use ISO dates or Unix seconds',json:'Use a JSON object or list as input',split:'Enter a separator',join:'Enter a separator'};
function scheduleDraft(){
  clearTimeout(draftTimer);
  if(!draftReady || !changed())return;
  const snapshot=copy(flow);
  draftTimer=setTimeout(()=>api('draft',{flow:snapshot,confirm:true}).catch(e=>toast(e.message)),750);
}
function configureControl(wrap, meta={}){
  const control=wrap.querySelector('input,textarea,select');
  if(!control)return wrap;
  if(meta.mode)control.dataset.varMode=meta.mode;
  if(meta.placeholder)control.placeholder=meta.placeholder;
  if(meta.type==='number' || meta.type==='integer')control.inputMode=meta.type==='integer'?'numeric':'decimal';
  if(meta.min!==undefined) control.min=String(meta.min);
  if(meta.max!==undefined) control.max=String(meta.max);
  if(meta.pattern)control.pattern=meta.pattern;
  if(meta.maxLength!==undefined)control.maxLength=meta.maxLength;
  if(meta.hint)wrap.append(el('small','field-help',meta.hint));
  return wrap;
}
function sensorHints(wrap,device,id){
  const control=wrap.querySelector('input');
  if(!control)return wrap;
  const thermal=catalog.thermal_sensors||{};
  const entries=Object.entries(thermal).filter(([key])=>!device||device==='all'||device===key);
  const choices=new Map([['aggregate','Aggregate temperature']]);
  for(const [host,sensors] of entries){
    if(!sensors||typeof sensors!=='object')continue;
    for(const [sensor,label] of Object.entries(sensors)){
      if(sensor==='aggregate'||typeof label!=='string')continue;
      const display=device&&device!=='all'?label:label+' · '+host;
      if(!choices.has(sensor))choices.set(sensor,display);
    }
  }
  const list=el('datalist');list.id=id;
  for(const [sensor,label] of choices)list.append(new Option(label,sensor));
  control.setAttribute('list',id);
  control.autocapitalize='off';control.spellcheck=false;
  wrap.append(list,el('small','field-help',control.value&&!choices.has(control.value)?
    'The selected ID is not in the current sensor list for this target. Verify the ID before use.':
    choices.size>1?'Choose a known sensor ID, or leave blank for the device’s aggregate reading.':
    'No named sensors are listed for this target. Use aggregate or enter an exact known sensor ID.'));
  return wrap;
}
const watcherTargets={
  'Device online':{label:'Device',source:'devices'},
  'Device offline':{label:'Device',source:'devices'},
  'Service change':{label:'Lab service',source:'services'},
  'Storage %':{label:'Device and mount',placeholder:'media:@@path.library@@',hint:'Use the device key and Linux mount separated by a colon.'},
  'Drive connected':{label:'Device and mount',placeholder:'media:@@path.library@@'},
  'Temperature C':{label:'Device',source:'devices'},
  'File changed':{label:'i3mation filename',placeholder:'checklist.json',hint:'This checks i3mation’s own files, not arbitrary paths.'},
  'Variable changed':{label:'Global variable key',placeholder:'last_backup',hint:'Use the same key in a Global Remember or Counter block.'},
  'Sunrise':{label:'Latitude, longitude (optional)',placeholder:'@@site.coordinates@@'},
  'Sunset':{label:'Latitude, longitude (optional)',placeholder:'@@site.coordinates@@'}
};
function settingsField(key,label,choices,wide=false,meta={},replace=false){
  const wrap=input(label,flow.options?.[key]??choices?.[0]??'',v=>{
    flow.options||={};
    if(replace && flow.options.watch!==v){delete flow.options.target; delete flow.options.threshold; delete flow.options.dwell_seconds; delete flow.options.recovery_threshold; delete flow.options.sensor}
    if(v==='')delete flow.options[key];else flow.options[key]=v;
    if(key==='target'&&flow.options?.watch==='Temperature C')properties();
    if(['watch','extra'].includes(key)){
      if(!flow.cron && !flow.options.watch && !flow.options.extra)flow.enabled=false;
      if(key==='watch'){properties();trigger()}else trigger();
    }
  },choices,wide);
  return configureControl(wrap,meta);
}
function properties(){
  const pane=$('#properties-fields');
  const watch=flow.options?.watch, target=watcherTargets[watch];
  const fields=[
    settingsField('description','Description',null,true),settingsField('icon','Icon'),
    settingsField('tags','Tags'),settingsField('favorite','Favorite',['no','yes']),
    settingsField('overlap','If a run is already active',['skip','queue'],false,{hint:'Queue keeps the newest pending trigger, not a backlog.'}),
    settingsField('watch','Also trigger on',['',...catalog.watches],false,{},true)
  ];
  fields.at(-1).querySelector('option').textContent='No additional trigger';
  if(target){
    const services=Object.keys(catalog.queries||{}).filter(k=>catalog.queries[k].includes('status')&&!catalog.devices.includes(k));
    const choices=target.source==='devices'?catalog.devices:target.source==='services'?services:undefined;
    const targetField=settingsField('target',target.label,choices?['',...choices]:null,false,target);
    if(choices)targetField.querySelector('option').textContent='Choose '+target.label.toLowerCase();
    fields.push(targetField);
  }
  if(watch==='Temperature C'){
    fields.push(sensorHints(settingsField('sensor','Sensor ID (optional)',null,false,{
      placeholder:'aggregate',mode:'literal'
    }),flow.options?.target,'watch-temperature-sensors'));
  }
  if(watch==='Storage %'||watch==='Temperature C'){
    const unit=watch==='Storage %'?'%':'°C';
    fields.push(
      settingsField('threshold','Trigger threshold ('+unit+')',null,false,{type:'number',placeholder:'85',hint:'Triggers when the value crosses this threshold.'}),
      settingsField('recovery_threshold','Rearm below ('+unit+')',null,false,{type:'number',hint:'Optional lower threshold to stop flapping.'}),
      settingsField('dwell_seconds','Sustain for (seconds)',null,false,{type:'integer',placeholder:'0',hint:'Optional. Uses consecutive fresh samples.'}));
  }
  if(watch)fields.push(el('small','block-hint',watch==='Startup'?'Runs when the i3mation scheduler starts.':watch==='Sunrise'||watch==='Sunset'?'Uses @@site.timezone@@ coordinates by default.':'Watches are sampled once per minute. The first sample establishes the baseline.'));
  fields.push(
    settingsField('window','Time window (@@site.timezone@@)',null,false,{placeholder:'08:00-18:00'}),
    settingsField('exclude','Excluded weekdays',null,false,{placeholder:'0,6',hint:'Comma-separated: Sunday is 0, Saturday is 6.'}),
    settingsField('extra','Extra cron schedules (one per line)',null,true,{hint:'Up to four schedules, evaluated in @@site.timezone@@ time.'}));
  pane.replaceChildren(...fields);
  $('#versions').replaceChildren();
  const tools=$('#edit-tools');
  tools.replaceChildren(taskButton('Recover draft',async()=>{
    const d=await api('draft');if(!d)return toast('No draft saved');
    if(abandon())select({...d,enabled:false});
  }),click('Export JSON',()=>{
    const a=el('a');a.download='automation.json';
    a.href=URL.createObjectURL(new Blob([JSON.stringify(flow,null,2)],{type:'application/json'}));
    a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  }),click('Import JSON',()=>{
    const file=el('input');file.type='file';file.accept='.json';
    file.onchange=async()=>{try{
      if(file.files[0].size>30000)throw Error('File too large');
      const f=JSON.parse(await file.files[0].text());f.enabled=false;await api('validate',{flow:f});if(abandon())select(f);
    }catch(e){toast(e.message)}};file.click();
  }));
  if(ref.id) tools.append(taskButton('Versions',async()=>{
    const versions=await api('versions',{id:ref.id});
    $('#versions').replaceChildren(...versions.map(v=>click('Restore v'+v.rev,()=>change(()=>flow={...v.flow,enabled:false}))));
    if(!versions.length)toast('No earlier versions');
  }));
  $('#edit-bar').replaceChildren(click('Paste blocks',()=>{
    if(!clipboard)return toast('Copy blocks first');
    const steps=flow.steps.concat(copy(clipboard)),error=structureError(steps);if(error)return toast(error);
    change(()=>flow.steps=steps);
  }),taskButton('Step test',async()=>{
    const result=await api('preview',{flow,debug:true});tracking=result.run;clearTimeout(poll);await refreshRun();
  }),click('Variables',()=>inspect()));
}
function blockExtras(card,s,i,row){
  const menu=el('details','block-menu'),bar=el('div','controls wrap');
  menu.append(el('summary','','Block options'),bar);
  bar.append(click('Copy',()=>{clipboard=copy(flow.steps.slice(i,row.end+1));toast('Copied')}));
  if(s.type!=='approve')bar.append(click(s.disabled?'Enable':'Disable',()=>change(()=>{
    if(s.disabled)delete s.disabled;else s.disabled='yes';
  })));
  if(groupEnds[s.type])bar.append(click(folded.has(i)?'Expand group':'Fold group',()=>{
    if(folded.has(i))folded.delete(i);else folded.add(i);render();
  }));
  if(['transform','logic','switch','parallel','query','search','report','connection'].includes(s.type)){
    bar.append(input('Catch error as',s.catch||'',v=>{if(v)s.catch=v;else delete s.catch}));
  }
  const rows=topology(flow.steps);
  const destinations=flow.steps.flatMap((step,index)=>{
    if(!markers.has(step.type)||index>=i&&index<=row.end+1)return [];
    const prior=rows[index];
    const lane=step.type==='end_for'?'loop body':step.type==='else'||prior.otherwise===undefined?'If true':'Otherwise';
    return [[String(index),'Block '+((prior.opener??index)+1)+' · '+lane]];
  });
  if(i<flow.steps.length-1 && row.end<flow.steps.length-1)destinations.push([String(flow.steps.length),'End of workflow']);
  if(destinations.length){
    const move=input('Move to','',v=>{if(v)insert(i,Number(v))},['',...destinations.map(([value])=>value)],false,false);
    const options=move.querySelector('select').options;
    options[0].textContent='Choose destination';
    destinations.forEach(([,label],j)=>options[j+1].textContent=label);
    bar.append(move);
  }
  if(s.disabled)card.classList.add('muted-block');
  card.append(menu);
}
function applyFolds(rows){
  const blocks=document.querySelectorAll('#blocks .block');
  for(const index of folded){
    const end=rows[index]?.end;
    if(!(end>index))continue;
    for(let n=index+1;n<=end;n++){
      blocks[n].hidden=true;
      const previous=blocks[n].previousElementSibling;
      if(previous){
        previous.hidden=true;
        if(previous.classList.contains('add-nested')&&previous.previousElementSibling)previous.previousElementSibling.hidden=true;
      }
    }
  }
}
function visibleOutputs(index, fieldName){
  const paths=new Map([['now','Current time'],['input','Function input'],['event','Trigger data']]);
  const contexts=[], open=[];
  for(const [i,s] of flow.steps.entries()){
    if(s.type==='else' && open.at(-1)?.type==='if_else')open.at(-1).side='otherwise';
    if(s.type==='end_if'||s.type==='end_for')open.pop();
    contexts[i]=open.map(({id,side})=>id+':'+side);
    if(groupEnds[s.type])open.push({id:i,side:'body',type:s.type});
  }
  const current=contexts[index]||[];
  const inScope=i=>contexts[i].every((lane,j)=>current[j]===lane);
  const rows=topology(flow.steps);
  const add=(alias,label)=>{if(alias)paths.set(alias,label)};
  for(const [i,s] of flow.steps.entries()){
    if(s.disabled)continue;
    const loop=['for_each','repeat','until'].includes(s.type), end=rows[i].end;
    if(loop){
      if(current.includes(i+':body') || (index===i && fieldName==='field' && s.type==='until'))
        add(s.as,s.type==='for_each'?'Current item':'Current iteration');
      if(i<index && end<index && inScope(i)){
        add(s.as+'_results','One last result per iteration');
        add(s.as+'_iterations','Number of iterations');
        if(s.type==='until')add(s.as+'_matched','Whether the condition matched');
      }
    }else if(i<index && inScope(i)){
      add(s.as,definitions[s.type]?.[1]||'Block result');
      add(s.catch,'Caught error or empty on success');
      if(s.as && s.type==='wait_until')
        for(const key of ['matched','timed_out','checks','preview','value','refreshable'])add(s.as+'.'+key,'Wait Until result');
      if(s.as && s.type==='service' && s.action==='Verify Magnet restore')
        for(const key of ['integrity_ok','schema_ok','sample_present','matches_expectation','snapshot','bytes'])add(s.as+'.'+key,'Magnet restore drill');
      if(s.as && s.type==='plex_scan')
        for(const key of ['requested','item_verified','scan_completion_verified','state','verification'])add(s.as+'.'+key,'Plex scan result');
      if(s.as && s.type==='service' && s.action==='Recent downloads')
        for(const key of ['count','items','offset','limit','next_offset','truncated'])add(s.as+'.'+key,'Saved Magnet download history');
    }else if(fieldName==='field' && flow.steps[index]?.type==='until' && i>index && i<rows[index].end
             && contexts[i].length===current.length+1 && !groupEnds[s.type]){
      add(s.as,'Result from this loop body');
    }
  }
  const accepted=new Set([...paths.keys()].filter(k=>!k.includes('.')));
  function walk(obj,prefix,depth){
    if(depth>6)return;
    for(const [key,value] of Object.entries(obj)){
      if(paths.size>=160)return;
      const path=prefix+key;
      if(!prefix&&!accepted.has(key))continue;
      if(prefix)paths.set(path,String(value!==null&&typeof value==='object'?'…':value).slice(0,80));
      if(value && typeof value==='object')walk(value,path+'.',depth+1);
    }
  }
  walk(inspectData,'',0);return paths;
}
function inspect(){
  const panel=$('#debug-tools');panel.hidden=false;
  const field=lastField?.isConnected?lastField:null;
  const card=field?.closest('.block');
  const index=card?Number(card.dataset.index):flow.steps.length;
  const mode=field?.dataset.varMode;
  const title=field?.closest('label')?.firstChild?.textContent;
  panel.replaceChildren(click('Close',()=>panel.hidden=true),
    el('small','',mode&&mode!=='literal'?(title||'Selected field')+' · outputs available at this point':'Select a variable-compatible field to insert a result.'));
  for(const [path,value] of visibleOutputs(index,field?.dataset.fieldName))panel.append(click(path+(value?' · '+value:''),()=>{
    if(!lastField?.isConnected || (!lastField.dataset.varMode||lastField.dataset.varMode==='literal'))return toast('Select a variable-compatible field first.');
    const mode=lastField.dataset.varMode;
    if(mode==='path')lastField.value=path;
    else if(mode==='path-list'){
      const old=lastField.value.trim();lastField.value=old?old+', '+path:path;
    }else lastField.setRangeText('{{'+path+'}}',lastField.selectionStart,lastField.selectionEnd,'end');
    lastField.dispatchEvent(new Event('input'));panel.hidden=true;lastField.focus();
  }));
}
function traceRun(row){
  const cards=document.querySelectorAll('#blocks .block');
  for(const card of cards)card.classList.remove('executing','passed','failed-block');
  for(const line of row.log){
    const i=parseInt(line,10)-1;
    cards[i]?.classList.add(line.endsWith('failed')?'failed-block':'passed');
  }
  if(live(row))cards[parseInt(row.step,10)-1]?.classList.add('executing');
  const tools=$('#debug-tools');
  if(row.status==='waiting'){
    tools.hidden=false;
    tools.replaceChildren(el('small','','Waiting for your decision in Telegram.'));
  }else if(row.status==='stepping'){
    tools.hidden=false;
    tools.replaceChildren(el('b','',row.step),taskButton('Next',async()=>api('step',{run:row.id,confirm:true})),
      taskButton('Stop',async()=>api('stop',{run:row.id,confirm:true})));
  }else{
    tools.hidden=true;
    if(live(row))return;
    api('inspect',{run:row.id}).then(d=>{if(row.id===tracking)inspectData=d}).catch(()=>{});
  }
}
function manageHome(stats){
  const controls=$('#controls');controls.replaceChildren();
  for(const [key,label] of [['pause','Schedules'],['maintenance','Maintenance']]){
    const on=stats[key]==='yes';
    controls.append(taskButton(label+' · '+(key==='pause'?(on?'paused':'running'):(on?'on':'off')),async()=>{
      if(!confirm('Switch '+label.toLowerCase()+'? Existing jobs continue.'))return;
      await api('settings',{key,value:on?'no':'yes',confirm:true});await loadHome();
    }));
  }
  const retention=el('select');retention.setAttribute('aria-label','Retain recent runs');
  for(const n of [100,300,500,1000])retention.add(new Option(n+' recent runs',n));
  retention.value=stats.retention;
  retention.onchange=async()=>{if(confirm('Apply this history limit to the next completed run?'))await api('settings',{key:'retention',value:retention.value,confirm:true});else retention.value=stats.retention};
  controls.append(retention);
  const events=flows.flatMap(f=>(stats.flows[f.id]?.dates||[]).map(dt=>dt.slice(0,16).replace('T',' ')+' · '+f.name)).sort();
  $('#calendar').replaceChildren(el('h2','','Next scheduled times · @@site.timezone@@'),...events.map(v=>el('p','',v)));
  if(stats.pause==='yes'||stats.maintenance==='yes')$('#summary').textContent+=stats.pause==='yes'?' · Schedules paused':' · Maintenance active';
}
function decorate(card,info,f,stats){
  const o=f.options||{};
  card.dataset.find=[f.name,o.tags,sectionName(f),o.description].join(' ').toLowerCase();
  card.dataset.favorite=o.favorite||'no';card.dataset.enabled=String(f.enabled);
  info.firstChild.textContent=[o.favorite==='yes'?'★':'',o.icon,f.name].filter(Boolean).join(' ');
  const meta=[o.tags,o.description].filter(Boolean);
  if(meta.length)info.append(el('small','',meta.join(' · ')));
  if(!stats)return;
  if(stats.dates.length)info.append(el('small','','Next '+stats.dates[0].slice(0,16).replace('T',' ')));
  if(stats.count)info.append(el('small','',stats.success+'% success · '+stats.count+' runs · last '+stats.duration+'s'+(stats.failures?' · '+stats.failures+' consecutive failures':'')));
  if(stats.error)info.append(el('small','failed','Trigger error · '+stats.error));
  const links=flows.filter(x=>x.id!==f.id && (x.cron.endsWith(f.id)||x.steps.some(s=>s.target?.startsWith(f.id))));
  if(links.length)info.append(el('small','','Used by '+links.map(x=>x.name).join(', ')));
}
function filterHome(){
  const q=$('#find').value.trim().toLowerCase(),mode=$('#filter').value;
  for(const c of document.querySelectorAll('#automation-list .automation')){
    c.hidden=!c.dataset.find.includes(q)||(mode==='Favorites'&&c.dataset.favorite!=='yes')||
      (mode==='Enabled'&&c.dataset.enabled!=='true')||(mode==='Paused'&&c.dataset.enabled!=='false');
  }
  const filtering=!!q || mode!=='All';
  let total=0;
  for(const group of document.querySelectorAll('#automation-list > details')){
    const count=group.querySelectorAll('.automation:not([hidden])').length;
    total+=count;
    group.hidden=!count;
    group.firstChild.textContent=group.dataset.name+' · '+count;
    if(filtering){
      group.beforeFilter??=group.open;
      group.open=!!count;
    }else if(group.beforeFilter!==undefined){
      group.open=group.beforeFilter;
      delete group.beforeFilter;
    }
  }
  $('#no-matches').hidden=!!total || !flows.length;
}
function initWorkbench(){
  $('#find').oninput=$('#filter').onchange=filterHome;
  $('#redo').onclick=()=>{if(redo.length){undo.push(copy(flow));flow=redo.pop();render()}};
  $('#blocks').addEventListener('focus',e=>{
    if(e.target.matches('textarea,input[type=text],input:not([type])'))lastField=e.target;
  },true);
  draftReady=true;
}
