"""Typed service actions with read-only preview and bounded scoped adapters."""
import json
from pathlib import Path
import re
import threading
import time

import lab_blocks
import monitors

READS=['Command Center warnings','Sentinal incidents','Backup publication','Backup sizes','Wait for backup',
       'Backup job status','Verify Magnet restore','Off-site copy','Pi-hole statistics','Plex streams','Plex recently added','Plex libraries',
       'Plex imports','TV now','Torrent transfers','Recent downloads','Guest statistics']
WRITES=['Pause torrent','Resume torrent','Download limit','Upload limit','Refresh saved page',
        'Start guest','Shutdown guest','Restart guest','Pause Pi-hole','Resume Pi-hole','Acknowledge incident']
WAIT_DEFAULT=300
JOB_STATES=frozenset(('queued','running','success','partial','failed','cancelled','interrupted'))
PENDING=frozenset(('queued','running'))
CAP_LOCK=threading.Lock()
CAP={'expires':0,'checking':False,'guests':None}


def opt(label,help,default='-',kind='text',**extras):
    return dict(label=label,help=help,default=default,kind=kind,**extras)


def guest_capabilities():
    """Asynchronous refresh so the Builder works with an offline backend."""
    with CAP_LOCK:
        if time.monotonic()>=CAP['expires'] and not CAP['checking']:
            CAP['checking']=True
            def read():
                try:
                    result=lab_blocks.lapi('service_capabilities',{},True)
                    ids=result['guest_ids']
                    value=ids if (isinstance(ids,list) and len(ids)<=32 and all(
                        isinstance(x,str) and re.fullmatch(r'[1-9][0-9]{2,5}',x) for x in ids)) else None
                except Exception:
                    value=None
                with CAP_LOCK:
                    CAP.update(expires=time.monotonic()+60,checking=False,guests=value)
            threading.Thread(target=read,daemon=True,name='i3mation-capabilities').start()
        return CAP['guests']


def connection_options():
    """Return configured endpoint aliases only, never URLs or credentials."""
    try:
        cfg=json.loads(Path('/etc/i3mation/connections.json').read_text())
        aliases=sorted(k for k,v in cfg.items() if re.fullmatch('[A-Za-z0-9_-]{1,40}',k) and
                       isinstance(v,str) and v.startswith('https://'))[:32]
    except (OSError,ValueError,AttributeError):
        return dict(ready=False,endpoints=[])
    return dict(ready=bool(aliases),endpoints=aliases)


def options():
    common=opt('Argument','This action does not need an argument.',kind='none')
    out={entry:dict(common) for entry in READS+WRITES}
    nodes=['-',*monitors.DEVICE_NAMES]
    scope=['-',*lab_blocks.SOURCES]
    libraries=['-',*lab_blocks.LIBRARIES]
    choices={
        'Command Center warnings':opt('Device','Leave blank for all devices.',choices=nodes),
        'Sentinal incidents':opt('Device','Leave blank for all reporters.',choices=nodes),
        'Backup publication':opt('Backup source','Filter the latest publication metadata to one source.',choices=scope),
        'Backup sizes':opt('Backup source','Filter the last successful sizes to one source.',choices=scope),
        'Wait for backup':opt('Exact backup job ID','Use the job from Back Up One Device. Optional JSON: job, timeout_seconds (1–300), poll_seconds (2–30).',
                              '{{backup_job.job}}'),
        'Backup job status':opt('Exact backup job ID','Read only this job’s state and publication evidence.',
                                '{{backup_job.job}}'),
        'Plex streams':opt('Library','Filter current streams by library.',choices=libraries),
        'Plex libraries':opt('Library','Read available Plex library information.',choices=libraries),
        'Plex recently added':opt('Library or options','Choose a library or enter JSON with library and limit (1–25).',choices=libraries),
        'Plex imports':opt('Import state','Report overdue or imported Magnet items.',choices=['-','missing','imported']),
        'TV now':opt('Channel name or ID','Leave blank to see all current channel slots.'),
        'Recent downloads':opt('Magnet history','Read durable catalog history. Optional JSON: category, state, offset (0–5000), limit (1–25).',choices=libraries),
        'Verify Magnet restore':opt('Published snapshot','Read-only integrity and optional exact hash check of a scratch catalog. Optional JSON: snapshot, magnet_hash.',
                                    'latest',choices=['latest','previous']),
        'Guest statistics':opt('CT or VM ID','Filter inventory to one guest. Does not change it.'),
        'Pause torrent':opt('Torrent hash','One exact torrent hash. Requires Telegram approval.'),
        'Resume torrent':opt('Torrent hash','One exact torrent hash. Requires Telegram approval.'),
        'Download limit':opt('Global download limit (KiB/s)','1–102400 KiB/s. Requires Telegram approval.','100','number'),
        'Upload limit':opt('Global upload limit (KiB/s)','1–102400 KiB/s. Requires Telegram approval.','100','number'),
        'Refresh saved page':opt('Saved page ID','24-character saved page ID. Refetches its existing URL. Requires Telegram approval.'),
        'Acknowledge incident':opt('Incident key','Records acknowledgement in i3mation only. Requires Telegram approval.'),
    }
    out.update(choices)
    import pihole_control
    enrolled_dns=pihole_control.ready()
    pause=[str(x) for x in pihole_control.DURATIONS] if enrolled_dns else []
    out['Pause Pi-hole']=opt('Pause duration (seconds)','A native timed pause only. Requires Telegram approval.',
                             pause[0] if pause else '30','number',choices=pause,ready=enrolled_dns)
    out['Resume Pi-hole']=opt('Argument','Resumes filtering. Requires Telegram approval.',
                              kind='none',ready=enrolled_dns)
    enrolled=guest_capabilities()
    for action in ('Start guest','Shutdown guest','Restart guest'):
        out[action]=opt('Enrolled Proxmox CT ID','Only pre-enrolled containers. Requires Telegram approval.',
                        enrolled[0] if enrolled else '-',choices=enrolled or [],
                        ready=None if enrolled is None else bool(enrolled))
    return out


