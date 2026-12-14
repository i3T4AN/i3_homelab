"""Translate names to bounded management operations. No client supplies SSH arguments."""
import json
import math
import re
import subprocess
import threading
import time

from registry import APPS, NODES, GUESTS, UNITS, RESTART, TAIL, ALIASES

VERSION = '1.4.0'
OPS = {
    'registry':'lab · inventory, aliases and capabilities',
    'metrics':'lab · collected sensor, uptime and filesystem data',
    'updates':'Proxmox or guest · cached APT candidates',
    'health':'lab · compact device summary',
    'status':'device or service · measurements or live unit state',
    'storage':'device or service · mounts and disks',
    'services':'device · collected service states',
    'uptime':'device · uptime in seconds',
    'guests':'proxmox · current containers and VMs',
    'jobs':'backup · latest 15 jobs',
    'verify':'backup · published snapshots and reporter freshness, metadata only',
    'reports':'sentinal · reporter checks',
    'alert_probe':'runner/operator only · fixed Plex, WARP and off-site alert data',
    'search':'i3 · offline i3nternet archive and saved-page search',
    'revision':'repo · private origin main SHA',
    'release':'app · compare deployed server.py with private origin main',
    'logs':'service · last 30 journal entries (operator)',
    'restart':'magnet, tv, i3, i3mation or sentinal · restart and check (operator, confirm)',
}
LOCK = threading.Lock()
CACHE = {}
SLOTS = threading.BoundedSemaphore(4)



THERMAL_ID=re.compile(r'(?:thermal/[a-z0-9_-]{1,32}|hwmon/[a-z0-9_-]{1,32}/[a-f0-9]{12}/temp[1-9][0-9]{0,2})')


def thermal_readings(data):
    source=data.get('thermal_sensors')
    if not isinstance(source,dict):
        return {}
    result={}
    for ident,row in list(source.items())[:48]:
        if not isinstance(ident,str) or not THERMAL_ID.fullmatch(ident) or not isinstance(row,dict):
            continue
        label=row.get('label',ident)
        if not isinstance(label,str):label=ident
        label=' '.join(''.join(c for c in label[:144] if c.isprintable()).split())[:72] or ident
        value=row.get('celsius')
        valid=type(value) in (int,float) and -40<=value<150 and math.isfinite(value)
        result[ident]=dict(label=label,celsius=value if valid else None)
    return result

def bridge(key):
    args = ['ssh','-F','/dev/null','-T','-i','/etc/lapi/identity',
            '-oBatchMode=yes','-oIdentitiesOnly=yes','-oConnectTimeout=4',
            '-oStrictHostKeyChecking=yes','-oUserKnownHostsFile=/etc/lapi/known_hosts',
            '-oControlMaster=auto','-oControlPersist=45','-oControlPath=/run/lapi/bridge',
            'root@@@address.proxmox@@',key]
    if not SLOTS.acquire(timeout=1):
        raise RuntimeError('Busy')
    try:
        reply=subprocess.run(args,capture_output=True,timeout=22,check=True,stdin=subprocess.DEVNULL)
        return json.loads(reply.stdout)
    finally:
        SLOTS.release()


LAB_BLOCKS = {"service":{"action","argument"},"plex_scan":{"library"}, "qbit_queue":{"category","state"},
              "disk_smart":{"drive"},"service_capabilities":set(),
              "plex_scan_evidence":{"library","section","expected_hash"},"plex_import_retry":{"expected_hash"}}
OPTIONAL_BLOCK_PARAMS={"qbit_queue":{"filter","offset","limit"},"plex_scan":{"expected_hash"},
                       "plex_import_retry":{"library","fingerprint"}}


def lab_block(kind, params, confirm, role):
    if role != "runner":
        raise PermissionError()
    if kind not in LAB_BLOCKS or type(confirm) is not bool or (
            confirm and kind not in ("plex_scan","service","plex_import_retry")) or not isinstance(params,dict):
        raise ValueError("Invalid lab block")
    required=LAB_BLOCKS[kind]
    if not required<=params.keys() or params.keys()-required-OPTIONAL_BLOCK_PARAMS.get(kind,set()) or not all(
            isinstance(v,str) and 0<len(v)<=(300 if kind=="service" and k=="argument" else 100)
            for k,v in params.items()):
        raise ValueError("Invalid lab block")
    if kind=="plex_import_retry" and confirm and set(params)!={"expected_hash","library","fingerprint"}:
        raise ValueError("A Plex retry needs an exact item, library and preflight match")
    data = dict(kind=kind, params=params, preview=not confirm)
    payload=json.dumps(data,separators=(",",":")).encode().hex()
    if len(payload)>1800:
        raise ValueError("Lab block input too large")
    return bridge("i3mation_block:"+payload)


def snapshots():
    with LOCK:
        if time.monotonic() >= CACHE.get('expires',0):
            rows=bridge('devices')
            CACHE.update(data={k:json.loads(v) for k,v in rows},expires=time.monotonic()+8)
        return CACHE['data']


def canonical(name):
    name=name.strip().lower().rstrip(':')
    return ALIASES.get(name,name)


def measurements(name,rows):
    node=UNITS.get(name,(name,None))[0]
    key='ct-'+str(GUESTS[node]) if node in GUESTS else node
    return rows.get(key,{})


