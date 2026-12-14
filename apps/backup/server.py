#!/usr/bin/env python3
"""Private backup dashboard, durable job queue and authenticated agent control."""
import argparse
import base64
from contextlib import closing, contextmanager
import datetime
import hashlib
import hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import selectors
import shutil
import sqlite3
import ssl
import subprocess
import threading
import time
from urllib.parse import urlsplit
import zipfile
from zoneinfo import ZoneInfo
from common import execute, guide, repo_env, restic_args, volume_ready, atomic_json, atomic_bytes
import generations

ROOT=Path(__file__).parent
MAGNET_CATALOG='/var/lib/magnet-drop/magnet-catalog.sqlite3'
MAGNET_HASH=re.compile(r'(?:[a-f0-9]{40}|[a-f0-9]{64})',re.I|re.ASCII)
CATALOG_LIMIT=8*1024*1024
CATALOG_SLOTS=threading.BoundedSemaphore(2)


def catalog_contains(data,magnet_hash):
    if not isinstance(data,bytes) or not 0<len(data)<=CATALOG_LIMIT or not data.startswith(b'SQLite format 3\x00'):
        raise RuntimeError('Magnet catalog export is not an eligible SQLite database')
    if not isinstance(magnet_hash,str) or not MAGNET_HASH.fullmatch(magnet_hash):
        raise ValueError('Use an exact 40 or 64 character magnet hash')
    with closing(sqlite3.connect(':memory:')) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.deserialize(data)
        db.execute('PRAGMA query_only=ON')
        steps=0
        def limited():
            nonlocal steps
            steps+=1
            return steps>50
        db.set_progress_handler(limited,1000)
        table=db.execute("PRAGMA main.table_list('magnets')").fetchone()
        if not table or table[2]!='table':
            raise RuntimeError('Magnet catalog export has no backed-up table')
        return db.execute('SELECT 1 FROM main.magnets WHERE hash=? LIMIT 1',
                          (magnet_hash.lower(),)).fetchone() is not None



def catalog_restore_drill(data,magnet_hash):
    """Recover the bounded export into an isolated read-only SQLite workspace."""
    if not isinstance(data,bytes) or not 0<len(data)<=CATALOG_LIMIT or not data.startswith(b'SQLite format 3\x00'):
        raise RuntimeError('Magnet catalog export is not an eligible SQLite database')
    expected={'hash':'TEXT','magnet':'TEXT','name':'TEXT','category':'TEXT','content_path':'TEXT',
              'first_seen':'REAL','completed_at':'REAL','archived_at':'REAL','provenance':'TEXT'}
    try:
        with closing(sqlite3.connect(':memory:')) as restored:
            restored.execute('PRAGMA trusted_schema=OFF')
            restored.deserialize(data)
            restored.execute('PRAGMA query_only=ON')
            instructions=0
            deadline=time.monotonic()+2.0
            def limited():
                nonlocal instructions
                instructions+=1000
                return instructions>2_000_000 or time.monotonic()>deadline
            restored.set_progress_handler(limited,1000)
            table=restored.execute("PRAGMA main.table_list('magnets')").fetchone()
            columns={r[1]:(r[2].upper(),r[3],r[5],r[6]) for r in
                     restored.execute("PRAGMA main.table_xinfo('magnets')")}
            schema=bool(table and table[2]=='table' and all(k in columns and columns[k][0]==t and
                        columns[k][3]==0 for k,t in expected.items()) and columns['hash'][2]==1 and
                        columns['magnet'][1]==1 and columns['first_seen'][1]==1)
            integrity=restored.execute('PRAGMA main.integrity_check(1)').fetchall()==[('ok',)]
            sample=None
            if schema and integrity and magnet_hash is not None:
                sample=restored.execute('SELECT 1 FROM main.magnets WHERE hash=? LIMIT 1',
                                        (magnet_hash.lower(),)).fetchone() is not None
            return {'schema_ok':schema,'integrity_ok':integrity,'sample_present':sample,
                    'matches_expectation':schema and integrity and (magnet_hash is None or sample is True)}
    except (AttributeError,sqlite3.Error) as error:
        raise RuntimeError('Unable to validate the recovered Magnet catalog within safe limits') from error


# Reveal metadata only for explicit recoverable, non-secret files. An app
# database may be stored as a consistent exported copy at another path.
AUTOMATION_FILES = {
    '/etc/hostname', '/etc/os-release',
}
AUTOMATION_SOURCE_FILES = {
    'media': {
        '/var/lib/magnet-drop/magnet-catalog.sqlite3',
        '/var/lib/magnet-drop/magnets.txt', '/var/lib/magnet-drop/magnets.json',
        '/var/lib/command-center/state.sqlite3', '/var/lib/homelab-tv/tv.sqlite3',
        '/var/lib/i3mation/state.sqlite3',
    },
    'proxmox': {'@@path.archives@@/state/saved-pages.sqlite'},
    'sentinal': {'/var/lib/sentinal/history.db'},
    'backup': {'/var/lib/homelab-backup/server.sqlite'},
}
AUTOMATION_SOURCES = frozenset(('media','proxmox','mac','linux','workstation','pi',
                               'gateway','backup','sentinal','lapi','network'))


