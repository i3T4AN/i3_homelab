'use strict';
const shells = (() => {
  let bearer='', devices={}, health={}, targets=[], active=null, busy=false;
  const host=$('host'), screen=$('screen');
  const status=(text,cls='')=>{
    $('shellState').textContent=text;
    $('shellState').className=cls;
  };
  const send=(op,fields={})=>api({op,...fields},'terminal',bearer).then(v=>v.result);
  function controls(){
    host.disabled=busy||!!active;
    $('openShell').hidden=!!active;
    $('openShell').disabled=busy||!host.value;
    $('disconnect').hidden=!active;
    $('disconnect').disabled=busy;
    $('keys').hidden=screen.hidden=!active;
    $('idle').hidden=!!active;
    const device=devices[host.value];
    $('selection').textContent=device?[device.name,device.ct?'CT'+device.ct:'',device.lan].filter(Boolean).join(' · '):'';
    $('selection').hidden=!device;
    $('address').textContent=active?host.value:'';
    $('privilege').hidden=!(devices[host.value]?.ct||host.value==='proxmox');
    $('example').textContent='lapi '+(host.value||'lab')+' shell';
  }
  function registry(nodes,samples){
    devices=nodes; health=samples;
    const selected=host.value;
    host.replaceChildren(new Option('Choose a device',''));
    $('shellCount').textContent=targets.length+' devices';
    for(const id of targets){
      const d=devices[id];
      if(!d)continue;
      const label=id+(d.ct?' · CT'+d.ct:'');
      host.add(new Option(label+(health[id]?.state==='online'?'':' · '+health[id]?.state),id));
      const row=document.querySelector('[data-device="'+id+'"]');
      if(!row||row.querySelector('button'))continue;
      const button=element('button','Open shell →');
      button.onclick=()=>{
        tab('shells');
        if(active||busy){
          if(host.value!==id)showError(Error('Disconnect the current shell before switching devices.'));
          else active?.term.focus();
          return;
        }
        host.value=id;
        controls();
        host.focus();
      };
      row.append(button);
    }
    host.value=selected;
    controls();
  }
  async function unlock(code,key){
    try{
      bearer=key||(await api({code,terminal:true},'login')).result;
      if(!token)return lock();
      targets=await send('list');
      registry(devices,health);
      status('Disconnected');
    }catch(e){ status('Shells unavailable · Lock and unlock to retry','offline'); }
  }
  function layout(){
    if(!active||$('shells').hidden||document.hidden)return;
    active.fit.fit();
    active.term.focus();
  }
  function dispose(s,message){
    if(active!==s)return;
    active=null;
    s.term?.dispose();
    screen.replaceChildren();
    controls();
    status(message);
  }
  async function disconnect(){
    const s=active;
    if(!s||busy)return;
    s.closing=true;
    busy=true; controls();
    try{
      await send('close',{id:s.id});
      dispose(s,'Disconnected');
    }catch(e){status('Close failed · Lock to end the session','offline');}
    finally{busy=false;controls();}
  }
  async function read(s){
    let cursor=0;
    while(active===s){
      if(document.hidden||$('shells').hidden){
        await new Promise(resolve=>setTimeout(resolve,800));
        continue;
      }
      const r=await send('read',{id:s.id,cursor});
      if(active!==s||s.closing)return;
      if(r.reset)s.term.reset();
      if(r.data){
        s.term.write(Uint8Array.from(atob(r.data),c=>c.charCodeAt(0)));
        s.ready=!s.failed;
        if(s.ready)status('Connected · '+s.target,'online');
      }
      cursor=r.cursor;
      if(r.closed){
        busy=true; controls();
        await send('close',{id:s.id}).catch(()=>{});
        busy=false;
        dispose(s,'Session ended');
        return;
      }
    }
  }
  function input(s,text){
    if(!s?.ready||s.closing||busy)return;
    const bytes=new TextEncoder().encode(text);
    for(let i=0;i<bytes.length;i+=2048){
      const data=btoa(String.fromCharCode(...bytes.subarray(i,i+2048)));
      s.queue=s.queue.then(()=>{
        if(active===s&&s.ready&&!s.closing)return send('input',{id:s.id,data});
      }).catch(()=>{
        if(active===s){
          s.ready=false;
          s.failed=true;
          status('Input interrupted · Disconnect before retrying','offline');
        }
      });
    }
  }
  async function connect(event){
    event.preventDefault();
    if(active||busy||!host.value)return;
    busy=true;
    const s={target:host.value,queue:Promise.resolve(),ready:false};
    active=s;
    controls();
    status('Connecting…');
    try{
      s.term=new Terminal({cursorBlink:true,fontSize:14,fontFamily:'Menlo, monospace',
        theme:{background:'#090a10',foreground:'#f4f3fc',cursor:'#bf9aff'}});
      s.fit=new FitAddon.FitAddon();
      s.term.loadAddon(s.fit);
      s.term.open(screen);
      layout();
      const dimensions=()=>({cols:Math.max(20,s.term.cols),rows:Math.max(5,s.term.rows)});
      const result=await send('open',{target:s.target,...dimensions()});
      if(active!==s)return;
      s.id=result.id;
      s.term.onData(text=>input(s,text));
      s.term.onResize(()=>send('resize',{id:s.id,...dimensions()}).catch(()=>{}));
      read(s).catch(()=>{
        if(active===s&&!s.closing){
          s.ready=false;
          status('Session interrupted · Lock and unlock to reconnect','offline');
        }
      });
    }catch(e){
      dispose(s,'Unable to connect · Lock and unlock if expired');
    }finally{busy=false;controls();}
  }
  async function lock(){
    const key=bearer;
    bearer='';
    if(active)dispose(active,'Disconnected');
    if(key)await api({},'logout',key,true);
  }
  host.onchange=controls;
  $('connect').onsubmit=connect;
  $('disconnect').onclick=disconnect;
  $('keys').onclick=e=>{
    const value={interrupt:'\x03',tab:'\t',esc:'\x1b',up:'\x1b[A',down:'\x1b[B'}[e.target.dataset.key];
    if(value){input(active,value);active?.term.focus();}
  };
  $('showTools').onclick=()=>{
    tab('setup');
    $('shellGuide').open=true;
    $('shellGuide').scrollIntoView();
  };
  new ResizeObserver(layout).observe(screen);
  document.addEventListener('visibilitychange',layout);
  window.addEventListener('pagehide',()=>lock().catch(()=>{}));
  return {registry,unlock,lock,layout};
})();
