"""Trigger checks and local calendar. Never perform network reads under the scheduler lock."""
from datetime import timedelta
import json
import math
import re
import threading
import time
import actions
import monitors
from checks import thermal_sample,valid_sensor

WATCHES=['Device online','Device offline','Service change','Storage %','Temperature C','Backup completed',
         'Backup failed','Download completed','Media imported','Drive connected','Sentinal incident',
         'Git changed','File changed','Variable changed','Startup','Sunrise','Sunset']



THERMAL_LOCK=threading.Lock()
THERMAL_CACHE={"devices":{},"expires":0,"checking":False}


def thermal_inventory(metrics):
    sensors={}
    for device,row in metrics.items():
        readings=row.get("thermal_sensors")
        if row.get("state")!="online" or not isinstance(readings,dict):
            continue
        named={k:v["label"] for k,v in readings.items() if valid_sensor(k) and k!="aggregate"
               and isinstance(v,dict) and isinstance(v.get("label"),str)}
        if named:sensors[device]=named
    return sensors


def thermal_catalog():
    """Refresh names outside the scheduler lock; stale names never count as readings."""
    with THERMAL_LOCK:
        if time.monotonic()>=THERMAL_CACHE["expires"] and not THERMAL_CACHE["checking"]:
            THERMAL_CACHE["checking"]=True
            def load():
                try:
                    from engine import lapi
                    sensors=thermal_inventory(lapi("lab","metrics"))
                except Exception:sensors=None
                with THERMAL_LOCK:
                    if sensors is not None:THERMAL_CACHE["devices"]=sensors
                    THERMAL_CACHE.update(expires=time.monotonic()+60,checking=False)
            threading.Thread(target=load,daemon=True,name="thermal-sensor-catalog").start()
        return THERMAL_CACHE["devices"]

def validate_options(flow,cron):
    o=flow.get('options',{})
    keys={'description','tags','folder','icon','favorite','extra','window','exclude','overlap','watch','target','threshold','dwell_seconds','recovery_threshold','sensor'}
    if not isinstance(o,dict) or o.keys()-keys or not all(isinstance(v,str) and len(v)<=500 for v in o.values()):
        raise ValueError('Invalid workflow settings')
    if o.get('watch') and o['watch'] not in WATCHES:raise ValueError('Choose a trigger')
    if o.get('sensor') and not valid_sensor(o['sensor']):
        raise ValueError('Choose the device aggregate or a named thermal sensor ID')
    if o.get('watch') in ('Temperature C','Storage %'):
        threshold=float(o.get('threshold') or 85)
        clear=float(o.get('recovery_threshold') or threshold)
        dwell=float(o.get('dwell_seconds') or 0)
        lo,hi=(-20,125) if o['watch']=='Temperature C' else (0,100)
        if not all(math.isfinite(n) for n in (threshold,clear,dwell)) or not lo<=clear<=threshold<=hi or not 0<=dwell<=86400:
            raise ValueError('Use a valid threshold, recovery threshold and dwell')
        from monitors import DEVICE_NAMES
        host,sep,mount=o.get('target','').partition(':')
        if host not in DEVICE_NAMES or (o['watch']=='Storage %' and not (sep and mount.startswith('/'))) or (o['watch']=='Temperature C' and sep):
            raise ValueError('Choose a known device or a device and mount')
    if o.get('window') and not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d-(?:[01]\d|2[0-3]):[0-5]\d',o['window']):
        raise ValueError('Use HH:MM-HH:MM')
    if o.get('exclude') and not re.fullmatch('[0-6](,[0-6])*',o['exclude']):raise ValueError('Exclude days 0–6 separated by commas')
    extra=o.get('extra','').splitlines()
    if len(extra)>4:raise ValueError('Use up to four extra schedules')
    for spec in extra:cron(spec)
    if isinstance(flow.get('steps'),list) and any(isinstance(s,dict) and s.get('type')=='backup' for s in flow['steps']):
        if extra or o.get('watch') or (flow['cron']=='webhook' or flow['cron'].startswith('telegram:')):raise ValueError('Full backup uses a single schedule')