def job_options(value):
    if value.startswith('{'):
        try:
            data=json.loads(value)
        except ValueError:
            raise ValueError('Use JSON with job, timeout_seconds and poll_seconds') from None
        if not isinstance(data,dict) or 'job' not in data or set(data)-{'job','timeout_seconds','poll_seconds'}:
            raise ValueError('Use JSON with job, timeout_seconds and poll_seconds')
    else:
        data={'job':value}
    job=data['job']
    timeout,poll=data.get('timeout_seconds',WAIT_DEFAULT),data.get('poll_seconds',10)
    if not isinstance(job,str) or not lab_blocks.JOB.fullmatch(job):
        raise ValueError('Use an exact backup job ID, such as {{backup_job.job}}')
    if type(timeout) is not int or not 1<=timeout<=300 or type(poll) is not int or not 2<=poll<=30:
        raise ValueError('Use a 1–300 second timeout and 2–30 second polling interval')
    return job,timeout,poll


def wait_budget(value):
    """Upper bound for workflow validation; dynamic budgets count as the maximum."""
    if '{{' in value or value=='-':
        return WAIT_DEFAULT
    return job_options(value)[1]


def restore_options(value):
    if value.startswith('{'):
        try:
            data=json.loads(value)
        except ValueError:
            raise ValueError('Use JSON with snapshot and optional magnet_hash') from None
        if not isinstance(data,dict) or 'snapshot' not in data or set(data)-{'snapshot','magnet_hash'}:
            raise ValueError('Use JSON with snapshot and optional magnet_hash')
    else:
        data={'snapshot':value}
    snapshot=data['snapshot']
    if not isinstance(snapshot,str) or not lab_blocks.SNAPSHOT.fullmatch(snapshot):
        raise ValueError('Choose latest, previous or a published snapshot ID')
    result=dict(source='media',snapshot=snapshot)
    if 'magnet_hash' in data:
        h=data['magnet_hash']
        if not isinstance(h,str) or not lab_blocks.MAGNET_HASH.fullmatch(h):
            raise ValueError('Magnet hash must be 40 or 64 hexadecimal characters')
        result['magnet_hash']=h.lower()
    return result


def refreshable(action):
    return action in READS and action not in ('Wait for backup','Verify Magnet restore')


