"""Small private Telegram panels. Never include execution logs or credentials."""
from datetime import datetime
from zoneinfo import ZoneInfo

ZONE=ZoneInfo('@@site.timezone@@')
COMMANDS={
    'menu':'🏠 Lab dashboard', 'health':'🩺 Device health', 'devices':'🖥 Device details',
    'storage':'💽 Free disk space', 'jobs':'⚙️ Active and recent jobs',
    'failures':'🔎 Failed runs in the last day', 'schedule':'🗓 Upcoming runs',
    'approvals':'🔐 Review pending approvals', 'automations':'⚡ Run Telegram workflows',
    'help':'💡 How to use this bot',
}
STATES={'online':'🟢','offline':'🔴','unknown':'⚪'}
RESULTS={'success':'✅','failed':'❌','waiting':'🔐','running':'🟢','paused':'⏸',
         'queued':'⏳','stopped':'⏹','interrupted':'⚠️','skipped':'⏭'}


def button(text,data):
    return {'text':text[:60],'callback_data':data}


def triggers(store):
    return sorted((f for f in store.request({'op':'list'},'bot')
                   if f['enabled'] and f['cron'].startswith('telegram:')),
                  key=lambda f:(f.get('options',{}).get('folder',''),f['name'].casefold()))


def commands(store):
    entries=[dict(command=k,description=v) for k,v in COMMANDS.items()]
    for flow in triggers(store):
        entries.append(dict(command=flow['cron'][9:],description=label(flow)[:100]))
    return entries[:100]


def label(flow):
    return (flow.get('options',{}).get('icon') or '▶️')+' '+flow['name']


def launch(flow,compact=False):
    text=label(flow)
    if not compact:text+=' · /'+flow['cron'][9:]
    return button(text,f"run:{flow['id']}:{flow['rev']}")


def pairs(items):
    return [items[i:i+2] for i in range(0,len(items),2)]


def volumes(node):
    if node.get('state')!='online':return []
    lines=[]
    for mount,v in node.get('volumes',{}).items():
        free,total=v.get('free'),v.get('total')
        if not isinstance(free,(int,float)) or not total:continue
        lines.append((free/total,f"{mount} · {free/1e9:.1f} GB free ({free/total:.0%})"))
    return sorted(lines)