def allowed(flow,now):
    opt=flow.get('options',{})
    if now.strftime('%w') in opt.get('exclude','').split(','):return False
    if not opt.get('window'):return True
    start,end=opt['window'].split('-')
    t=now.strftime('%H:%M')
    return start<=t<=end if start<=end else t>=start or t<=end


def times(flow):
    return [s for s in [flow['cron'],*flow.get('options',{}).get('extra','').splitlines()]
            if s and not s.startswith(('event:','telegram:')) and s!='webhook']


def calendar(flow,now,parse,due):
    dates=[]
    for spec in times(flow):
        minutes,hours=parse(spec)[:2]
        start=now.replace(second=0,microsecond=0)
        if set(flow.get('options',{}).get('exclude','').split(','))>=set("0123456"):continue
        for offset in range(370):
            day=start+timedelta(days=offset)
            if day.strftime('%w') in flow.get('options',{}).get('exclude',''):continue
            if not due(spec,day.replace(hour=min(hours),minute=min(minutes))):continue
            if offset>1 and flow.get('options',{}).get('window') and not any(
                    allowed(flow,day.replace(hour=h,minute=m)) for h in hours for m in minutes):break
            for h in sorted(hours):
                for m in sorted(minutes):
                    dt=day.replace(hour=h,minute=m)
                    if dt>now and allowed(flow,dt):
                        dates.append(dt.isoformat(timespec='minutes'))
                        break
                else:continue
                break
            else:continue
            break
    return sorted(dates)


def sun(now,coords,rise):
    lat,lon=map(float,(coords or '@@site.coordinates@@').split(','))
    if not (-89<lat<89 and -180<=lon<=180):raise ValueError('Use latitude,longitude')
    g=2*math.pi*(now.timetuple().tm_yday-1)/365
    eq=229.18*(.000075+.001868*math.cos(g)-.032077*math.sin(g)-.014615*math.cos(2*g)-.040849*math.sin(2*g))
    decl=.006918-.399912*math.cos(g)+.070257*math.sin(g)-.006758*math.cos(2*g)+.000907*math.sin(2*g)-.002697*math.cos(3*g)+.00148*math.sin(3*g)
    phi=math.radians(lat)
    angle=math.degrees(math.acos(math.cos(math.radians(90.833))/(math.cos(phi)*math.cos(decl))-math.tan(phi)*math.tan(decl)))
    return round(720-4*lon-eq+now.utcoffset().total_seconds()/60+(-4 if rise else 4)*angle)


def signal(opts,call,now,variable):
    kind=opts['watch']
    name=opts.get('target','')
    threshold=float(opts.get('threshold') or 85)
    if kind.startswith('Device '):return call('lab','health')[name]['state']==kind.split()[1]
    if kind=='Service change':
        row=call(name,'status')
        return row.get('unit',row)['ActiveState']
    if kind in ('Temperature C','Storage %','Drive connected'):
        host,_,mount=name.partition(':')
        data=call('lab','metrics')[host]
        if data['state']!='online':raise ValueError('No current sample')
        if kind=='Temperature C':
            _,value=thermal_sample(data,opts.get("sensor") or "aggregate")
            if value is None:raise ValueError("No temperature sample for selected sensor")
            return value>=threshold
        if kind=='Drive connected':return mount in data['volumes']
        volume=data['volumes'][mount]
        return volume['used']*100/volume['total']>=threshold
    if kind=='Backup completed':return call('backup','verify')['completed']
    if kind=='Backup failed':return sorted(v['created'] for v in call('backup','jobs') if v['state'] in ('partial','failed'))
    if kind=='Media imported':return sorted(k for k,v in call('plex','alert_probe').items() if v[0])
    if kind=='Download completed':
        import lab_blocks
        result=lab_blocks.lapi('qbit_queue',dict(category='all',state='completed'),True)
        return [row['name'] for row in result['items']]
    if kind=='Sentinal incident':return sorted(k for k,v in monitors.probe('sentinal',call,now).items() if v[0] is False)
    if kind=='Git changed':return call('repo','revision')['main']
    if kind=='Variable changed':return variable(name)
    if kind=='File changed':return actions.file_path(name).stat().st_mtime_ns
    raise ValueError('Invalid trigger')