def validate(action,value):
    if action not in READS+WRITES:raise ValueError('Choose a lab action')
    if not isinstance(value,str) or not 0<len(value)<=1200:raise ValueError('Invalid service input')
    if action=='Wait for backup' and value!='-':
        job_options(value)
    if action=='Backup job status' and not lab_blocks.JOB.fullmatch(value):
        raise ValueError('Use an exact backup job ID, such as {{backup_job.job}}')
    if action in ('Command Center warnings','Sentinal incidents') and value not in ('-',*monitors.DEVICE_NAMES):
        raise ValueError('Choose a known lab device')
    if action in ('Backup publication','Backup sizes') and value not in ('-',*lab_blocks.SOURCES):
        raise ValueError('Choose a known backup source')
    if action in ('Plex streams','Plex recently added','Plex libraries','TV now'):
        lab_blocks.media_args(action,value)
    if action=='Plex imports' and value not in ('-','all','missing','imported'):
        raise ValueError('Choose all, missing or imported')
    if action=='Recent downloads':
        lab_blocks.history_args(value)
    if action=='Verify Magnet restore':
        restore_options(value)
    if action=='Guest statistics' and value!='-' and not re.fullmatch('[1-9][0-9]{2,5}',value):
        raise ValueError('Choose a CT or VM ID')
    if action in ('Pause torrent','Resume torrent') and not re.fullmatch('[a-fA-F0-9]{40}|[a-fA-F0-9]{64}',value):
        raise ValueError('Choose one torrent hash')
    if action in ('Download limit','Upload limit') and not (re.fullmatch('[0-9]{1,6}',value) and 1<=int(value)<=102400):
        raise ValueError('Use 1 to 102400 KiB/s')
    if action=='Refresh saved page' and not re.fullmatch('[a-f0-9]{24}',value):raise ValueError('Use the saved page ID')
    if action.endswith('guest') and not re.fullmatch('[1-9][0-9]{2,5}',value):raise ValueError('Enter an approved CT ID')
    if action=='Pause Pi-hole' and value not in ('30','60','120','300'):raise ValueError('Use 30, 60, 120 or 300 seconds')


def wait_exact(job,timeout,poll,sleep,clock=time.monotonic):
    deadline=clock()+timeout
    remaining=timeout
    while True:
        data=lab_blocks.backup_status(job,timeout=min(8,max(1,min(remaining,deadline-clock()))))
        status=data['status']
        if status not in PENDING:
            if status!='success':
                raise RuntimeError('Requested backup job ended '+status+'; not continuing')
            if not data['published']:
                raise RuntimeError('Requested backup completed but its own snapshot is not the current publication')
            return data
        delay=min(poll,remaining,max(0,deadline-clock()))
        if delay<=0:
            raise RuntimeError('Requested backup job is still '+status+' after '+str(timeout)+' seconds')
        sleep(delay)
        remaining-=delay


def backup_publication(data,source):
    if source=='-':
        return data
    return {**data,'source':source,'missing':[v for v in data['missing'] if v==source],
            'published':{k:v for k,v in data['published'].items() if k==source},
            'source_finished':{k:v for k,v in data.get('source_finished',{}).items() if k==source},
            'agent_age_s':{k:v for k,v in data.get('agent_age_s',{}).items() if k==source}}


def run(step,values,expand,call,preview,sleep,runtime):
    action=step['action']
    value=expand(step['argument'],values).strip() or '-'
    if action in ('Wait for backup','Backup job status') and preview and (
            value in ('-','null') or (value.startswith('{') and re.search(r'"job"\s*:\s*"?null"?\s*[,}]',value))):
        # A preceding preview never actually queued a job. There is nothing to poll.
        return dict(job=None,status='not_requested',published=False,preview=True)
    validate(action,value)
    if action in WRITES and preview:return dict(preview=True,action=action)
    if action=='Wait for backup':
        job,timeout,poll=job_options(value)
        return lab_blocks.backup_status(job) if preview else wait_exact(job,timeout,poll,sleep)
    if action=='Backup job status':
        return lab_blocks.backup_status(value)
    if action in ('Command Center warnings','Sentinal incidents'):
        if action.startswith('Command'):
            rows=monitors.command_sample(call('command','alert_probe'))
        else:rows=monitors.sentinal_sample(call('sentinal','alert_probe'))
        with runtime.store.lock:
            return {k:dict(message=v[1],acknowledged_at=runtime.store.setting("ack."+k) or None)
                    for k,v in rows.items() if v[0] is False and (value=='-' or k.partition('|')[0]==value)}
    if action=='Acknowledge incident':
        return runtime.acknowledge(value)
    if action=='Off-site copy':return call('offsite','alert_probe')
    if action=='Plex imports':
        rows=call('plex','alert_probe')
        if value in ('-','all'):return rows
        return {k:v for k,v in rows.items() if v[0] is (value=='imported')}
    if action=='Guest statistics':
        rows=call('proxmox','guests')
        if value=='-':return rows
        return {k:[line for line in rows.get(k,[]) if line.split(maxsplit=1)[:1]==[value]]
                for k in ('containers','vms')}
    if action=='Verify Magnet restore':
        return lab_blocks.backup('drill',restore_options(value),timeout=28)
    if action=='Backup publication':
        return backup_publication(call('backup','verify'),value)
    if action in ('Pause Pi-hole','Resume Pi-hole'):
        import pihole_control
        return pihole_control.run('resume' if action=='Resume Pi-hole' else 'pause-'+value)
    data=lab_blocks.lapi('service',dict(action=action,argument=value),preview or action in READS)
    if action=='Backup sizes' and value!='-':
        return {value:data[value]} if value in data else {}
    return data
