"""Root-owned forced command on Proxmox. No shell, user paths, SQL or arbitrary argv."""
import json
import os
import re
import stat
import time
import subprocess
import sys

sys.path.insert(0, '/opt/lapi-bridge')
from registry import APPS, GUESTS, RESTART, UNITS

# Execute read-only queries inside each guest, with its own SQLite and files.
QUERIES = {
    'devices': (@@container.media@@, '/var/lib/command-center/state.sqlite3',
                'SELECT id,data FROM devices'),
    'dns_summary':(@@container.sentinal@@,'/var/lib/sentinal/history.db',
        "SELECT seen,json_extract(payload,'$.dns.total'),json_extract(payload,'$.dns.blocked') FROM agents WHERE id='pi'"),
    'sizes':(@@container.backup@@,'/var/lib/homelab-backup/server.sqlite',
        "SELECT device,finished,json_extract(result,'$.summary.total_bytes_processed'),json_extract(result,'$.summary.data_added') FROM jobs WHERE action='backup' AND status='success' ORDER BY finished DESC LIMIT 60"),
    'reports': (@@container.sentinal@@, '/var/lib/sentinal/history.db',
                "SELECT id,seen,json_extract(payload,'$.checks') FROM agents"),
    'jobs': (@@container.backup@@, '/var/lib/homelab-backup/server.sqlite',
             'SELECT device,action,status,created,finished FROM jobs ORDER BY created DESC LIMIT 15'),
    'coverage': (@@container.backup@@, '/var/lib/homelab-backup/server.sqlite',
                 "WITH g(value) AS (SELECT value FROM settings WHERE key='lab_generations') "
                 "SELECT 'lab_generations',value FROM g UNION ALL "
                 "SELECT 'source_finished',json_group_object(src.key,j.finished) "
                 "FROM g,json_each(g.value,'$.latest.sources') src JOIN jobs j "
                 "ON j.id=json_extract(src.value,'$.job') AND j.device=src.key AND j.action='backup' "
                 "WHERE j.finished IS NOT NULL"),
    'alert_sentinal': (@@container.sentinal@@, '/var/lib/sentinal/history.db',
                       "SELECT id,seen,json_extract(payload,'$.checks'),"
                       "json_extract(payload,'$.issues'),json_extract(payload,'$.tail.state') FROM agents"),
    'alert_offsite': (@@container.backup@@, '/var/lib/homelab-backup/server.sqlite',
                      "SELECT MAX(finished) FROM jobs WHERE action='export' AND status IN ('success','partial') "
                      "AND json_array_length(result,'$.sources')>0 "
                      "AND json_extract(result,'$.uuid')=json_extract(payload,'$.uuid')"),
    'agents': (@@container.backup@@, '/var/lib/homelab-backup/server.sqlite','SELECT id,seen FROM agents'),
}
READER = """import sqlite3,json,sys
db=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True,timeout=2)
print(json.dumps(db.execute(sys.argv[2]).fetchall()))"""


# Compare fixed deployable code only, never service configuration or secrets.
RELEASE_FILES = {
    'i3mation': ('engine.py','store.py','services.py','checks.py','lab_blocks.py','management.py',
                 'telegram_bot.py','static/workbench.js'),
    'command': ('storage.py','launcher_auth.py','static/frog.js','static/frog.css'),
    'magnet': ('magnet_catalog.py',),
    'i3': ('common.py','saved_pages.py','search_engine.py'),
    'tv': ('catalog.py','programming.py','schedule.py'),
    'backup': ('common.py','generations.py','copy_progress.py'),
    'sentinal': (),
    'lapi': ('operations.py','registry.py','archive_search.py','terminal.py'),
}
RELEASE_BASE=('server.py','static/index.html','static/app.js','static/style.css')
RELEASE_DIGEST = """import hashlib,json,os,stat,sys
out={};algorithm=sys.argv[1]
for path in sys.argv[2:]:
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'rb') as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                out[path]='unavailable'
                continue
            b=f.read(2000001)
        if len(b)>2000000:out[path]='oversize'
        else:out[path]=hashlib.new(algorithm,b'blob '+str(len(b)).encode()+bytes(1)+b).hexdigest()
    except FileNotFoundError:out[path]='missing'
    except OSError:out[path]='unavailable'
print(json.dumps(out))
"""


