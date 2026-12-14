#!/usr/bin/env python3
"""Boot-persistent source worker. Only fixed backup/restore/export operations run."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import pwd
import grp
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import tempfile
import urllib.error
import urllib.request
from copy_progress import parse_progress
from common import export_sqlite, atomic_bytes, atomic_json, execute, repo_env, restic_args, VOLUME_UUID

PRIMARY_STORE = Path('@@path.backup@@/backup-store')

CONFIG = Path(os.environ.get('HOMELAB_BACKUP_AGENT_CONFIG', '/etc/homelab-backup-agent.json'))


class Agent:
    def __init__(self, config):
        self.cfg = config;self.busy = None;self.progress = {};self.stop = threading.Event()
        self.state = Path(config.get('state', '/var/lib/homelab-backup'))
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.tls = ssl.create_default_context(cafile=config['ca_file'])
        self.last_report = 0
        self.process = None

    def api(self, endpoint, data=None):
        payload = json.dumps(data).encode() if data is not None else None
        request = urllib.request.Request(self.cfg['server'] + '/agent/' + endpoint,
            data=payload, headers={'Authorization': 'Bearer ' + self.cfg['token'],
                                  'X-Agent-ID': self.cfg['id'], 'Content-Type': 'application/json'})
        with urllib.request.urlopen(request, context=self.tls, timeout=30) as response:
            return json.load(response)

    def local_repo(self, device):
        spec = self.cfg['devices'][device]
        env = repo_env(spec['password'])
        env['RESTIC_CACHE_DIR'] = str(self.state / 'cache')
        env['RESTIC_REPOSITORY'] = spec['repository']
        env['HOMELAB_BACKUP_SFTP_COMMAND'] = spec.get('ssh_command', '')
        return spec, env

    def command(self, args, env=None, timeout=120):
        return execute(args, env, timeout)

    def report(self, **values):
        self.progress.update(values)
        if self.busy and (time.time() - self.last_report > 4 or values.get('force')):
            try:
                reply = self.api('progress', {'job': self.busy, 'progress': self.progress})
                if reply.get('stop') and self.process:self.process.terminate()
            except Exception:pass
            self.last_report = time.time()

    def stream(self, args, env):
        self.report(phase='Running ' + args[1], force=True)
        p = subprocess.Popen(restic_args(args, env), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.process = p
        tail = [];error_count=0
        error_log=self.state/'errors'/(str(self.busy or 'manual')+'.jsonl')
        error_log.parent.mkdir(mode=0o700,exist_ok=True)
        for line in p.stdout:
            try:
                item = json.loads(line)
                if item.get('message_type') in ('status', 'summary'):
                    self.report(phase=item['message_type'], bytes_done=item.get('bytes_done', item.get('total_bytes_processed', 0)),
                        total_bytes=item.get('total_bytes', 0), files_done=item.get('files_done', 0),
                        percent=.99 if item.get('message_type')=='summary' else item.get('percent_done'))
                if item.get('message_type') == 'error':
                    error_count+=1;tail.append(str(item.get('error', 'Unreadable source file'))[:600])
                    with error_log.open('a') as log:
                        os.fchmod(log.fileno(),0o600);log.write(json.dumps(item)+'\n')
            except ValueError:tail.append(line.strip()[:600])
            tail = tail[-12:]
        code = p.wait()
        self.process = None
        self.backup_error_count=error_count;self.backup_error_log=str(error_log) if error_count else None
        return code, '\n'.join(tail)

    def preflight(self):
        warnings = [];details = []
        for ident, spec in self.cfg['devices'].items():
            missing = [p for p in spec['roots'] if not Path(p).exists()]
            if missing:warnings.append(ident + ': missing roots ' + ', '.join(missing))
            details.append({'id': ident, 'roots': spec['roots'], 'missing': missing})
        if sys.platform == 'darwin':
            for p in ['/Users/' + self.cfg.get('user', '@@user.mac@@') + '/Library/Mail',
                      '/Users/' + self.cfg.get('user', '@@user.mac@@') + '/Library/Safari']:
                try:
                    if Path(p).exists():list(os.scandir(p))
                except PermissionError:warnings.append('Full Disk Access required: ' + p)
        configs = {}
        if self.cfg['id'] == 'proxmox':
            for cid in [@@container.media@@,@@container.gateway@@,@@container.backup@@,@@container.sentinal@@,@@container.lapi@@]:
                path=Path('/etc/pve/lxc')/(str(cid)+'.conf')
                if path.is_file():configs[str(cid)]=path.read_text()
        return {'hostname': socket.gethostname(), 'platform': platform.platform(),
                'root': os.geteuid() == 0, 'restic': shutil.which('restic') or self.cfg.get('restic'),
                'warnings': warnings, 'sources': details, 'busy': self.busy,
                'external_drives': self.drives() if self.cfg['id'] == 'proxmox' else [],
                'container_configs': configs}

    def drives(self):
        try:
            tree = json.loads(self.command(['lsblk', '-J', '-b', '-o', 'NAME,TYPE,SIZE,FSTYPE,UUID,MOUNTPOINTS,MODEL,SERIAL,TRAN']))
            out = []
            for disk in tree['blockdevices']:
                if disk.get('tran') != 'usb':continue
                for part in disk.get('children', []):
                    if part.get('uuid') in [VOLUME_UUID, '@@volume.media@@', '@@volume.archives@@']:continue
                    if part.get('fstype'):
                        out.append({'uuid': part.get('uuid'), 'model': disk.get('model'), 'serial': disk.get('serial'),
                            'size': part.get('size'), 'filesystem': part.get('fstype'),
                            'mounts': [m for m in part.get('mountpoints', []) if m],
                            'eligible': part.get('fstype') == 'ext4' and (not self.cfg.get('export_uuid') or part.get('uuid')==self.cfg['export_uuid'])})
            return out
        except Exception:return []

    def export_state(self, ident, spec):
        root = self.state / 'recovery' / ident;root.mkdir(parents=True, exist_ok=True)
        inventory = self.collect_inventory(ident, spec)
        warnings = list(spec.get('coverage_warnings', []))
        exports = []
        self.export_git(root, spec, exports, warnings)
        self.export_databases(root, spec, exports, warnings)
        if self.cfg['id'] == 'media':
            self.export_plex(root, exports, warnings)
        if self.cfg['id'] == 'pi':
            self.export_pihole(root, exports, warnings)
        atomic_json(root / 'inventory.json', inventory);atomic_json(root / 'exports.json', exports)
        return root, warnings

    def collect_inventory(self, ident, spec):
        inventory = {'time': time.time(), 'id': ident, 'hostname': socket.gethostname(),
                     'platform': platform.platform(), 'architecture':platform.machine(),
                     'system':platform.system(), 'uid': os.geteuid(), 'roots': spec['roots'], 'exclusions': spec.get('excludes', [])}
        inventory['accounts']=[{'name':u.pw_name,'uid':u.pw_uid,'gid':u.pw_gid,'home':u.pw_dir,'shell':u.pw_shell} for u in pwd.getpwall()]
        inventory['recovery_version']=2
        inventory['groups']=[{'name':g.gr_name,'gid':g.gr_gid,'members':g.gr_mem} for g in grp.getgrall()]
        inventory['source_volumes']=[]
        if sys.platform!='darwin':
            for path in spec['roots']:
                try:
                    mount=json.loads(self.command(['findmnt','-J','--target',path,'-o','TARGET,UUID,FSTYPE']))['filesystems'][0]
                    inventory['source_volumes'].append({'path':path,'mountpoint':mount['target'],'uuid':mount.get('uuid'),
                        'separate_data':bool(mount.get('uuid') and Path(path).stat().st_dev!=Path('/').stat().st_dev and not path.startswith('/boot')),
                        'separate_boot':bool(mount.get('uuid') and Path(path).stat().st_dev!=Path('/').stat().st_dev and path.startswith('/boot'))})
                except Exception:pass
        commands = {'services': ['systemctl', 'list-unit-files', '--no-pager'],
                    'packages': ['dpkg-query', '-W'], 'disks': ['lsblk', '-J', '-b', '-O'],
                    'network': ['ip', '-j', 'address'], 'routes': ['ip', '-j', 'route'],
                    'mounts': ['findmnt', '--json'], 'firewall': ['nft', 'list', 'ruleset']}
        if sys.platform == 'darwin':
            commands = {'disks': ['diskutil', 'list', '-plist'], 'network': ['ifconfig'],
                        'power': ['pmset', '-g'], 'packages': ['pkgutil', '--pkgs'],
                        'launchd': ['launchctl', 'print', 'system']}
        for name, cmd in commands.items():
            try:inventory[name] = self.command(cmd, timeout=60)
            except Exception as e:inventory[name] = 'Unavailable: ' + str(e)[:200]
        if self.cfg['id'] == 'proxmox':
            for cid in [@@container.media@@,@@container.gateway@@,@@container.backup@@,@@container.sentinal@@,@@container.lapi@@]:
                try:inventory['ct'+str(cid)] = self.command(['pct', 'config', str(cid)])
                except Exception as e:inventory['ct'+str(cid)] = str(e)[:200]
        return inventory

    def export_git(self, root, spec, exports, warnings):
        for gitdir in spec.get('git_dirs', []):
            target = root / ('git-' + hashlib.sha256(gitdir.encode()).hexdigest()[:10] + '.bundle')
            try:
                self.command(['git', '--git-dir='+gitdir, 'bundle', 'create', str(target), '--all'], timeout=600)
                metadata=root/('git-meta-'+hashlib.sha256(gitdir.encode()).hexdigest()[:10]);metadata.mkdir(exist_ok=True)
                for name in ['config','HEAD','description']:
                    if (Path(gitdir)/name).is_file():shutil.copy2(Path(gitdir)/name,metadata/name)
                if (Path(gitdir)/'hooks').is_dir():shutil.copytree(Path(gitdir)/'hooks',metadata/'hooks',dirs_exist_ok=True)
                state=Path(gitdir).stat()
                exports.append({'source': gitdir, 'backup': str(target),'type':'git','metadata':str(metadata),'uid':state.st_uid,'gid':state.st_gid})
            except Exception as e:warnings.append('Git recovery bundle failed: ' + str(e)[:180])

    def export_databases(self, root, spec, exports, warnings):
        # SQLite online backups preserve databases without copying a changing WAL.
        databases = list(spec.get('sqlite', []))
        if self.cfg['id'] in ('mac','linux','workstation'):
            homes=Path('/Users' if sys.platform=='darwin' else '/home')
            patterns=['Library/Safari/History.db','Library/Application Support/Firefox/Profiles/*/*.sqlite',
                      'Library/Application Support/Google/Chrome/*/History',
                      '.mozilla/firefox/*/*.sqlite','.config/google-chrome/*/History',
                      '.config/chromium/*/History']
            for pattern in patterns:
                try:databases.extend(str(p) for p in homes.glob('*/'+pattern) if p.is_file())
                except PermissionError:warnings.append('Browser database discovery needs additional file access')
        for source in dict.fromkeys(databases):
            p = Path(source)
            if not p.exists():warnings.append('Missing database: ' + source);continue
            target = root / (hashlib.sha256(source.encode()).hexdigest()[:12] + '.sqlite3')
            try:
                self.report(phase='Preparing database: '+p.name,percent=None,force=True)
                export_sqlite(p,target)
                state=p.stat();exports.append({'source': source, 'backup': str(target),'uid':state.st_uid,'gid':state.st_gid,'mode':state.st_mode & 0o7777})
            except Exception as e:warnings.append('Database export failed: ' + source + ': ' + str(e)[:180])

    def export_plex(self, root, exports, warnings):
        plex = Path('/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Plug-in Support/Databases')
        for p in plex.glob('*.db'):
            target = root / p.name
            try:
                # Plex's SQLite build understands its custom collations/functions.
                binary = '/usr/lib/plexmediaserver/Plex SQLite'
                self.command([binary, str(p), ".backup '" + str(target).replace("'", "''") + "'"], timeout=300)
                state=p.stat();exports.append({'source': str(p), 'backup': str(target),'uid':state.st_uid,'gid':state.st_gid,'mode':state.st_mode & 0o7777})
            except Exception as e:warnings.append('Plex database export failed: ' + str(e)[:180])

    def export_pihole(self, root, exports, warnings):
        try:
            # Passing a filename means IMPORT in Pi-hole v6; export has no argument.
            subprocess.run(['pihole-FTL', '--teleporter'], cwd=root, capture_output=True,
                           text=True, timeout=60, check=True)
            archives = sorted(root.glob('*teleporter*.zip'), key=lambda p:p.stat().st_mtime)
            if not archives:raise RuntimeError('No Teleporter archive generated')
            for old in archives[:-1]:old.unlink()
            exports.append({'source':'Pi-hole','backup':str(archives[-1])})
        except Exception as e:warnings.append('Pi-hole export failed: ' + str(e)[:180])

    def source_volumes(self, spec):
        roots = list(spec['roots']);warnings = []
        # Appliance records are a scoped source on a shared host, not a host backup.
        if spec.get('kind') == 'network':return list(dict.fromkeys(roots)), warnings
        for volume in spec.get('extra_volumes', []):
            uuid = volume['uuid'];target = Path('@@path.sources@@') / uuid
            if not re.fullmatch('[a-fA-F0-9-]{8,64}', uuid):raise RuntimeError('Invalid source UUID')
            device = Path('/dev/disk/by-uuid') / uuid
            if not device.exists():warnings.append('Source drive missing: ' + uuid);continue
            mounted = subprocess.run(['findmnt', '-n', '-o', 'TARGET', '--source', str(device.resolve())], capture_output=True, text=True)
            if mounted.returncode == 0:target = Path(mounted.stdout.splitlines()[0])
            else:
                target.mkdir(parents=True, exist_ok=True)
                opts = 'ro,noload' if volume['filesystem'] == 'ext4' else 'ro'
                try:self.command(['mount', '-o', opts, str(device), str(target)])
                except Exception as e:warnings.append('Source drive could not mount read-only: ' + str(e)[:200]);continue
            roots.append(str(target))
        # Include mounted local data volumes, while excluding the repositories,
        # media payload disk and duplicate protected/special mounts.
        if self.cfg['id'] in ('mac','linux','workstation','pi','proxmox'):
            if sys.platform == 'darwin':
                for mount in Path('/Volumes').iterdir():
                    if mount.is_mount() and mount.resolve() not in [Path('/'),Path('/System/Volumes/Data')]:roots.append(str(mount))
            else:
                try:
                    tree=json.loads(self.command(['findmnt','-J','-o','TARGET,SOURCE,FSTYPE']))
                    def visit(nodes):
                        for node in nodes:
                            target=node.get('target','');source=node.get('source','')
                            blocked=any(target==p or target.startswith(p+'/') for p in
                                ['@@path.library@@','/srv/i3nternet','@@path.store@@','/mnt/i3nternet','@@path.backup@@','@@path.media@@','@@path.external@@'])
                            if source.startswith('/dev/') and not blocked and node.get('fstype') in ('ext4','xfs','btrfs','vfat','exfat','hfsplus','ntfs3'):
                                roots.append(target)
                            visit(node.get('children',[]))
                    visit(tree['filesystems'])
                except Exception as e:warnings.append('Mounted data-drive discovery failed: '+str(e)[:150])
        return list(dict.fromkeys(roots)), warnings

    def backup(self, job):
        ident = job['device'];spec, env = self.local_repo(ident)
        self.report(phase='Checking source and preparing recovery exports', force=True)
        roots, warnings = self.source_volumes(spec)
        recovery, export_warnings = self.export_state(ident, {**spec,'roots':roots});warnings += export_warnings
        if job.get('container_config'):(recovery/'container-config.txt').write_text(job['container_config'])
        warnings += self.preflight()['warnings']
        for root in roots:
            if not Path(root).exists():raise RuntimeError('Required source is missing: ' + root)
        restic = self.cfg.get('restic', 'restic')
        # Initialization is gated by the coordinator; no agent initializes during setup.
        probe = subprocess.run(restic_args([restic, 'cat', 'config'],env), env=env, capture_output=True, text=True, timeout=60)
        if probe.returncode:
            if job.get('initialize'):
                self.command([restic, 'init', '--repository-version', '2'], env, timeout=90)
            else:raise RuntimeError('Repository unavailable or uninitialized; refusing implicit initialization')
        cmd = [restic, 'backup', '--json', '--one-file-system', '--host', ident, '--tag', 'job:'+job['id']]
        for pattern in spec.get('excludes', []):cmd += ['--exclude', pattern]
        for entry in json.loads((recovery/'exports.json').read_text()):
            source=entry['source']
            if str(entry['backup']).endswith(('.sqlite3','.db')):
                for suffix in ['', '-wal', '-shm']:
                    cmd += ['--exclude',source+suffix]
                    if sys.platform=='darwin':cmd += ['--exclude','/System/Volumes/Data'+source+suffix]
        cmd += roots + [str(recovery)]
        code, errors = self.stream(cmd, env)
        if code not in (0,3):raise RuntimeError(errors or 'Backup command failed')
        snapshots = json.loads(self.command([restic, 'snapshots', '--json', '--tag', 'job:'+job['id']], env))
        if not snapshots:raise RuntimeError('Backup produced no snapshot')
        snap = snapshots[-1]
        self.report(phase='Verifying backup',percent=None,force=True)
        self.command([restic, 'check'], env, timeout=1800)
        data_complete = code == 0 and not [w for w in warnings if w not in spec.get('coverage_warnings',[])]
        # A restore-readable manifest gives the external copy a known check target.
        manifest = recovery / 'inventory.json'
        return {'status':'success' if data_complete else 'partial','snapshot':snap['id'],
                'data_complete':data_complete,'snapshot_time':snap['time'],'warnings':warnings + ([errors] if code==3 else []),
                'inventory_path':str(manifest),'inventory_sha256':hashlib.sha256(manifest.read_bytes()).hexdigest(),
                'error_count':getattr(self,'backup_error_count',0),'error_log':getattr(self,'backup_error_log',None),'summary':snap.get('summary', {}),'exports':len(json.loads((recovery/'exports.json').read_text()))}

    def external_export(self, job):
        if self.cfg['id'] != 'proxmox':raise RuntimeError('Only the storage host can export drives')
        uuid = job['uuid']
        if self.cfg.get('export_uuid') and uuid!=self.cfg['export_uuid']:raise RuntimeError('Wrong off-site copy drive')
        candidate = next((d for d in self.drives() if d['uuid']==uuid and d['eligible']),None)
        if not candidate:raise RuntimeError('Select an attached external ext4 drive; media/internal disks are excluded. No formatting is performed.')
        target = Path('@@path.external@@') / uuid
        device = Path('/dev/disk/by-uuid') / uuid
        mounted = subprocess.run(['findmnt','-n','-o','TARGET','--source',str(device.resolve())],capture_output=True,text=True)
        owned_mount = mounted.returncode != 0
        if not owned_mount:target=Path(mounted.stdout.splitlines()[0])
        else:
            target.mkdir(parents=True,exist_ok=True);self.command(['mount','-o','nodev,nosuid,noexec',str(device),str(target)])
        actual=self.command(['findmnt','-n','-o','UUID','--target',str(target)]).strip()
        if actual!=uuid:raise RuntimeError('External volume identity mismatch')
        kit=PRIMARY_STORE/'homelab-recovery-kit.zip'
        if not kit.is_file():raise RuntimeError('Primary recovery kit is missing; finish a complete backup first')
        root=target/'.homelab-backup';root.mkdir(mode=0o700,exist_ok=True)
        marker=root/'volume.json'
        if marker.exists() and json.loads(marker.read_text()).get('uuid')!=uuid:raise RuntimeError('External backup marker mismatch')
        atomic_json(marker,{'uuid':uuid,'version':1})
        results=[];coverage=[]
        try:
            reserve=min(10_000_000_000,shutil.disk_usage(target).total*.01)
            required=sum(e['repository_bytes'] for e in job['sources'])
            existing=sum(p.stat().st_size for p in (root/'repos').rglob('*') if p.is_file()) if (root/'repos').exists() else 0
            if shutil.disk_usage(target).free < max(0,required-existing)+reserve:
                raise RuntimeError('Insufficient external space for the file copy')
            atomic_json(root/'copy-in-progress.json',{'job':job['id'],'started':time.time()})
            for index,entry in enumerate(job['sources']):
                source=PRIMARY_STORE/'clients'/entry['id']/'repo'
                actual=self.command(['findmnt','-n','-o','UUID','--target',str(source)]).strip()
                if actual!=VOLUME_UUID:raise RuntimeError('Primary repository volume mismatch')
                dst=root/'repos'/entry['id'];dst.mkdir(parents=True,exist_ok=True)
                def report_copy(done=0,fraction=0):
                    self.report(phase='Copying '+entry['name'],source_name=entry['name'],
                        source_percent=fraction,sources_done=index,sources_total=len(job['sources']),
                        percent=(index+fraction)/len(job['sources']),bytes_done=done,
                        total_bytes=entry['repository_bytes'],estimated=False,force=True)
                report_copy()
                args=['rsync','-a','--delete','--no-inc-recursive','--info=progress2','--outbuf=L',
                      '--exclude=/locks/','--exclude=/snapshots/',str(source)+'/',str(dst)+'/']
                tail = []
                with subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True) as process:
                    self.process = process
                    try:
                        for line in process.stdout:
                            progress = parse_progress(line)
                            if progress:
                                report_copy(progress['bytes_done'],progress['source_percent'])
                            elif line.strip():
                                tail = (tail + [line.strip()])[-8:]
                        code = process.wait()
                    finally:
                        self.process = None
                if code:raise RuntimeError('File copy failed ('+str(code)+'): '+'; '.join(tail))
                # Keep the selected snapshot ID unchanged. Copying encrypted repo
                # files avoids decryption, re-encryption, checking and pruning.
                snapshots=dst/'snapshots';snapshots.mkdir(exist_ok=True)
                for old in snapshots.iterdir():old.unlink()
                shutil.copy2(source/'snapshots'/entry['snapshot'],snapshots/entry['snapshot'])
                locks=dst/'locks'
                if locks.exists():shutil.rmtree(locks)
                results.append({'id':entry['id'],'snapshot':entry['snapshot'],'source_snapshot':entry['snapshot']})
                self.report(phase='Copied '+entry['name'],source_name=entry['name'],source_percent=1,
                    sources_done=len(results),sources_total=len(job['sources']),
                    percent=len(results)/len(job['sources']),force=True)
                if entry['coverage_status']!='success':coverage.append(entry['name']+': source backup has coverage warnings')
            shutil.copy2(kit,root/'homelab-recovery-kit.zip')
            atomic_json(root/'latest-generation.json',{'time':time.time(),'sources':results,'uuid':uuid,'warnings':coverage,'method':'file-copy'})
            (root/'copy-in-progress.json').unlink()
            self.report(phase='Flushing external drive',percent=1,source_percent=None,force=True)

        finally:
            self.process=None;os.sync()
            if owned_mount:self.command(['umount',str(target)],timeout=120)
        return {'status':'partial' if coverage else 'success','uuid':uuid,'sources':results,'warnings':coverage,
                'safely_unmounted':owned_mount,
                'message':'Files copied. Drive unmounted.' if owned_mount else 'Files copied. Drive is still mounted; safely eject before unplugging.'}

    def perform(self, job):
        self.busy=job['id'];self.progress={}
        atomic_json(self.state/'current-job.json',{'id':self.busy,'started':time.time()})
        try:
            if job['action']=='backup':result=self.backup(job)
            elif job['action']=='export':result=self.external_export(job)
            else:raise RuntimeError('Unsupported operation')
        except Exception as error:result={'status':'failed','error':str(error)[:2000]}
        atomic_json(self.state/'last-result.json',{'job':job['id'],'result':result})
        # Keep retrying delivery: a completed backup must survive coordinator outages.
        while not self.stop.is_set():
            try:self.api('complete',{'job':job['id'],'result':result});break
            except Exception:time.sleep(15)
        self.busy=None;self.progress={};atomic_json(self.state/'current-job.json',{})

    def run(self):
        previous=self.state/'last-result.json'
        if previous.exists():
            try:self.api('complete',json.loads(previous.read_text()))
            except Exception:pass
        while not self.stop.is_set():
            try:
                self.api('heartbeat',self.preflight())
                if not self.busy:
                    job=self.api('next').get('job')
                    if job:threading.Thread(target=self.perform,args=(job,),daemon=True).start()
            except Exception as error:print('Coordinator unavailable:',type(error).__name__,flush=True)
            self.stop.wait(20)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--preflight',action='store_true');args=parser.parse_args()
    agent=Agent(json.loads(CONFIG.read_text()))
    if args.preflight:print(json.dumps(agent.preflight(),indent=2))
    else:agent.run()