def threshold_measurement(opts,call):
    host,_,mount=opts["target"].partition(":")
    data=call("lab","metrics")[host]
    age=data.get("age_s")
    if data.get("state")!="online" or (age is not None and not 0<=age<=180):
        raise ValueError("No fresh threshold sample")
    if opts["watch"]=="Temperature C":
        _,value=thermal_sample(data,opts.get("sensor") or "aggregate")
        if value is None:raise ValueError("No temperature sample for selected sensor")
    else:
        disk=data["volumes"][mount]
        value=disk["used"]*100/disk["total"]
    if type(value) not in (int,float) or not math.isfinite(value):
        raise ValueError("No numeric threshold sample")
    return value


def threshold_state(opts,previous,value,stamp):
    threshold=float(opts.get("threshold") or 85)
    clear=float(opts.get("recovery_threshold") or threshold)
    dwell=float(opts.get("dwell_seconds") or 0)
    watch=previous if isinstance(previous,dict) else {"active":previous is True,"arm":previous is False}
    high=value>=threshold
    if watch.get("active") and value>=clear:
        return {"active":True,"arm":False,"since":None,"at":stamp},False
    if not high:
        return {"active":False,"arm":True,"since":None,"at":stamp},False
    start=watch.get("since")
    if not isinstance(start,(int,float)) or not 0<=stamp-watch.get("at",stamp)<=150:
        start=stamp
    armed=bool(watch.get("arm"))
    fired=armed and stamp-start>=dwell
    return {"active":fired,"arm":armed and not fired,"since":start,"at":stamp},fired

def changed(old,new):
    if isinstance(new,bool):return new and old is False
    if isinstance(new,list):return any(v not in old for v in new)
    return old!=new and new is not None


def watch(store,ident,rev,flow,now,call):
    opt=flow['options']
    try:
        threshold=opt["watch"] in ("Temperature C","Storage %")
        value=threshold_measurement(opt,call) if threshold else signal(opt,call,now,lambda name:store.shared(name))
        key='watch.'+str(rev)
        with store.lock,store.db:
            row=store.db.execute('SELECT rev FROM flows WHERE id=?',(ident,)).fetchone()
            if not row or row[0]!=rev or store.setting('pause')=='yes':return
            last=store.db.execute("SELECT value FROM variables WHERE flow=? AND key=?",(ident,key)).fetchone()
            prior=json.loads(last[0]) if last else None
            if threshold:
                saved,fired=threshold_state(opt,prior,value,now.timestamp())
                event=dict(trigger=opt['watch'],value=True,measurement=value,target=opt.get('target'))
                if opt["watch"]=="Temperature C":
                    event["sensor"]=opt.get("sensor") or "aggregate"
            else:
                saved=value
                fired=last is not None and changed(prior,value)
                event=dict(trigger=opt['watch'],value=value)
            store.db.execute("INSERT OR REPLACE INTO variables VALUES(?,?,?)",(ident,key,json.dumps(saved)))
            if fired and allowed(flow,now):
                store.dispatch(ident,flow,'watch',event)
    except Exception as exc:
        with store.lock,store.db:
            store.db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('error.'+ident,type(exc).__name__+' · '+now.isoformat(timespec='minutes')))
    else:
        with store.lock,store.db:store.db.execute('DELETE FROM settings WHERE key=?',('error.'+ident,))
    finally:
        with store.lock:store.watching.discard(ident)
