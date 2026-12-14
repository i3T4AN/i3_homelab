/* FROG / 01: deliberately low-resolution sprites, no images or network assets. */
(function (root) {
  'use strict';
  const ALIASES = {
    'ct-@@container.media@@':'media','ct-@@container.gateway@@':'gateway','ct-@@container.backup@@':'backup','ct-@@container.sentinal@@':'sentinal','ct-@@container.lapi@@':'lapi',
  };
  const NAMES = {
    proxmox:'Proxmox', linux:'Linux NUC', workstation:'Workstation', pi:'Raspberry Pi', mac:'Mac',
    media:'Media', gateway:'Gateway', backup:'Backups', sentinal:'Sentinal', lapi:'LAPI',
    router:'Router', switch:'Switch', jetkvm:'JetKVM',
  };
  const LABEL = {syncing:'Syncing telemetry',healthy:'Thriving',uneasy:'Uneasy',
    stressed:'Stressed',critical:'In recovery',unknown:'Telemetry uncertain'};

  function assess(snapshot, sentinal, disconnected = false) {
    if (!snapshot?.devices?.length) return {mood:'syncing',score:0,issues:['Syncing lab telemetry']};
    const flags = new Map();
    const put = (key, cost, text) => {
      if ((flags.get(key)?.cost ?? -1) < cost) flags.set(key,{cost,text});
    };
    const device = x => ALIASES[x] || x;
    const unitKey = s => String(s).toLowerCase().replace(/\.service\b/g,'')
      .replace(/ (has )?failed\.?$| inactive\.?$/g,'').trim();
    if (disconnected) {
      return {mood:'unknown',score:70,issues:['Dashboard disconnected; last readings may be stale']};
    }
    for (const d of snapshot.devices) {
      const id = device(d.id), name = NAMES[id] || d.name || id;
      if (!d.online || d.health === 'offline') {
        put(id+':reach',24,name+' offline');
        continue;
      }
      if (d.health === 'unknown') {
        put(id+':reach',12,name+' telemetry stale');
        continue;
      }
      for (const s of d.services || []) {
        if (s.status === 'failed') put(id+':'+unitKey(s.id),15,name+' · '+s.id+' failed');
      }
      for (const warning of d.warnings || []) {
        if (typeof warning !== 'string' || / is disconnected\.$/.test(warning)) continue;
        const key = unitKey(warning);
        const cost = /temperature/i.test(warning) ? 14 : /firewall/i.test(warning) ? 14 : 9;
        put(id+':'+key,cost,name+' · '+warning.replace(/\.$/,''));
      }
    }
    for (const d of snapshot.drives || []) {
      if (!d.offsite && d.device_online !== false && d.present === false) {
        put('drive:'+device(d.device_id)+':'+d.id,18,(d.label || d.name || 'Lab drive')+' disconnected');
      }
    }
    if (sentinal === false) put('sentinal:feed',12,'Sentinal health unavailable');
    if (sentinal?.devices) {
      for (const d of sentinal.devices) {
        const id = device(d.id), name = NAMES[id] || d.name || id;
        if (!d.online) {
          put(id+':reach',12,name+' · Sentinal report stale');
          continue;
        }
        for (const issue of d.issues || []) {
          if (typeof issue === 'string') put(id+':'+unitKey(issue),13,name+' · '+issue);
        }
      }
    }
    const items = [...flags.values()].sort((a,b) => b.cost - a.cost || a.text.localeCompare(b.text));
    const score = Math.max(10,100-items.reduce((n,issue) => n+issue.cost,0));
    const mood = !items.length && sentinal == null ? 'syncing' :
      !items.length ? 'healthy' : flags.size === 1 && flags.has('sentinal:feed') ? 'unknown' :
      score >= 77 ? 'uneasy' : score >= 49 ? 'stressed' : 'critical';
    return {mood,score,issues:items.map(issue => issue.text)};
  }

  const palettes = {
    healthy:['#082b26','#126347','#23a863','#64e492','#b1f7a9','#6effca','#28584b'],
    syncing:['#11233a','#23516c','#488996','#7dccc6','#bbf6de','#a2d7fc','#234760'],
    unknown:['#12263e','#24536a','#458599','#78b9c4','#afe2e5','#a3ddfc','#263b60'],
    uneasy:['#2f211b','#6a6334','#9d9b43','#d1cc68','#fbeb9b','#ffdc80','#604732'],
    stressed:['#3a1c25','#7b483a','#ae654c','#e79760','#ffcb98','#ff9c72','#683239'],
    critical:['#351727','#643344','#9c5260','#dc797e','#ffd0bd','#ff7297','#63324a'],
  };
  // Integer scan conversion keeps the handcrafted plates and silhouette crisp.
  function sprite(canvas, mood, blink = false) {
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const [shade,deep,base,light,shine,led,floor] = palettes[mood] || palettes.syncing;
    const low = mood === 'stressed' || mood === 'critical';
    const hurt = mood === 'critical';
    ctx.clearRect(0,0,80,54);
    function px(c,x,y,w=1,h=1) { ctx.fillStyle=c; ctx.fillRect(x,y,w,h); }
    function oval(c,x,y,rx,ry) {
      for(let v=-ry;v<=ry;v++) {
        const s=Math.floor(rx*Math.sqrt(Math.max(0,1-v*v/(ry*ry))));
        px(c,x-s,y+v,2*s+1,1);
      }
    }
    function poly(c, points) {
      const xs=points.map(p=>p[0]),ys=points.map(p=>p[1]);
      for(let y=Math.min(...ys);y<=Math.max(...ys);y++) for(let x=Math.min(...xs);x<=Math.max(...xs);x++) {
        let inside=false;
        for(let i=0,j=points.length-1;i<points.length;j=i++) {
          const [a,b]=points[i],[s,t]=points[j];
          if ((b>y)!==(t>y) && x<(s-a)*(y-b)/(t-b)+a) inside=!inside;
        }
        if(inside)px(c,x,y);
      }
    }
    // Tank rails, tiny floating telemetry, and a pixel reflection under the pet.
    px(floor,5,12,7); px(floor,5,12,1,6); px(floor,68,12,7); px(floor,74,12,1,6);
    px(floor,5,44,7); px(floor,5,39,1,6); px(floor,68,44,7); px(floor,74,39,1,6);
    [[10,31],[15,21],[23,6],[65,22],[67,34],[58,8],[72,27]].forEach(([x,y],i)=>px(i%3===0?led:floor,x,y));
    px(floor,24,49,32);px(floor,31,51,20);px(led,37,49,6);
    ctx.save();
    ctx.translate(-4,low?(hurt?5:3):0);
    // Feet, haunches, body, and two very frog-like eye bumps.
    oval(shade,22,38,9,8); oval(shade,58,38,9,8);
    oval(deep,22,38,7,6); oval(deep,58,38,7,6);
    poly(base,[[13,43],[16,39],[24,39],[29,44],[28,47],[15,47]]);
    poly(base,[[51,44],[56,39],[64,39],[67,43],[65,47],[52,47]]);
    px(light,16,43,6,2);px(light,58,43,6,2);
    px(shade,18,45,1,2);px(shade,22,45,1,2);px(shade,58,45,1,2);px(shade,62,45,1,2);
    oval(shade,40,32,23,15); oval(deep,40,31,21,14);
    oval(base,40,28,20,12);
    oval(deep,27,20,11,11); oval(deep,53,20,11,11);
    oval(base,28,20,9,10); oval(base,52,20,9,10);
    oval(light,40,28,18,8);
    oval(base,40,36,17,9); oval(light,40,35,13,6);
    poly(shine,[[30,33],[36,32],[47,32],[50,34],[47,38],[34,38],[30,36]]);
    px(base,35,29,2); px(base,43,29,2);
    // Warm, matched eyes. The frog's hardware now sits next to him.
    [28,52].forEach(x=>{
      oval(shade,x,19,8,7); oval(light,x,18,7,6);
      if(blink || hurt){
        px(shade,x-5,20,10,2);px(shade,x-6,18,2,3);
        if(hurt){px(led,x-1,22,3);px(deep,x-2,17,4);}
      }else{
        oval('#071b24',x+1,19,4,5);px(shine,x,16,2,2);px(led,x+3,21,1);
      }
    });
    px(deep,23,29,3); px(led,23,29,1);px(deep,56,30,2);px(led,57,30);
    px(shade,35,low?32:31,10);px(shade,33,low?33:30,2);px(shade,45,low?33:30,2);
    // Mottling and plating give the same character different, recoverable wear.
    [[19,32],[21,35],[25,37],[53,38],[58,35],[49,41],[29,41],[34,42],[45,42]]
      .forEach(([x,y],i)=>px(i%3===0?light:deep,x,y,i%3===0?2:1));
    px(deep,38,39,5);px(led,39,39,2);
    if(mood==='uneasy'){px('#80b9ed',17,23,1,2);px('#80b9ed',16,25,2,2);}
    if(low){ px('#627aa5',16,27,2,2);px('#996f87',19,30,3,2);px('#a9bdd4',23,34,7,2);px('#e0e9ec',25,33,3,4); }
    if(hurt){px(led,59,33,2,2);px(shade,57,37,5,2);px('#ffc2c1',60,36,2);px(led,24,25,2);}
    ctx.restore();
    // An old matte-black ThinkPad: chunky bezel, terminal, red TrackPoint.
    px('#090d13',50,49,27,2);
    poly('#111621',[[55,30],[73,30],[75,32],[75,44],[54,44],[54,32]]);
    px('#667383',56,30,17);px('#465365',54,32,1,11);
    px('#050a12',56,32,17,10);px('#122b2e',57,33,15,8);
    px('#234749',57,33,15);px('#71ebae',58,35,2);px('#71ebae',60,36,1);
    px(led,63,36,4);px('#417e78',58,38,8);px('#aad9d2',69,38,2);
    px('#38414b',55,43,19);px('#6d7882',56,43,3);
    poly('#3b4655',[[54,44],[74,44],[78,49],[49,49]]);
    poly('#171e29',[[55,45],[73,45],[75,48],[52,48]]);
    [55,58,61,64,67,70,73].forEach(x=>px('#515d69',x,45,2));
    px('#515d69',54,47,6);px('#515d69',68,47,7);
    px('#fb484e',64,46,2,2);px('#ff8480',64,46);
    px('#77848d',50,49,26);px('#111822',51,50,24);
    px('#79d79c',73,49);
  }

  if (typeof module !== 'undefined' && module.exports) module.exports={assess,sprite};
  if (!root?.document) return;
  const el = id => root.document.getElementById(id);
  const tank=el('frog-tank');
  if (!tank) return;
  let snapshot, report, broken=false, loading=false, fetched=0, serial=0, key='', lines=[], index=0, mood='syncing';
  const canvas=el('frog-sprite'), ticker=el('frog-ticker'), scroll=el('frog-scroll');
  function showLine() {
    const line=lines[index%lines.length] || 'All systems hopping';
    ticker.classList.remove('scroll');
    scroll.textContent=line;
    const distance=scroll.scrollWidth-ticker.clientWidth;
    if(distance>2) {
      ticker.style.setProperty('--crawl-end',(-distance-4)+'px');
      void ticker.offsetWidth;
      ticker.classList.add('scroll');
    }
  }
  function render() {
    const next=assess(snapshot,report,broken);
    const nextKey=next.mood+'|'+next.score+'|'+next.issues.join('|');
    if(key===nextKey) return;
    key=nextKey; mood=next.mood;
    lines=next.issues.length ? next.issues : [mood==='syncing'?'Syncing Sentinal…':'All systems hopping'];
    index=0;
    tank.dataset.mood=mood;
    tank.querySelectorAll('i').forEach((x,i)=>x.classList.toggle('lit',i<Math.ceil(next.score/25)));
    sprite(canvas,mood);
    el('frog-label').textContent='Cyber frog: '+LABEL[mood]+'. '+lines[0]+'. Show health details.';
    el('frog-condition').textContent=LABEL[mood];
    el('frog-issues').replaceChildren(...lines.map(issue=>{
      const li=root.document.createElement('li');li.textContent=issue;return li;
    }));
    showLine();
  }
  tank.addEventListener('click',()=>{
    const open=tank.getAttribute('aria-expanded')!=='true';
    tank.setAttribute('aria-expanded',String(open));el('frog-details').hidden=!open;
  });
  root.document.addEventListener('click',e=>{
    if(tank.parentNode.contains(e.target))return;
    tank.setAttribute('aria-expanded','false');el('frog-details').hidden=true;
  });
  root.document.addEventListener('keydown',e=>{
    if(e.key==='Escape'&&tank.getAttribute('aria-expanded')==='true'){
      tank.setAttribute('aria-expanded','false');el('frog-details').hidden=true;tank.focus();
    }
  });
  root.setInterval(()=>{
    if(root.document.hidden || !tank.getClientRects().length) return;
    if(lines.length>1 || ticker.classList.contains('scroll')){index++;showLine();}
    const reduced=root.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if(!reduced && ['healthy','uneasy'].includes(mood)){
      sprite(canvas,mood,true);root.setTimeout(()=>sprite(canvas,mood),180);
    }
  },5600);
  root.LabFrog={
    update(data) {
      snapshot=data;broken=false;render();
      if(loading || Date.now()-fetched<30000) return;
      const run=serial;
      loading=true;fetched=Date.now();
      root.fetch('/command/sentinal/api/health',{credentials:'same-origin', cache:'no-store'})
        .then(r=>{if(!r.ok) throw new Error('Sentinal unavailable');return r.json();})
        .then(data=>{if(!Array.isArray(data.devices)) throw new Error('Missing Sentinal health');if(run===serial)report=data;})
        .catch(()=>{if(run===serial)report=false;})
        .finally(()=>{if(run===serial){loading=false;render();}});
    },
    stale(){broken=true;render();},
    reset(){serial++;loading=false;fetched=0;report=undefined;snapshot=undefined;broken=false;render();
      tank.setAttribute('aria-expanded','false');el('frog-details').hidden=true;},
  };
  render();
})(typeof window==='undefined'?undefined:window);