def release(name,base,unit):
    git=['/usr/bin/git','--git-dir=@@path.git@@']
    ref=run(*git,'rev-parse','refs/heads/main')
    algorithm=run(*git,'rev-parse','--show-object-format')
    if algorithm not in ('sha1','sha256'):
        raise RuntimeError('Unsupported repository object format')
    paths=(*RELEASE_BASE,*RELEASE_FILES[name])
    repo=lambda rel:'apps/'+APPS[name]+'/'+rel
    target=lambda rel:'/opt/'+unit+'/'+rel
    tree={}
    for item in run(*git,'ls-tree','-r',ref,'--',*[repo(rel) for rel in paths]).splitlines():
        header,path=item.split('\t',1)
        mode,typ,oid=header.split()
        if typ=='blob' and mode in ('100644','100755'):
            tree[path]=oid
    live=json.loads(run(*base,'python3','-I','-c',RELEASE_DIGEST,algorithm,*[target(rel) for rel in paths]))
    results={}
    for rel in paths:
        got=live.get(target(rel),'unavailable')
        expected=tree.get(repo(rel))
        results[rel]=('untracked' if expected is None else got if got in ('missing','unavailable','oversize')
                      else 'match' if got==expected else 'different')
    return {'main':ref,'file':target('server.py'),'matches_origin':all(v=='match' for v in results.values()),
            'server_matches_origin':results['server.py']=='match','checked':len(results),'files':results}


def run(*args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=16, check=True).stdout.strip()