def telemetry(name):
    import engine
    names=engine.monitors.DEVICE_NAMES
    if name in ('health','devices'):
        health=engine.lapi('lab','health')
        if name=='health':
            groups=engine.monitors.health_summary(health,structured=True)['groups']
            icons={'Online':'🟢','Offline':'🔴','Issues':'🟠','Unknown':'⚪'}
            return '🩺 Lab health\n\n'+'\n\n'.join(
                f"{icons[k]} {k} ({len(groups[k])})\n"+', '.join(groups[k])
                for k in ('Offline','Issues','Unknown','Online') if groups[k]),[[button('🖥 Devices','devices')]]
        items=[]
        for key,label_text in names.items():
            d=health.get(key,{})
            mark='🟠' if d.get('failed') or d.get('incomplete') else STATES.get(d.get('state'),'⚪')
            items.append(button(mark+' '+label_text,'device:'+key))
        return '🖥 Select a device\n🟢 Online   🟠 Issues   🔴 Offline   ⚪ Unknown',pairs(items)
    metrics=engine.lapi('lab','metrics')
    if name=='storage':
        disks=volumes(metrics.get('proxmox',{}))
        text='\n'.join(('🟠 ' if frac<.1 else '🟢 ')+line for frac,line in disks[:14])
        return '💽 Proxmox storage\n\n'+(text or 'No current measurements.'),[[button('🖥 Other devices','devices')]]
    key=name.split(':')[1]
    d=metrics.get(key,{})
    state=d.get('state','unknown')
    lines=[f"{STATES.get(state,'⚪')} {names[key]} · {state}"]
    if d.get('age_s') is not None:lines.append(f"Sample age · {d['age_s']}s")
    if state=='online':
        if d.get('uptime') is not None:
            days,hours=divmod(int(d['uptime']//3600),24)
            lines.append(f"⏱ Uptime · {days}d {hours}h")
        if d.get('temperature') is not None:lines.append(f"🌡️ {d['temperature']:.1f} °C")
        lines.extend('💽 '+line for _,line in volumes(d)[:8])
    return '\n'.join(lines),[[button('‹ Devices','devices')]]


def jobs(store,name):
    if name=='failures':
        with store.lock:
            entries=store.db.execute("""SELECT id,name,status,started FROM runs
              WHERE status IN ('failed','interrupted') AND started>=strftime('%s','now')-86400
              ORDER BY started DESC LIMIT 12""").fetchall()
        title='🔎 Failures · last 24h'
        other=button('⚙️ Jobs','jobs')
    else:
        entries=store.request({'op':'history'},'bot')[:10]
        title='⚙️ Active & recent jobs'
        other=button('🔎 Failures','failures')
    lines=[f"{RESULTS.get(j['status'],'•')} #{j['id']} · {j['name']}\n{datetime.fromtimestamp(j['started'],ZONE):%H:%M} · {j['status']}" for j in entries]
    return title+' · @@site.timezone@@\n\n'+('\n\n'.join(lines) or 'No matching runs in history.'),[[other,button('🔐 Approvals','approvals')]]


def schedule(store):
    import planning,engine
    now=datetime.now(ZONE)
    dates=[]
    with store.lock:
        paused=store.setting('pause')=='yes'
        maintenance=store.setting('maintenance')=='yes'
        flows=store.all()
    for f in flows:
        if not f['enabled']:continue
        slots=planning.calendar(f,now,engine.cron,engine.due)
        if slots:dates.append((slots[0],f['name']))
    lines=[f"{datetime.fromisoformat(t):%a %H:%M} · {name}" for t,name in sorted(dates)[:12]]
    title='🗓 Next scheduled runs · @@site.timezone@@'
    if paused:title+='\n⏸ Schedules paused'
    if maintenance:title+='\n🛠 Maintenance active'
    return title+'\n\n'+('\n'.join(lines) or 'No clock schedules.'),[]


def render(store,name,page=0):
    rows=[]
    if name=='menu':
        flows=store.request({'op':'list'},'bot')
        jobs_now=store.request({'op':'jobs'},'bot')
        waiting=sum(j['status']=='waiting' for j in jobs_now)
        title=(f"🏠 Homelab · i3mation\n\n⚡ {sum(f['enabled'] for f in flows)} enabled   "
               f"⚙️ {len(jobs_now)-waiting} active   🔐 {waiting} waiting")
        rows=[[button('🩺 Lab health','health'),button('🖥 Devices','devices')],
              [button('💽 Storage','storage'),button('🗓 Schedule','schedule')],
              [button('⚙️ Jobs','jobs'),button('🔎 Failures','failures')],
              [button(f'🔐 Approvals ({waiting})','approvals'),button('⚡ Automations','automations')]]
        quick=[launch(f,True) for f in triggers(store) if f.get('options',{}).get('favorite')=='yes']
        if quick:
            title+='\n\n⭐ Favorite automations below run with one tap.'
            rows.extend(pairs(quick[:4]))
        rows.append([button('💡 Help','help')])
    elif name=='help':
        title=('💡 Using your lab bot\n\nTap an automation to run it, or type its /command followed by input. '
               'Use /devices for individual readings and /schedule for upcoming clock triggers.\n\n'
               '🔐 Use /approvals for fresh decision buttons. Older buttons then stop working. '
               'A typed yes or no never grants approval.\n\n⭐ Mark a Telegram automation as a favorite in Builder for quick access.')
    elif name in ('health','devices','storage') or name.startswith('device:'):
        try:title,rows=telemetry(name)
        except Exception:title='⚠️ Current measurements unavailable. Try refreshing.'
    elif name in ('jobs','failures'):title,rows=jobs(store,name)
    elif name=='schedule':title,rows=schedule(store)
    elif name in ('approvals','automations'):
        if name=='approvals':
            with store.lock:
                items=[button(f"🔐 #{run} · {job.args[2]['name']}",f'review:{run}')
                       for run,job in store.jobs.items() if job.state=='waiting' and hasattr(job,'message')]
            title='🔐 Choose a request for fresh buttons.' if items else '✅ No pending approvals.'
        else:
            items=[launch(f) for f in triggers(store)]
            title='⚡ Tap to run, or send the command with input.' if items else 'No Telegram triggers yet. Enable one in Builder.'
        page=min(page,max(0,(len(items)-1)//8))
        rows.extend([item] for item in items[page*8:page*8+8])
        nav=[]
        if page:nav.append(button('‹ Previous',f'{name}:{page-1}'))
        if (page+1)*8<len(items):nav.append(button('Next ›',f'{name}:{page+1}'))
        if nav:rows.append(nav)
    else:raise ValueError('Unknown view')
    footer=[button('🏠 Menu','menu')] if name!='menu' else []
    if name!='help':footer.append(button('🔄 Refresh',name+(':'+str(page) if page else '')))
    rows.append(footer)
    return title[:1900],rows