def freshness(d):
    age=int(time.time()-d['checked_at']) if d.get('checked_at') else None
    state='unknown' if age is None or age>95 else 'online' if d.get('online') else 'offline'
    return dict(state=state,age_s=age)


def inventory():
    result={}
    for name,(ip,label,aliases) in NODES.items():
        result[name]=dict(name=label,lan=ip,tail=TAIL.get(name),
                          aliases=aliases.split(),ct=GUESTS.get(name),
                          units={k:u for k,(host,u) in UNITS.items() if host==name})
    return dict(devices=result,aliases=ALIASES,operations=OPS,restartable=RESTART)


def perform(target,op,role,confirm=False):
    if op == 'alert_probe':
        if role not in ('runner','operator','admin'):
            raise PermissionError()
        if target not in ('plex','warp','offsite','sentinal','command'):
            raise ValueError('Unknown alert probe')
        data = bridge('alert_'+target)
        if target == 'command':
            try:
                sentinal = bridge('alert_sentinal')
            except (OSError, subprocess.SubprocessError, ValueError, RuntimeError):
                sentinal = []
            return dict(devices=data,reports={name:dict(age_s=int(time.time()-seen),checks=json.loads(checks or '{}'))
                    for name,seen,checks,_,_ in sentinal})
        if target == 'sentinal':
            return {name:dict(age_s=int(time.time()-seen),checks=json.loads(checks or '{}'),
                              issues=json.loads(issues or '[]'),tail=tail)
                    for name,seen,checks,issues,tail in data}
        return {'finished':data[0][0]} if target=='offsite' else data
    if role == 'runner':
        if op == 'logs' or (op == 'restart' and target == 'i3mation'):
            raise PermissionError()
        role = 'operator'
    if (target,op)==('lab','registry'):
        return inventory()
    if (target,op)==('lab','metrics'):
        rows=snapshots()
        result={}
        for name in NODES:
            d=measurements(name,rows)
            mounts={v['mount']:v for disk in d.get('drives',[]) for v in disk.get('volumes',[])}
            mounts.update({v['mount']:v for v in d.get('filesystems',[])})
            result[name]=dict(freshness(d),temperature=d.get('temperature'),thermal_sensors=thermal_readings(d),uptime=d.get('uptime'),
                volumes={k:{f:v.get(f) for f in ('used','total','free')} for k,v in mounts.items()})
        return result
    if op=='updates' and (target=='proxmox' or target in GUESTS):
        return bridge('updates:'+target)
    if (target,op)==('lab','health'):
        rows=snapshots()
        summary={}
        for k in NODES:
            d=measurements(k,rows)
            row=summary[k]=freshness(d)
            failed=[s['id'] for s in d.get('services',[]) if s.get('status')=='failed']
            if failed:
                row['failed']=failed
            if d.get('error'):
                row['incomplete']=True
        return summary
    if (target,op)==('proxmox','guests'):
        return bridge('guests')
    if (target,op)==('repo','revision'):
        return {'main':bridge('revision')}
    if (target,op)==('sentinal','reports'):
        return {k:{'age_s':int(time.time()-seen),'checks':json.loads(checks or '{}')}
                for k,seen,checks in bridge('reports')}
    if (target,op)==('backup','jobs'):
        return [dict(zip(('device','action','state','created','finished'),r)) for r in bridge('jobs')]
    if (target,op)==('backup','verify'):
        rows=dict(bridge('coverage'))
        gen=json.loads(rows.get('lab_generations','{}'))
        finished=json.loads(rows.get('source_finished','{}'))
        sources=(gen.get('latest') or {}).get('sources',{})
        sources={k:v for k,v in sources.items() if v.get('snapshot')}
        return {'scope':'published metadata only','completed':(gen.get('latest') or {}).get('completed'),'pending':bool(gen.get('pending')),
                'missing':sorted((set(NODES)-{'router','switch','jetkvm'}|{'network'})-sources.keys()),
                'published':{k:v['status'] for k,v in sources.items()},
                'source_finished':{k:v for k,v in finished.items() if k in sources and type(v) in (int,float)},
                'agent_age_s':{k:int(time.time()-v) for k,v in bridge('agents')}}
    if target not in NODES and target not in UNITS:
        raise ValueError('Unknown target')
    if target in APPS and op=='release':
        return bridge('release:'+target)
    if op in ('logs','restart'):
        if role not in ('operator','admin'):
            raise PermissionError()
        if target not in UNITS or (op=='restart' and (target not in RESTART or confirm is not True)):
            raise ValueError('Unsupported service or missing confirmation')
        result=bridge(op+':'+target)
        if op=='restart' and result.get('ActiveState')!='active':
            raise RuntimeError('Unit did not recover')
        return result
    if op=='status' and target in UNITS and target not in NODES:
        return bridge('unit:'+target)
    if op not in ('status','services','storage','uptime'):
        raise ValueError('Unsupported operation for target')
    d=measurements(target,snapshots())
    if not d:
        raise RuntimeError('Missing sample')
    result=freshness(d)
    fields={'status':'hostname os cpu cores memory_total memory_used temperature uptime load',
            'services':'services','storage':'filesystems drives','uptime':'uptime'}
    result.update({k:d[k] for k in fields[op].split() if k in d})
    if op=='status':
        result['thermal_sensors']=thermal_readings(d)
    if target in UNITS and op=='status':
        result['unit']=bridge('unit:'+target)
    return result