def automation_metadata_path(source,path):
    return isinstance(path,str) and (path in AUTOMATION_FILES or
        path in AUTOMATION_SOURCE_FILES.get(source,set()) or
        re.fullmatch(r'/etc/systemd/system/[a-zA-Z0-9@_.-]{1,80}\.(service|timer)',path) is not None)


class Control:
    def __init__(self, config):
        self.cfg=config;self.dbfile=Path(config['database']);self.dbfile.parent.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock()
        with self.db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT);
            CREATE TABLE IF NOT EXISTS agents(id TEXT PRIMARY KEY,seen REAL,details TEXT);
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,device TEXT,agent TEXT,action TEXT,status TEXT,
              created REAL,started REAL,finished REAL,payload TEXT,progress TEXT,result TEXT);
            CREATE TABLE IF NOT EXISTS events(time REAL,message TEXT);''')
            db.execute("INSERT OR IGNORE INTO settings VALUES('activated','false')")
        os.chmod(self.dbfile,0o600)
        manifest=Path(config['store'])/'generations.json'
        if volume_ready(config['store']) and manifest.exists():
            recovered=json.loads(manifest.read_text())
            with self.db() as db:
                current=generations.load(db)
                if recovered.get('revision',0)>current.get('revision',0):
                    # Completed references survive loss/restore of the coordinator.
                    if recovered.get('pending'):recovered['pending']['blocked']=True
                    recovered['cleanup']=True
                    generations.save(db,recovered)

    @contextmanager
    def db(self):
        with self.lock:
            db=sqlite3.connect(self.dbfile,timeout=30);db.row_factory=sqlite3.Row
            try:yield db;db.commit()
            except Exception:db.rollback();raise
            finally:db.close()

    def active(self):
        with self.db() as db:return db.execute("SELECT value FROM settings WHERE key='activated'").fetchone()[0]=='true'

    def activate(self):
        if not volume_ready(self.cfg['store']):raise RuntimeError('Backup volume missing or wrong')
        with self.db() as db:
            db.execute("UPDATE settings SET value='true' WHERE key='activated'")

    def event(self,message):
        with self.db() as db:db.execute('INSERT INTO events VALUES(?,?)',(time.time(),message))

    def device(self,ident):
        if ident not in self.cfg['devices']:raise ValueError('Unknown device')
        return self.cfg['devices'][ident]

    def repo(self,ident):
        self.device(ident)
        return Path(self.cfg['store'])/'clients'/ident/'repo'

    def repository_argv(self,ident,*args):
        # Prune repacks data and writes owner-only indexes. Use the same
        # identity as the jailed SFTP writer, including for repository locks.
        path=self.repo(ident)
        cmd=['restic','--no-cache','-r',str(path),*args]
        if os.geteuid()==0:
            import pwd
            account=pwd.getpwnam('bkp-'+ident)
            if not account.pw_uid or path.is_symlink() or path.stat().st_uid!=account.pw_uid:
                raise RuntimeError('Unexpected repository owner: '+ident)
            cmd=['/usr/bin/setpriv','--reuid',str(account.pw_uid),'--regid',
                 str(account.pw_gid),'--clear-groups','--']+cmd
        return cmd

    def repository_command(self,ident,*args,timeout=60):
        return execute(self.repository_argv(ident,*args),repo_env(self.device(ident)['password']),timeout=timeout)

    def catalog_dump(self,source,snapshot,target,size):
        if type(size) is not int or not 0<size<=CATALOG_LIMIT:
            raise RuntimeError('Magnet catalog export exceeds the safe size limit')
        if not CATALOG_SLOTS.acquire(timeout=1):
            raise RuntimeError('Another catalog lookup is in progress')
        try:
            env=repo_env(self.device(source)['password'])
            cmd=restic_args(self.repository_argv(source,'--no-lock','dump',snapshot,target),env)
            with subprocess.Popen(cmd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL,bufsize=0) as proc:
                try:
                    deadline=time.monotonic()+8
                    buf=bytearray()
                    with selectors.DefaultSelector() as ready:
                        ready.register(proc.stdout,selectors.EVENT_READ)
                        while len(buf)<=size:
                            if not ready.select(max(0,deadline-time.monotonic())):
                                raise RuntimeError('Magnet catalog read timed out')
                            chunk=os.read(proc.stdout.fileno(),min(65536,size+1-len(buf)))
                            if not chunk:break
                            buf.extend(chunk)
                    if len(buf)!=size or proc.wait(timeout=max(0,deadline-time.monotonic()))!=0:
                        raise RuntimeError('Magnet catalog export differs from its snapshot metadata')
                    return bytes(buf)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
        finally:
            CATALOG_SLOTS.release()

    def snapshots(self,ident,all_snapshots=False):
        if not volume_ready(self.cfg['store']):raise ValueError('Backup drive unavailable')
        path=self.repo(ident)
        if not (path/'config').exists():return []
        snapshots=json.loads(self.repository_command(ident,'snapshots','--json'))
        if all_snapshots:return snapshots
        with self.db() as db:state=generations.load(db)
        keep={g['sources'][ident]['snapshot'] for g in [state['latest'],state['previous']] if g and ident in g['sources']}
        return [x for x in snapshots if x['id'] in keep]

    def queue(self,ident,action='backup',extra=None,*,minimum_interval=0):
        spec=self.device(ident)
        if not self.active():raise ValueError('Backups are paused for UI review. No repository has been initialized.')
        if not volume_ready(self.cfg['store']):raise ValueError('The primary backup drive is unavailable or has the wrong identity')
        with self.db() as db:
            if action=='backup' and db.execute("SELECT id FROM jobs WHERE action='export' AND status IN ('queued','running')").fetchone():raise ValueError('Wait for the external copy to finish before changing backups')
            if generations.load(db)['pending'] and action=='backup' and not (extra or {}).get('batch'):
                raise ValueError('Full-lab backup in progress; individual updates wait until it finishes')
            existing=db.execute("SELECT id FROM jobs WHERE device=? AND action=? AND status IN ('queued','running')",(ident,action)).fetchone()
            if existing:return existing['id']
            if minimum_interval and db.execute(
                    "SELECT 1 FROM jobs WHERE device=? AND action=? AND created>?",
                    (ident,action,time.time()-minimum_interval)).fetchone():
                raise ValueError('A backup for this source was requested recently; wait 15 minutes')
            key=secrets.token_hex(16)
            payload={'id':key,'device':ident,'action':action,'initialize':True}
            if extra:payload.update(extra)
            db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (key,ident,spec['agent'],action,'queued',time.time(),None,None,json.dumps(payload),'{}','{}'))
            return key

    def automation_identity(self,ip,authorization):
        key=hmac.digest(self.cfg['session_secret'].encode(),b'i3mation/full-backup/v1','sha256').hex()
        if ip!='@@address.media@@' or not hmac.compare_digest(authorization,'Bearer '+key):
            raise PermissionError('Invalid automation identity')

    def automation_source(self,ip,authorization,data):
        self.automation_identity(ip,authorization)
        if set(data)=={'op','job'} and data['op']=='status':
            return self.automation_job_status(data['job'])
        source=data.get('source')
        if source not in AUTOMATION_SOURCES:
            raise ValueError('Unknown backup source')
        self.device(source)
        op=data.get('op')
        if op=='check' and set(data)=={'op','source'}:
            with self.db() as db:
                blocked=generations.load(db)['pending'] or db.execute(
                    "SELECT 1 FROM jobs WHERE action='export' AND status IN ('queued','running')"
                ).fetchone()
                existing=db.execute("SELECT 1 FROM jobs WHERE device=? AND action='backup' "
                    "AND status IN ('queued','running')",(source,)).fetchone()
                cooling=not existing and db.execute("SELECT 1 FROM jobs WHERE device=? "
                    "AND action='backup' AND created>?",(source,time.time()-900)).fetchone()
            return {'source':source,'ready':self.active() and volume_ready(self.cfg['store']) and
                    not blocked and not cooling}
        if op=='start' and set(data)=={'op','source','day'}:
            if data['day']!=datetime.datetime.now(ZoneInfo('@@site.timezone@@')).date().isoformat():
                raise ValueError('Request date expired')
            job=self.queue(source,minimum_interval=900)
            return {'source':source,'job':job,'requested':True}
        if op=='weekly_drill' and set(data) in ({'op','source','day'},{'op','source','day','magnet_hash'}) and source=='media':
            if 'magnet_hash' in data and (not isinstance(data['magnet_hash'],str)
                                         or not MAGNET_HASH.fullmatch(data['magnet_hash'])):
                raise ValueError('Use an exact 40 or 64 character magnet hash')
            return self.automation_weekly_drill(data['day'],data.get('magnet_hash'))
        if op=='drill' and set(data) in ({'op','source','snapshot'},{'op','source','snapshot','magnet_hash'}):
            if source!='media':
                raise ValueError('Restore drill supports only the media Magnet catalog')
            if 'magnet_hash' in data and (not isinstance(data['magnet_hash'],str)
                                         or not MAGNET_HASH.fullmatch(data['magnet_hash'])):
                raise ValueError('Use an exact 40 or 64 character magnet hash')
            return self.automation_find(source,data['snapshot'],MAGNET_CATALOG,data.get('magnet_hash'),drill=True)
        if op=='find' and set(data) in ({'op','source','snapshot','path'},
                                          {'op','source','snapshot','path','magnet_hash'}):
            if 'magnet_hash' in data and (not isinstance(data['magnet_hash'],str)
                                        or not MAGNET_HASH.fullmatch(data['magnet_hash'])):
                raise ValueError('Use an exact 40 or 64 character magnet hash')
            return self.automation_find(source,data['snapshot'],data['path'],data.get('magnet_hash'))
        raise ValueError('Invalid source operation')

    def automation_job_status(self,job):
        # Only a complete opaque job ID is accepted. An older/source-level
        # publication is never evidence for the requested backup.
        if not isinstance(job,str) or not re.fullmatch(r'[a-f0-9]{32}',job):
            raise ValueError('Use an exact backup job ID')
        with self.db() as db:
            row=db.execute("SELECT id,device,status,created,started,finished,result FROM jobs "
                           "WHERE id=? AND action='backup'",(job,)).fetchone()
            if not row or row['device'] not in AUTOMATION_SOURCES:
                raise ValueError('Backup job is no longer available')
            state=generations.load(db)
            entry=((state.get('latest') or {}).get('sources',{}).get(row['device']) or {})
        snapshot=None
        if row['status']=='success':
            result=json.loads(row['result'])
            value=result.get('snapshot') if isinstance(result,dict) else None
            if isinstance(value,str) and re.fullmatch(r'[a-f0-9]{64}',value):
                snapshot=value
        published=(snapshot is not None and row['finished'] is not None
                   and entry.get('job')==row['id'] and entry.get('snapshot')==snapshot
                   and entry.get('status')=='success')
        # Keep the scoped API free of manifests, logs, credentials and paths.
        return {'job':row['id'],'source':row['device'],'status':row['status'],
                'created':row['created'],'started':row['started'],'finished':row['finished'],
                'snapshot':snapshot,'published':published}

    def automation_weekly_drill(self,day,magnet_hash=None):
        if not isinstance(day,str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}',day):
            raise ValueError('Use an ISO Sunday date')
        if datetime.date.fromisoformat(day).weekday()!=6:
            raise ValueError('Use an ISO Sunday date')
        with self.db() as db:
            state=generations.load(db)
        generation=next((g for g in (state.get('latest'),state.get('previous'))
                         if g and g.get('automation_day')==day and g.get('completed')),None)
        if not generation:
            return {'day':day,'status':'unpublished'}
        statuses=generation.get('weekly_status') or {}
        if (set(statuses)!=set(self.cfg['devices']) or any(v!='success' for v in statuses.values())):
            return {'day':day,'status':'incomplete'}
        entry=generation.get('weekly_media') or {}
        snapshot=entry.get('snapshot')
        if (not entry.get('job') or entry['job']!=generation.get('jobs',{}).get('media')
                or entry.get('status')!='success' or not isinstance(snapshot,str)
                or not re.fullmatch(r'[a-f0-9]{64}',snapshot)):
            return {'day':day,'status':'incomplete'}
        result=self.automation_find('media',snapshot,MAGNET_CATALOG,magnet_hash,drill=True,exact_entry=entry)
        return {'day':day,'status':'checked',**result}

    def automation_find(self,source,selector,path,magnet_hash=None,*,drill=False,exact_entry=None):
        if magnet_hash is not None and ((source,path)!=('media',MAGNET_CATALOG)
                                      or not isinstance(magnet_hash,str)
                                      or not MAGNET_HASH.fullmatch(magnet_hash)):
            raise ValueError('Use an exact magnet hash with the media Magnet catalog only')
        if drill and (source,path)!=('media',MAGNET_CATALOG):
            raise ValueError('Restore drill supports only the media Magnet catalog')
        if not automation_metadata_path(source,path):
            raise ValueError('Use an approved backup metadata path')
        if not isinstance(selector,str) or not re.fullmatch(r'(?:latest|previous|[a-f0-9]{8,64})',selector):
            raise ValueError('Choose latest, previous or a published snapshot ID')
        if not volume_ready(self.cfg['store']):
            raise ValueError('Backup storage unavailable')
        if exact_entry is not None:
            if not drill or exact_entry.get('snapshot')!=selector:
                raise ValueError('The exact drill snapshot did not match')
            entry=exact_entry
        else:
            with self.db() as db:
                state=generations.load(db)
            choices={label:((state.get(label) or {}).get('sources',{}).get(source) or {})
                     for label in ('latest','previous')}
            if selector in choices:
                entry=choices[selector]
            else:
                by_id={x['snapshot']:x for x in choices.values()
                       if x.get('snapshot') and x['snapshot'].startswith(selector)}
                if len(by_id)!=1:
                    raise ValueError('The snapshot is not published or is ambiguous')
                entry=next(iter(by_id.values()))
        snapshot=entry.get('snapshot')
        if not snapshot or not re.fullmatch(r'[a-f0-9]{64}',snapshot):
            raise ValueError('No published snapshot for that source')

        def listing(target):
            for line in self.repository_command(source,'--no-lock','ls','--json',snapshot,target,timeout=8).splitlines():
                node=json.loads(line)
                if node.get('path')==target and node.get('type')=='file':
                    return node
            return None

        # Membership checks only the consistent export, never a live or raw SQLite copy.
        node=listing(path) if magnet_hash is None and not drill else None
        mapped=False
        if node is None and path in AUTOMATION_SOURCE_FILES.get(source,set()) and path.endswith(('.db','.sqlite','.sqlite3')):
            manifest=entry.get('inventory_path')
            if not isinstance(manifest,str) or not manifest.startswith('/') or PurePosixPath(manifest).name!='inventory.json':
                raise ValueError('Snapshot export manifest unavailable')
            parent=PurePosixPath(manifest).parent
            exports=json.loads(self.repository_command(source,'--no-lock','dump',snapshot,
                               str(parent/'exports.json'),timeout=8))
            target=next((x.get('backup') for x in exports if x.get('source')==path),None)
            if isinstance(target,str):
                internal=PurePosixPath(target)
                if internal.is_relative_to(parent) and '..' not in internal.parts:
                    node=listing(target)
                    mapped=node is not None
        if magnet_hash is not None or drill:
            if not mapped or not node:
                raise RuntimeError('No consistent Magnet catalog export in the requested snapshot')
            payload=self.catalog_dump(source,snapshot,target,node.get('size'))
            if drill:
                return {'source':source,'snapshot':snapshot[:12],'bytes':len(payload),
                        **catalog_restore_drill(payload,magnet_hash)}
            return {'present':catalog_contains(payload,magnet_hash)}
        return {'source':source,'snapshot':snapshot[:12],'path':path,'exists':node is not None,
                'size_bytes':node.get('size') if node else None,'database_export':mapped}

    def automation(self,ip,authorization,data):
        self.automation_identity(ip,authorization)
        if data=={'op':'check'}:
            return {'ready':self.active() and volume_ready(self.cfg['store'])}
        if data.get('op')!='start' or not isinstance(data.get('day'),str):
            raise ValueError('Expected a dated full backup request')
        return {'queued':len(self.backup_all(data['day']))}

    def backup_all(self,automation_day=None):
        if not self.active() or not volume_ready(self.cfg['store']):raise ValueError('Backups paused or storage unavailable')
        with self.db() as db:
            day=datetime.datetime.now(ZoneInfo('@@site.timezone@@')).date().isoformat()
            if automation_day is not None:
                if automation_day!=day:raise ValueError('Request date expired')
                if db.execute("SELECT 1 FROM settings WHERE key='last_full_day' AND value=?",(day,)).fetchone():
                    return []
            state=generations.load(db);pending=state['pending']
            if state['cleanup'] and not pending:raise ValueError('Finishing the previous backup; retry shortly')
            active=db.execute("SELECT id FROM jobs WHERE status='running'").fetchall()
            if active and (not pending or not pending.get('blocked') or any(r['id'] not in pending['jobs'].values() for r in active)):
                raise ValueError('Wait for unrelated active work to finish')
            if pending:
                if not pending.get('blocked'):raise ValueError('Full-lab backup already in progress')
                wanted=[ident for ident in self.cfg['devices'] if ident not in pending['sources']]
            else:
                if db.execute("SELECT id FROM jobs WHERE status='queued'").fetchone():raise ValueError('Wait for queued work')
                wanted=list(self.cfg['devices'])
            jobs={}
            for ident in wanted:
                old=pending['jobs'].get(ident) if pending else None
                row=db.execute('SELECT status FROM jobs WHERE id=?',(old,)).fetchone() if old else None
                if row and row[0] in ('queued','running'):jobs[ident]=old;continue
                key=secrets.token_hex(16);jobs[ident]=key;spec=self.cfg['devices'][ident]
                payload={'id':key,'device':ident,'action':'backup','initialize':True,'batch':True}
                db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                  (key,ident,spec['agent'],'backup','queued',time.time(),None,None,json.dumps(payload),'{}','{}'))
            if pending:
                pending['jobs'].update(jobs);pending['blocked']=False;state['cleanup']=False;generations.save(db,state)
            else:generations.begin(db,jobs,automation_day if datetime.date.fromisoformat(day).weekday()==6 else None)
            db.execute("INSERT OR REPLACE INTO settings VALUES('last_full_day',?)",(day,))
        return list(jobs.values())

    def cleanup_generations(self):
        if not volume_ready(self.cfg['store']):return
        with self.db() as db:
            state=generations.load(db)
            if state['pending']:
                pending=state['pending']
                for ident,job in pending['jobs'].items():
                    row=db.execute('SELECT status FROM jobs WHERE id=?',(job,)).fetchone()
                    if ident not in pending['sources'] and (not row or row[0] in ('failed','partial','cancelled','interrupted')):
                        pending['blocked']=True;generations.save(db,state);break
                atomic_json(Path(self.cfg['store'])/'generations.json',state)
                return
            if not state['cleanup'] or db.execute("SELECT id FROM jobs WHERE status='running'").fetchone():return
        atomic_json(Path(self.cfg['store'])/'generations.json',state)
        # Dispatch is gated while cleanup is pending. Snapshot changes are made
        # only here, after durable generation publication, never on source agents.
        plans=[]
        for ident in self.cfg['devices']:
            snapshots=self.snapshots(ident,all_snapshots=True);keep=generations.retained(state,ident)
            known={x['id'] for x in snapshots}
            if not keep<=known:raise RuntimeError('Missing generation snapshot; retention stopped: '+ident)
            plans.append((ident,sorted(known-keep)))
        for ident,remove in plans:
            if remove:self.repository_command(ident,'forget',*remove,'--prune',timeout=7200)
        atomic_bytes(Path(self.cfg['store'])/'homelab-recovery-kit.zip',self.recovery_kit())
        with self.db() as db:
            state=generations.load(db);state['cleanup']=False;generations.save(db,state)
        atomic_json(Path(self.cfg['store'])/'generations.json',state)

    def status(self):
        with self.db() as db:
            agents={r['id']:dict(r) for r in db.execute('SELECT * FROM agents')}
            devices=[]
            for ident,spec in self.cfg['devices'].items():
                a=agents.get(spec['agent'],{});details=json.loads(a.get('details','{}'))
                latest=db.execute("SELECT * FROM jobs WHERE device=? AND action='backup' ORDER BY created DESC LIMIT 1",(ident,)).fetchone()
                success=next((r for r in db.execute("SELECT finished,result FROM jobs WHERE device=? AND action='backup' AND status IN ('success','partial') ORDER BY finished DESC",(ident,)) if json.loads(r['result']).get('data_complete',False)),None)
                latest_result=json.loads(latest['result']) if latest else {}
                devices.append({'id':ident,'name':spec['name'],'kind':spec['kind'],'address':spec.get('address',''),
                    'online':time.time()-a.get('seen',0)<75,'last_seen':a.get('seen'),
                    'last_backup':latest['finished'] if latest else None,'last_status':latest['status'] if latest else 'never','last_data_complete':latest_result.get('data_complete',False),
                    'last_verified':success['finished'] if success else None,'coverage':spec['coverage'],
                    'warnings':spec.get('warnings',[])+details.get('warnings',[]),
                    'agent_root':details.get('root',False),'sources':details.get('sources',[])})
            jobs=[]
            for r in db.execute('SELECT * FROM jobs ORDER BY created DESC LIMIT 80'):
                progress=json.loads(r['progress'])
                jobs.append({k:r[k] for k in ['id','device','action','status','created','started','finished']} |
                            {'progress':progress,'result':json.loads(r['result'])})
            host=json.loads(agents.get('proxmox',{}).get('details','{}'))
        ready=volume_ready(self.cfg['store']);disk=shutil.disk_usage(self.cfg['store']) if ready else None
        with self.db() as db:
            sets=generations.load(db);last_full_backup=generations.completed_at(db,sets)
        return {'last_full_backup':last_full_backup,'generations':sets,'activated':self.active(),'timezone':'@@site.timezone@@','schedule':'Managed by i3mation',
                'preferred_export_uuid':self.cfg.get('export_uuid'),'devices':devices,'jobs':jobs,'external_drives':host.get('external_drives',[]),
                'storage':{'ready':ready,'total':disk.total if disk else 0,'used':disk.used if disk else 0,'free':disk.free if disk else 0},
                'notice':'Scheduled and manual backups remain paused until the initial backup is authorized.' if not self.active() else 'Manage the schedule in i3mation. Manual full runs rotate generations. Individual runs update latest. External copies are manual.'}

    def heartbeat(self,agent,details):
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO agents VALUES(?,?,?)',(agent,time.time(),json.dumps(details)))
            # A worker restart cannot leave an orphaned running badge forever.
            if not details.get('busy'):
                rows=db.execute("SELECT id,started FROM jobs WHERE agent=? AND status='running'",(agent,)).fetchall()
                for row in rows:
                    if time.time()-(row['started'] or 0)>90:
                        db.execute("UPDATE jobs SET status='interrupted',finished=?,result=? WHERE id=?",(time.time(),json.dumps({'error':'Agent restarted or lost the running operation. Inspect before retrying.'}),row['id']))

    def next_job(self,agent):
        if not self.active() or not volume_ready(self.cfg['store']):return None
        if shutil.disk_usage(self.cfg['store']).free<min(150_000_000_000,shutil.disk_usage(self.cfg['store']).total*.15):return None
        with self.db() as db:
            running=db.execute("SELECT agent,action FROM jobs WHERE status='running'").fetchall()
            if any(x['agent']==agent for x in running):return None
            row=db.execute("SELECT * FROM jobs WHERE agent=? AND status='queued' ORDER BY created LIMIT 1",(agent,)).fetchone()
            if not row:return None
            state=generations.load(db);pending=state['pending']
            if pending and pending.get('blocked'):return None
            if state['cleanup'] and not pending:return None
            if row['action']=='backup':
                if len(running)>=2 or any(x['action']!='backup' for x in running):return None
            elif running:return None
            payload=json.loads(row['payload'])
            cid={'media':@@container.media@@,'gateway':@@container.gateway@@,'backup':@@container.backup@@,'sentinal':@@container.sentinal@@,'lapi':@@container.lapi@@}.get(row['device'])
            if cid and row['action']=='backup':
                host=db.execute("SELECT seen,details FROM agents WHERE id='proxmox'").fetchone()
                if not host or time.time()-host['seen']>75:return None
                config=json.loads(host['details']).get('container_configs',{}).get(str(cid))
                if not config:return None
                payload['container_config']=config
            db.execute("UPDATE jobs SET status='running',started=? WHERE id=?",(time.time(),row['id']))
            return payload

    def complete(self,agent,data):
        with self.lock:return self._complete_locked(agent,data)

    def _complete_locked(self,agent,data):
        with self.db() as db:
            row=db.execute('SELECT id,agent,status,device,action FROM jobs WHERE id=?',(data['job'],)).fetchone()
            if not row or row['agent']!=agent:raise ValueError('Job does not belong to this agent')
            if row['status'] in ['success','partial','failed','cancelled','interrupted']:return
            result=data['result'];status=result.get('status')
            if status not in ['success','partial','failed']:raise ValueError('Invalid job result')
            db.execute('UPDATE jobs SET status=?,finished=?,result=? WHERE id=?',(status,time.time(),json.dumps(result),data['job']))
            if row['action']=='backup':generations.accept(db,row,result,self.cfg['devices'])
        if row['action']=='backup':
            with self.db() as db:state=generations.load(db)
            atomic_json(Path(self.cfg['store'])/'generations.json',state)

    def export(self,uuid):
        with self.lock:return self._export_locked(uuid)

    def _export_locked(self,uuid):
        if not re.fullmatch('[a-fA-F0-9-]{8,64}',uuid):raise ValueError('Select a drive UUID')
        sources=[];required=0
        with self.db() as db:
            if db.execute("SELECT id FROM jobs WHERE status IN ('queued','running')").fetchone():raise ValueError('Wait for the current backup or copy to finish')
            if self.cfg.get('export_uuid') and uuid!=self.cfg['export_uuid']:raise ValueError('Select the designated off-site drive')
            sets=generations.load(db)
            for ident,spec in self.cfg['devices'].items():
                entry=(sets['latest'] or {}).get('sources',{}).get(ident)
                if not entry:raise ValueError('No published backup exists for '+spec['name'])
                row=db.execute("SELECT id,result,status FROM jobs WHERE device=? AND action='backup' AND status IN ('success','partial') AND id=? ORDER BY finished DESC LIMIT 1",(ident,entry['job'])).fetchone()
                if not row:raise ValueError('No backup exists for '+spec['name']+'. Complete all sources before exporting.')
                result=json.loads(row['result'])
                sources.append({'id':ident,'name':spec['name'],'password':spec['password'],'snapshot':result['snapshot'],
                    'inventory_path':result['inventory_path'],'inventory_sha256':result['inventory_sha256'],
                    'coverage_status':row['status'],'job_tag':'job:'+row['id'],
                    'repository_bytes':int(execute(['du','-sb',str(self.repo(ident))],timeout=60).split()[0])})
                # Repository files are copied directly; no Restic scan/re-encryption.
                required+=sources[-1]['repository_bytes']
        return self.queue('proxmox','export',{'uuid':uuid,'sources':sources,'required_bytes':required})

    def recovery_kit(self):
        data=io.BytesIO()
        with zipfile.ZipFile(data,'w',zipfile.ZIP_DEFLATED,strict_timestamps=False) as archive:
            recovery={'version':2,'created':time.time(),'volume_uuid':self.cfg['volume_uuid'],
                'repositories':{k:{'password':v['password'],'relative_path':'clients/'+k+'/repo',
                    'name':v['name'],'kind':v.get('kind','linux'),'guide':guide(v)} for k,v in self.cfg['devices'].items()}}
            archive.writestr('recovery-private.json',json.dumps(recovery,indent=2))
            with self.db() as db:archive.writestr('generations.json',json.dumps(generations.load(db),indent=2))
            archive.writestr('READ-ME-FIRST.txt','PRIVATE: contains backup unlock passwords. Keep this kit separately and securely.\nInstall Python3, Restic and Git on your recovery computer. Attach and mount the backup disk without formatting it. Use a separate writable recovery workspace.\nMaster: sudo sh recovery/restore-all.sh --disk /mounted/backup-drive --workdir /separate/recovery-workspace\nOne device: sudo sh recovery/restore-mac.sh --disk /mounted/backup-drive --workdir /separate/recovery-workspace\nReplace mac with linux, workstation, pi, proxmox, media, gateway, backup, sentinal, lapi or network. Linux/Pi/Proxmox full restores require a reimaged, separately mounted OFFLINE target. Container wrappers run on the replacement Proxmox host. Mac runs on the reinstalled Mac from a different admin account. Scripts prompt before manual steps and writes; they never format or reboot. Read recovery/README.md first.\nNo original dashboard is required. No restore is possible until an actual backup exists.\n')
            for name in ['agent.py','common.py','copy_progress.py','README.md']:
                if (ROOT/name).exists():archive.write(ROOT/name,name)
            for path in sorted((ROOT/'recovery').rglob('*')):
                if path.is_file() and '__pycache__' not in path.parts and path.suffix!='.pyc':
                    archive.write(path,str(path.relative_to(ROOT)))
        return data.getvalue()

    def maintenance(self):
        while True:
            try:
                self.cleanup_generations()
            except Exception as error:self.event('Maintenance: '+str(error)[:250])
            time.sleep(20)


class Handler(BaseHTTPRequestHandler):
    server_version='HomelabBackup'
    def log_message(self,fmt,*args):pass
    @property
    def control(self):return self.server.control
    def respond(self,status,data,ctype='application/json',cookie=None):
        body=json.dumps(data).encode() if ctype=='application/json' else data
        self.send_response(status);self.send_header('Content-Type',ctype);self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'self'; base-uri 'none'")
        if cookie:self.send_header('Set-Cookie',cookie)
        self.end_headers();self.wfile.write(body)
    def session(self):
        if self.headers.get('X-Command-Session'):
            import launcher_auth
            return bool(launcher_auth.verify(self.headers,'backup'))
        try:
            value=SimpleCookie(self.headers.get('Cookie',''))['backup_session'].value
            expires,signature=value.split('.')
            expected=hmac.new(self.control.cfg['session_secret'].encode(),expires.encode(),hashlib.sha256).hexdigest()
            return int(expires)>time.time() and hmac.compare_digest(signature,expected)
        except Exception:return False
    def agent(self):
        ident=self.headers.get('X-Agent-ID','');token=self.headers.get('Authorization','')
        expected=self.control.cfg['agents'].get(ident)
        if expected and hmac.compare_digest(token,'Bearer '+expected):return ident
        raise PermissionError('Invalid agent identity')
    def body(self):
        length=int(self.headers.get('Content-Length','0'))
        if not 0<length<=2000000:raise ValueError('Invalid request size')
        value=json.loads(self.rfile.read(length))
        if not isinstance(value,dict):raise ValueError('Expected an object')
        return value
    def allowed(self):
        host=urlsplit('http://'+self.headers.get('Host','')).hostname
        return host in ['@@address.media@@','127.0.0.1','localhost']
    def do_GET(self):
        try:
            path=urlsplit(self.path).path
            if self.server.agent_only:
                if path!='/agent/next':return self.respond(404,{'error':'Not found'})
                return self.respond(200,{'job':self.control.next_job(self.agent())})
            if not self.allowed():raise PermissionError('Open through the homelab address')
            if path=='/api/session':return self.respond(200,{'authenticated':self.session()})
            static={'/':'index.html','/app.js':'app.js','/style.css':'style.css','/manifest.webmanifest':'manifest.webmanifest'}
            if path in static:
                mime={'/':'text/html; charset=utf-8','/app.js':'text/javascript','/style.css':'text/css','/manifest.webmanifest':'application/manifest+json'}[path]
                return self.respond(200,(ROOT/'static'/static[path]).read_bytes(),mime)
            if not self.session():raise PermissionError('Enter your access code')
            if path=='/api/status':return self.respond(200,self.control.status())
            if path=='/api/recovery-kit':return self.respond(200,self.control.recovery_kit(),'application/zip')
            return self.respond(404,{'error':'Not found'})
        except PermissionError as error:self.respond(401,{'error':str(error)})
        except (ValueError,KeyError) as error:self.respond(400,{'error':str(error)})
        except Exception as error:self.respond(503,{'error':str(error)[:400]})
    def do_POST(self):
        try:
            path=urlsplit(self.path).path;data=self.body()
            if self.server.agent_only:
                if path=='/automation/source':
                    try:
                        result=self.control.automation_source(self.client_address[0],
                            self.headers.get('Authorization',''),data)
                    except PermissionError:
                        return self.respond(403,{'error':'Forbidden'})
                    except ValueError as error:
                        return self.respond(409,{'error':str(error)[:140]})
                    except Exception:
                        return self.respond(503,{'error':'Backup source lookup unavailable'})
                    return self.respond(200,result)
                if path=='/automation/full':
                    try:
                        result=self.control.automation(self.client_address[0],self.headers.get('Authorization',''),data)
                    except PermissionError:
                        return self.respond(403,{'error':'Forbidden'})
                    return self.respond(200,result)
                agent=self.agent()
                if path=='/agent/heartbeat':self.control.heartbeat(agent,data)
                elif path=='/agent/complete':self.control.complete(agent,data)
                elif path=='/agent/progress':
                    with self.control.db() as db:
                        db.execute('UPDATE jobs SET progress=? WHERE id=? AND agent=? AND status=\'running\'',(json.dumps(data['progress']),data['job'],agent))
                    disk=shutil.disk_usage(self.control.cfg['store'])
                    return self.respond(200,{'ok':True,'stop':disk.free<min(150_000_000_000,disk.total*.15)})
                else:return self.respond(404,{'error':'Not found'})
                return self.respond(200,{'ok':True})
            if not self.allowed() or self.headers.get('Origin')!='https://'+self.headers.get('Host',''):raise PermissionError('Open this page directly')
            if self.headers.get('Content-Type','').split(';')[0]!='application/json':raise ValueError('JSON required')
            if path=='/api/login':
                with self.control.lock:
                    pin=str(data.get('code',''))[:64]
                    digest=hashlib.pbkdf2_hmac('sha256',pin.encode(),base64.b64decode(self.control.cfg['pin_salt']),210000).hex()
                    if not hmac.compare_digest(digest,self.control.cfg['pin_hash']):raise PermissionError('Incorrect access code')
                expires=str(int(time.time())+30*86400);signature=hmac.new(self.control.cfg['session_secret'].encode(),expires.encode(),hashlib.sha256).hexdigest()
                return self.respond(200,{'ok':True},cookie='backup_session='+expires+'.'+signature+'; HttpOnly; Secure; SameSite=Strict; Path=/')
            if not self.session():raise PermissionError('Enter your access code')
            if path=='/api/logout':return self.respond(200,{'ok':True},cookie='backup_session=; Max-Age=0; HttpOnly; Secure; SameSite=Strict; Path=/')
            if path=='/api/backup':return self.respond(202,{'job':self.control.queue(data['device'])})
            if path=='/api/backup-all':return self.respond(202,{'jobs':self.control.backup_all()})
            if path=='/api/export':return self.respond(202,{'job':self.control.export(data['uuid'])})
            return self.respond(404,{'error':'Not found'})
        except PermissionError as error:self.respond(401,{'error':str(error)})
        except (ValueError,KeyError) as error:self.respond(409,{'error':str(error)})
        except Exception as error:self.respond(503,{'error':str(error)[:400]})


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--activate',action='store_true');args=parser.parse_args()
    config=json.loads(Path(os.environ.get('HOMELAB_BACKUP_CONFIG','/etc/homelab-backup/server.json')).read_text())
    control=Control(config)
    if args.activate:control.activate();print('Backup dispatch activated. No job started by this command.');return
    web=ThreadingHTTPServer(('0.0.0.0',@@port.backup_ui@@),Handler);web.control=control;web.agent_only=False;web.daemon_threads=True
    agent=ThreadingHTTPServer(('0.0.0.0',@@port.backup_agent@@),Handler);agent.control=control;agent.agent_only=True;agent.daemon_threads=True
    tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);tls.load_cert_chain(config['certificate'],config['certificate_key'])
    agent.socket=tls.wrap_socket(agent.socket,server_side=True)
    threading.Thread(target=agent.serve_forever,daemon=True).start()
    threading.Thread(target=control.maintenance,daemon=True).start()
    web.serve_forever()


if __name__=='__main__':main()