def handle(key):
    if key.startswith('i3mation_block:'):
        payload=key.removeprefix('i3mation_block:')
        if not re.fullmatch(r'[0-9a-f]{2,1800}',payload):
            raise ValueError()
        data=json.loads(bytes.fromhex(payload))
        if not isinstance(data,dict) or data.get('kind') not in ('disk_smart','qbit_queue','plex_scan','service','service_capabilities','plex_scan_evidence','plex_import_retry'):
            raise ValueError()
        if data['kind']=='plex_import_retry':
            params=data.get('params')
            if not isinstance(params,dict) or set(params)-{'expected_hash','library','fingerprint'}:
                raise ValueError()
            # Verify the same enrolled filesystem and pass its actual device
            # number into CT@@container.media@@. A root-filesystem fallback is never eligible.
            try:
                dev=run('/usr/bin/findmnt','-rn','--mountpoint','@@path.media@@',
                        '-o','MAJ:MIN,UUID').split()
            except (OSError,subprocess.SubprocessError):
                dev=[]
            if (len(dev)!=2 or dev[1]!='@@volume.media@@' or
                    not re.fullmatch(r'[0-9]{1,8}:[0-9]{1,8}',dev[0])):
                return {"state":"media_mount_missing_or_wrong","requested":False}
            data['params']={**params,'mount_dev':dev[0]}
            payload=json.dumps(data,separators=(',',':')).encode().hex()
            return json.loads(run('/usr/sbin/pct','exec','@@container.media@@','--','/usr/bin/python3','-IB',
                                  '/opt/i3mation/lab_blocks.py',payload))
        if data['kind']=='service_capabilities':
            if data.get('preview') is not True or data.get('params')!={}:
                raise ValueError()
            allow='/etc/lapi-bridge/approved-guests'
            try:
                info=os.lstat(allow)
                if info.st_uid!=0 or not stat.S_ISREG(info.st_mode) or info.st_mode&0o022:
                    return {"guest_ids":[]}
                with open(allow) as f:
                    entries=f.read(4096).split()
                return {"guest_ids":sorted({v for v in entries if re.fullmatch('[1-9][0-9]{2,5}',v)},key=int)[:32]}
            except FileNotFoundError:
                return {"guest_ids":[]}
        if data['kind']=='service':
            action=data['params']['action']
            arg=data['params']['argument']
            if action=='Pi-hole statistics':
                rows=handle('dns_summary')
                if not rows:
                    return dict(seen=None,total=None,blocked=None,age_s=None,fresh=False)
                stamp,total,blocked=rows[0]
                age=int(time.time()-stamp) if type(stamp) in (int,float) else None
                return dict(seen=stamp,total=total,blocked=blocked,age_s=age,
                            fresh=age is not None and 0<=age<=210)
            if action=='Backup sizes':
                result={}
                for dev,stamp,total,added in handle("sizes"):
                    result.setdefault(dev,dict(finished=stamp,processed_bytes=total,added_bytes=added))
                return result
            if action in ('Start guest','Restart guest','Shutdown guest'):
                if data.get('preview') is not False or not re.fullmatch('[1-9][0-9]{2,5}',arg):
                    raise ValueError()
                allow='/etc/lapi-bridge/approved-guests'
                if not os.path.isfile(allow) or arg not in open(allow).read().split():
                    raise PermissionError('Guest not enrolled')
                verb={'Start guest':'start','Restart guest':'reboot','Shutdown guest':'shutdown'}[action]
                run('/usr/sbin/pct',verb,arg)
                return dict(status=run('/usr/sbin/pct','status',arg))
            if action=='Refresh saved page':
                if data.get('preview') is not False or not re.fullmatch('[a-f0-9]{24}',arg):raise ValueError()
                return json.loads(run('/usr/sbin/pct','exec','@@container.media@@','--','/usr/sbin/runuser','-u','i3nternet',
                    '--','python3','-IB','/opt/i3mation/lab_blocks.py',payload))
        if data['kind']=='disk_smart':
            return json.loads(run('/usr/bin/python3','-IB','/opt/lapi-bridge/lab_blocks.py',payload))
        return json.loads(run('/usr/sbin/pct','exec','@@container.media@@','--','/usr/bin/python3','-IB',
                              '/opt/i3mation/lab_blocks.py',payload))
    if key in QUERIES:
        cid, path, sql = QUERIES[key]
        return json.loads(run('/usr/sbin/pct','exec',str(cid),'--','python3','-I','-c',READER,path,sql))
    if key == 'alert_command':
        return json.loads(run('/usr/sbin/pct','exec','@@container.media@@','--','/usr/sbin/runuser','-u','command-center',
                              '--','python3','-IB','/opt/i3mation/command_warnings.py'))
    if key in ('alert_plex','alert_warp'):
        return json.loads(run('/usr/sbin/pct','exec','@@container.media@@','--','python3','-IB',
                              '/opt/i3mation/media_probe.py', key[6:]))
    if key == 'guests':
        return {'containers':run('/usr/sbin/pct','list').splitlines(),
                'vms':run('/usr/sbin/qm','list').splitlines()}
    if key == 'revision':
        return run('/usr/bin/git','--git-dir=@@path.git@@',
                   'rev-parse','refs/heads/main')
    op, _, name = key.partition(':')
    if op=='updates' and (name=='proxmox' or name in GUESTS):
        base=[] if name=='proxmox' else ['/usr/sbin/pct','exec',str(GUESTS[name]),'--']
        output=run(*base,'/usr/bin/apt','list','--upgradable')
        packages=[s.split('/',1)[0] for s in output.splitlines() if '/' in s]
        return {'count':len(packages),'packages':packages[:50]}
    if name not in UNITS:
        raise ValueError()
    host, unit = UNITS[name]
    base = ['/usr/sbin/pct','exec',str(GUESTS[host]),'--']
    if op == 'release' and name in APPS:
        return release(name,base,unit)
    if op == 'logs':
        return run(*base,'journalctl','--no-pager','-u',unit,'-n','30','-o','short-iso')[-6000:]
    if op == 'restart' and name in RESTART:
        run(*base,'systemctl','restart',unit)
    elif op != 'unit':
        raise ValueError()
    fields = 'ActiveState,SubState,UnitFileState,ActiveEnterTimestamp,Result'
    return dict(row.split('=',1) for row in run(*base,'systemctl','show',unit,
                '--property='+fields).splitlines() if '=' in row)


if __name__ == '__main__':
    try:
        print(json.dumps(handle(os.environ.get('SSH_ORIGINAL_COMMAND',''))))
    except (ValueError, OSError, subprocess.SubprocessError):
        sys.exit(1)
