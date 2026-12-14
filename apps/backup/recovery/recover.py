#!/usr/bin/env python3
"""Offline, interactive homelab recovery. Never formats disks or overwrites a VM ID."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time

ORDER = ['proxmox','pi','gateway','backup','sentinal','lapi','media','linux','workstation','mac','network']
CONTAINERS = {'media':@@container.media@@,'gateway':@@container.gateway@@,'backup':@@container.backup@@,'sentinal':@@container.sentinal@@,'lapi':@@container.lapi@@}


def confirm(message, expected='DONE', ask=input):
    print('\nMANUAL STEP\n'+message+'\n')
    if ask('Type '+expected+' to continue (anything else stops): ').strip()!=expected:
        raise RuntimeError('Stopped before proceeding. Complete the step and rerun; no automatic approval.')


def safe_child(root, absolute):
    """Map a saved absolute path under a target without following a parent symlink out."""
    root=Path(root).resolve();path=Path(absolute)
    if not path.is_absolute() or '..' in path.parts:raise RuntimeError('Unsafe saved path: '+str(path))
    target=root.joinpath(*path.parts[1:])
    if not target.parent.resolve().is_relative_to(root):raise RuntimeError('Target parent escapes recovery root: '+str(target))
    if target.is_symlink():raise RuntimeError('Refusing to replace a symlink target: '+str(target))
    return target


def offline_target(path):
    target=Path(path).resolve()
    if not target.is_dir() or not target.is_mount():raise RuntimeError('Mount the replacement root filesystem first; a normal folder is not an offline target.')
    if target==Path('/') or target.stat().st_dev==Path('/').stat().st_dev:
        raise RuntimeError('Refusing to overwrite the running root filesystem. Boot recovery media and mount the replacement disk separately.')
    if os.statvfs(target).f_flag & getattr(os,'ST_RDONLY',1):raise RuntimeError('Replacement target is read-only')
    return target


def run(args, env=None, timeout=None):
    result=subprocess.run(args,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=timeout)
    if result.returncode:raise RuntimeError(Path(args[0]).name+': '+result.stderr[-1800:])
    return result.stdout


def repository(disk, ident):
    disk=Path(disk).resolve()
    for path in [disk/'backup-store/clients'/ident/'repo',disk/'clients'/ident/'repo',
                 disk/'.homelab-backup/repos'/ident,disk/'repos'/ident]:
        if (path/'config').is_file():return path
    raise RuntimeError('No initialized repository found for '+ident+' on '+str(disk))


def unused_container(cid, config_root='/etc/pve'):
    root=Path(config_root)
    if (root/'lxc'/(str(cid)+'.conf')).exists() or (root/'qemu-server'/(str(cid)+'.conf')).exists():
        raise RuntimeError('VM ID '+str(cid)+' already exists. Nothing was overwritten. Choose an unused ID or retire the old replacement manually.')


def record_path(root, device, filename):
    paths=['/var/lib/homelab-backup/recovery/'+device+'/'+filename,
           '/Library/Application Support/Homelab Backup/recovery/'+device+'/'+filename,
           '/System/Volumes/Data/Library/Application Support/Homelab Backup/recovery/'+device+'/'+filename]
    for path in paths:
        candidate=safe_child(root,path)
        if candidate.exists():return candidate
    return None


def apply_exports(tree, target):
    """Install consistent DB exports as data; do not execute snapshot-provided code."""
    results=[]
    for device in ORDER:
        manifest=record_path(tree,device,'exports.json')
        if not manifest:continue
        for entry in json.loads(manifest.read_text()):
            source=entry['source'];saved=safe_child(tree,entry['backup'])
            if not saved.is_file():raise RuntimeError('Recovery export missing: '+str(saved))
            if entry.get('type')=='git' or saved.suffix=='.bundle':
                destination=safe_child(target,source)
                if destination.exists() and any(destination.iterdir()):
                    raise RuntimeError('Git destination is not empty: '+str(destination)+'. Preserve/reconcile it manually, then continue.')
                destination.parent.mkdir(parents=True,exist_ok=True)
                run(['git','clone','--bare',str(saved),str(destination)])
                metadata=entry.get('metadata')
                if metadata:
                    metadir=safe_child(tree,metadata)
                    for name in ['config','HEAD','description']:
                        if (metadir/name).is_file():shutil.copy2(metadir/name,destination/name)
                    if (metadir/'hooks').is_dir():shutil.copytree(metadir/'hooks',destination/'hooks',dirs_exist_ok=True)
                if os.geteuid()==0:
                    for p in [destination,*destination.rglob('*')]:
                        if not p.is_symlink():os.chown(p,entry.get('uid',0),entry.get('gid',0))
                results.append(source);continue
            if not saved.name.endswith(('.sqlite3','.db')):continue
            destination=safe_child(target,source)
            destination.parent.mkdir(parents=True,exist_ok=True)
            # The export inherits the source owner recorded at backup time.
            shutil.copy2(saved,destination)
            destination.chmod(entry.get('mode',0o600))
            if os.geteuid()==0:os.chown(destination,entry.get('uid',saved.stat().st_uid),entry.get('gid',saved.stat().st_gid))
            for suffix in ['-wal','-shm']:
                side=destination.with_name(destination.name+suffix)
                if side.exists():
                    if side.is_symlink():raise RuntimeError('Unsafe database sidecar')
                    side.unlink()
            results.append(source)
    return results


class Recovery:
    def __init__(self, kit, disk, work, restic='restic', ask=input):
        self.kit=json.loads(Path(kit).read_text());self.disk=Path(disk).resolve();self.work=Path(work).resolve()
        if self.work==self.disk or self.work.is_relative_to(self.disk):
            raise RuntimeError('Use a recovery workspace outside the backup disk; backups must remain unchanged.')
        self.work.mkdir(mode=0o700,parents=True,exist_ok=True);self.work.chmod(0o700)
        self.restic=restic;self.ask=ask;self.journal=self.work/'recovery-journal.json'
        self.history=json.loads(self.journal.read_text()) if self.journal.exists() else {'version':1,'devices':{}}

    def save(self, ident, **values):
        self.history['devices'].setdefault(ident,{}).update(values,time=time.time())
        tmp=self.journal.with_suffix('.next');tmp.write_text(json.dumps(self.history,indent=2));tmp.chmod(0o600);tmp.replace(self.journal)

    def secret(self, ident):
        if ident not in self.kit['repositories']:raise RuntimeError('Device missing from recovery kit')
        env=dict(os.environ,RESTIC_PASSWORD=self.kit['repositories'][ident]['password'],
                 RESTIC_CACHE_DIR=str(self.work/'cache'))
        return repository(self.disk,ident),env

    def rest(self, ident, *args):
        repo,env=self.secret(ident)
        if args and args[0]=='restore':
            result=subprocess.run([self.restic,'-r',str(repo),*args],env=env)
            if result.returncode:raise RuntimeError('Restic restore failed; inspect the partially restored target before retrying')
            return ''
        return run([self.restic,'-r',str(repo),*args],env)

    def published(self, ident):
        repo = repository(self.disk, ident)
        # External repositories end in repos/<device>, primary in clients/<device>/repo.
        if repo.parent.name == 'repos':
            store = repo.parent.parent
            if (store / 'copy-in-progress.json').exists():
                raise RuntimeError('External copy may be incomplete. Use a verified disk.')
            manifest = store / 'latest-generation.json'
            if not manifest.is_file():
                raise RuntimeError('Missing external generation manifest')
            sources = json.loads(manifest.read_text())['sources']
            entries = [item['snapshot'] for item in sources if item['id'] == ident]
            if len(entries) != 1:
                raise RuntimeError('Expected one published external snapshot for '+ident)
            return [('latest', entries[0])]
        manifest = repo.parents[2] / 'generations.json'
        if not manifest.is_file():
            raise RuntimeError('Missing primary generation manifest')
        state = json.loads(manifest.read_text())
        return [(label, ((state.get(label) or {}).get('sources', {}).get(ident) or {}).get('snapshot'))
                for label in ('latest', 'previous')]

    def choose_snapshot(self, ident, requested=None, salvage=False):
        published = [] if salvage else self.published(ident)
        snapshots = json.loads(self.rest(ident, 'snapshots', '--json'))
        by_id = {s['id']: s for s in snapshots if s.get('hostname') == ident}
        if requested is not None:
            matches = [key for key in by_id if requested and key.startswith(requested)]
            if len(matches) != 1:
                raise RuntimeError('Snapshot ID missing, ambiguous or for another device')
            if not salvage and matches[0] not in dict(published).values():
                raise RuntimeError('Snapshot is outside the published generations')
            return by_id[matches[0]]
        if salvage or not published or published[0][1] not in by_id:
            raise RuntimeError('Latest published snapshot unavailable. Check disk and manifest.')
        options = [(label, by_id[key]) for label, key in published if key in by_id]
        for n, (label, snapshot) in enumerate(options, 1):
            print(n, label, snapshot['time'], snapshot['id'][:12])
        choice = self.ask('Choose recovery point [1]: ').strip() or '1'
        if not choice.isdigit() or not 1 <= int(choice) <= len(options):
            raise RuntimeError('Invalid recovery point')
        return options[int(choice)-1][1]

    def fetch_inventory(self, ident, snapshot):
        for original in ['/var/lib/homelab-backup/recovery/'+ident+'/inventory.json',
                         '/Library/Application Support/Homelab Backup/recovery/'+ident+'/inventory.json']:
            try:return json.loads(self.rest(ident,'dump',snapshot,original))
            except RuntimeError:pass
        confirm('This snapshot has no readable recovery inventory. Review its paths and original device setup manually. Package, volume and container automation will be limited.',ask=self.ask)
        return {}

    def verify_manual(self, ident, inventory):
        spec=self.kit['repositories'][ident]
        print('\nRESTORING '+spec['name']+' ('+ident+')')
        confirm('Disconnect/power off the old instance or isolate this replacement. Keep the original backup disk intact. Establish temporary LAN/DNS independently of this lab.',ask=self.ask)
        if ident=='mac':
            if sys.platform!='darwin':raise RuntimeError('Run restore-mac.sh on the reinstalled Mac. A Linux master can guide this handoff, but cannot apply macOS data remotely.')
            confirm('Reinstall compatible macOS, create the original account with matching UID, and log in using a DIFFERENT temporary administrator account. Grant Full Disk Access to the terminal/Python/Restic used here. Quit apps and keep the restored account logged out.',ask=self.ask)
        elif ident in CONTAINERS:
            if not shutil.which('pct'):raise RuntimeError('Run this container script on the replacement Proxmox host after restoring its storage. Install Restic there and attach the backup disk.')
            confirm('Prepare the replacement Proxmox host. Attach the media/backup disks without formatting them, restore the mount hooks, and verify original bind paths/UUIDs and hardware device paths. The script will create a NEW stopped container; it never replaces an existing VM ID.',ask=self.ask)
        elif ident=='network':
            print('Network appliances require native UI/manual imports; no firmware or appliance settings will be changed automatically.')
        else:
            name='Proxmox' if ident=='proxmox' else 'the matching Linux distribution / Raspberry Pi image'
            confirm('Reimage the replacement with '+name+'. Boot Linux recovery media instead of that installation, mount its root filesystem at a separate directory, and mount its boot/EFI partition(s) underneath that root. Use original hostname/architecture. Never select the running root disk.',ask=self.ask)
            for volume in inventory.get('source_volumes',[]):
                if volume.get('separate_data'):
                    confirm('Mount writable replacement data storage under the replacement root at '+volume['mountpoint']+'. Original source '+volume.get('uuid','unknown UUID')+'. This backup includes '+volume['path']+'. Ensure sufficient space; no formatting will be performed by this script.',ask=self.ask)

    def check_volume_capacity(self, ident, snapshot, destination, volumes):
        """Budget files per destination filesystem, so i3 data is not charged to root."""
        destinations={'/':destination}
        for volume in volumes:
            if volume.get('separate_data') or volume.get('separate_boot'):
                destinations[volume['mountpoint']]=safe_child(destination,volume['mountpoint'])
        totals={};paths={}
        for source,target in destinations.items():
            device=target.stat().st_dev;totals.setdefault(device,0);paths[device]=target
        prefixes=sorted(destinations,key=len,reverse=True)
        repo,env=self.secret(ident)
        with tempfile.TemporaryFile(mode='w+t') as errors:
            process=subprocess.Popen([self.restic,'-r',str(repo),'ls','--json',snapshot],env=env,
                stdout=subprocess.PIPE,stderr=errors,text=True)
            try:
                for line in process.stdout:
                    entry=json.loads(line)
                    if entry.get('type')!='file':continue
                    path=entry.get('path','')
                    prefix=next((p for p in prefixes if p=='/' or path==p or path.startswith(p+'/')),'/')
                    totals[destinations[prefix].stat().st_dev]+=entry.get('size',0)
                if process.wait():
                    errors.seek(0);raise RuntimeError('Capacity scan failed: '+errors.read()[-1000:])
            except Exception:
                process.terminate();process.wait();raise
            finally:process.stdout.close()
        for device,size in totals.items():
            if size>shutil.disk_usage(paths[device]).free*.9:
                raise RuntimeError('Insufficient space on '+str(paths[device])+': needs at least '+str(size)+' bytes plus margin. No restore started.')

    def restore_tree(self, ident, snapshot, destination, volumes=None):
        destination=Path(destination).resolve();repo,_=self.secret(ident)
        if destination==self.disk or destination.is_relative_to(self.disk) or repo.is_relative_to(destination):raise RuntimeError('Restore target overlaps the backup disk/repository')
        destination.mkdir(parents=True,exist_ok=True)
        if volumes is not None:self.check_volume_capacity(ident,snapshot,destination,volumes)
        else:
            size=json.loads(self.rest(ident,'stats','--json','--mode','restore-size',snapshot)).get('total_size',0)
            if size>shutil.disk_usage(destination).free*.9:raise RuntimeError('Insufficient recovery space. Prepare a larger target; no restore was started.')
        self.save(ident,status='restoring',snapshot=snapshot,target=str(destination))
        self.rest(ident,'restore',snapshot,'--target',str(destination),'--verify')
        self.save(ident,status='files_verified')
        return destination

    def mac_apply(self, stage, inventory):
        # macOS sealed system/security/account databases are handled by its installer.
        if inventory.get('architecture') and inventory['architecture']!=platform.machine():
            raise RuntimeError('Mac architecture differs from the backup. Use --stage-only and migrate user data/reinstall compatible apps manually.')
        for account in inventory.get('accounts',[]):
            if account['uid']<500 or account['uid']>=65534:continue
            import pwd
            try:actual=pwd.getpwnam(account['name'])
            except KeyError:raise RuntimeError('Create Mac account '+account['name']+' with UID '+str(account['uid'])+' first, then rerun.')
            if actual.pw_uid!=account['uid']:raise RuntimeError('Mac UID differs for '+account['name']+'; reconcile account ownership manually before applying data.')
        confirm('Confirm you are on the replacement Mac, the original account is logged out, and its matching account IDs exist. The next step copies user/application/configuration data into this Mac. The signed OS and live security/account databases are not overwritten.',expected='APPLY MAC',ask=self.ask)
        data=stage/'System/Volumes/Data'
        if not data.exists():raise RuntimeError('Expected Mac Data-volume tree is missing')
        paths=['Users','Applications','Library','usr/local','opt','private/etc']
        for path in paths:
            source=data/path
            if source.exists():run(['/usr/bin/ditto','--rsrc','--extattr','--acl',str(source),'/'+path])
        apply_exports(stage,Path('/'))
        confirm('Review restored Keychain/login credentials using supported macOS tools. Re-enable privacy permissions and inspect network settings. Reconcile Syncthing before starting it; the recovery copy includes configuration/identity, not a safe automatic merge with newer files. Reboot manually when ready.',ask=self.ask)

    def restore_container(self, ident, stage, snapshot):
        original=CONTAINERS[ident]
        config=stage/'var/lib/homelab-backup/recovery'/ident/'container-config.txt'
        if not config.exists():raise RuntimeError('Container config is missing. Obtain it from the matching Proxmox host inventory, save it as '+str(config)+', then rerun. This cannot be guessed safely.')
        value=self.ask('Unused replacement container ID ['+str(original)+']: ').strip() or str(original)
        if not value.isdigit() or not 100<=int(value)<=999999999:raise RuntimeError('Invalid container ID')
        cid=int(value)
        unused_container(cid)
        storage=self.ask('Target Proxmox storage [local-lvm]: ').strip() or 'local-lvm'
        if not re.fullmatch('[a-zA-Z][a-zA-Z0-9_-]*',storage):raise RuntimeError('Invalid storage name')
        apply_exports(stage,stage)
        vzdump=stage/'etc/vzdump';vzdump.mkdir(parents=True,exist_ok=True)
        config_text=config.read_text()
        # Keep restored guests stopped/off until final hardware/identity checks.
        config_text=re.sub(r'^onboot:.*$', 'onboot: 0',config_text,flags=re.M)
        (vzdump/'pct.conf').write_text(config_text)
        archive=self.work/('vzdump-lxc-'+str(cid)+'-'+time.strftime('%Y_%m_%d-%H_%M_%S')+'.tar')
        confirm('Verify all bind mounts/hooks referenced in the saved CT configuration. ID '+str(cid)+' must be unused. The next step creates that stopped container on '+storage+' and restores its filesystem using Proxmox native UID mapping.',expected='RESTORE CT '+str(cid),ask=self.ask)
        required_size=sum(p.stat().st_size for p in stage.rglob('*') if p.is_file() and not p.is_symlink())
        if required_size>shutil.disk_usage(self.work).free*.9:raise RuntimeError('Insufficient workspace for the native container archive')
        try:
            run(['tar','--numeric-owner','--xattrs','--acls','-C',str(stage),'-cpf',str(archive),'./'])
            run(['pct','restore',str(cid),str(archive),'--storage',storage,'--onboot','0'],timeout=7200)
        finally:archive.unlink(missing_ok=True)
        actual=run(['pct','config',str(cid)])
        (self.work/('restored-ct-'+str(cid)+'.conf')).write_text(actual)
        required={line.split(':',1)[0]:line.split(':',1)[1].strip() for line in config_text.splitlines()
                  if re.match(r'^(mp\d+|dev\d+|hookscript|nameserver|net\d+):',line)}
        observed={line.split(':',1)[0]:line.split(':',1)[1].strip() for line in actual.splitlines() if ':' in line}
        missing=[key for key,value in required.items() if observed.get(key)!=value]
        if missing:
            confirm('Native restore changed/omitted: '+', '.join(missing)+'. Inspect the saved and restored CT configs in the workspace, restore the required bind/device/network settings with pct set, and verify their host paths. The container is still stopped.',ask=self.ask)
            observed={line.split(':',1)[0]:line.split(':',1)[1].strip() for line in run(['pct','config',str(cid)]).splitlines() if ':' in line}
            if any(observed.get(key)!=value for key,value in required.items()):raise RuntimeError('Required CT mappings still differ; container left stopped')
        self.save(ident,status='container_restored_stopped',container_id=cid,snapshot=snapshot)
        confirm('Container '+str(cid)+' is restored and STOPPED. Verify its address is unused, data mounts/device passthrough are correct, and the old Tailscale/Syncthing identities are offline. Starting it will run its restored services.',expected='START CT '+str(cid),ask=self.ask)
        run(['pct','start',str(cid)])
        self.save(ident,status='started_requires_validation')
        confirm('Check the restored applications, DNS and remote access. Only after they work, enable container boot with: pct set '+str(cid)+' --onboot 1. Resolve missing hardware/drive UUIDs before declaring recovery complete.',ask=self.ask)

    def device(self, ident, requested=None, target=None, stage_only=False, salvage=False):
        if ident not in self.kit['repositories']:raise RuntimeError('Unknown device')
        if salvage:
            if not stage_only or not requested:
                raise RuntimeError('Salvage requires stage-only and a snapshot ID')
            confirm('Bypass publication and copy checks for extraction only. Use an idle disk.', 'SALVAGE', self.ask)
        snapshot=self.choose_snapshot(ident,requested,salvage);inventory=self.fetch_inventory(ident,snapshot['id'])
        if stage_only:
            print('Staging files only; no reimage or live-system application will occur.')
        else:self.verify_manual(ident,inventory)
        if os.geteuid()!=0:raise RuntimeError('Run the device recovery script with sudo/root to preserve file ownership and metadata.')
        if stage_only or ident in CONTAINERS or ident in ('mac','network'):
            stage=self.work/(ident+'-'+snapshot['id'][:12]);self.restore_tree(ident,snapshot['id'],stage)
            if stage_only:
                self.save(ident,status='staged_verified');print('Verified recovery tree: '+str(stage));return
            if ident=='network':
                print('Recovery records: '+str(stage))
                confirm('Use these saved records/native exports to configure the router, switch and JetKVM manually. Verify reservations, DNS, authentication and remote access. Missing native exports remain a recovery gap; stop rather than claim success if required settings are unavailable.',ask=self.ask)
            elif ident=='mac':self.mac_apply(stage,inventory)
            else:self.restore_container(ident,stage,snapshot['id'])
        else:
            target=offline_target(target or self.ask('Mounted replacement ROOT directory: ').strip())
            for volume in inventory.get('source_volumes',[]):
                if volume.get('separate_data') or volume.get('separate_boot'):
                    mount=safe_child(target,volume['mountpoint'])
                    if not mount.is_mount() or mount.stat().st_dev==target.stat().st_dev:
                        raise RuntimeError('Required replacement data mount is missing: '+str(mount)+'. Refusing to spill data onto the root disk.')
                    if os.statvfs(mount).f_flag & getattr(os,'ST_RDONLY',1):raise RuntimeError('Replacement data/boot mount is read-only: '+str(mount))
            confirm('Target '+str(target)+' will receive '+self.kit['repositories'][ident]['name']+' from '+snapshot['time']+'. Existing target files can be replaced. Source backup and running OS are preserved.',expected='RESTORE '+ident,ask=self.ask)
            preserved={}
            for name in ['/etc/fstab','/etc/crypttab','/boot/firmware/cmdline.txt']:
                p=safe_child(target,name)
                if p.is_file():preserved[name]=(p.read_bytes(),p.stat().st_mode & 0o7777)
            # Full offline filesystem recovery preserves saved numeric IDs/packages.
            self.restore_tree(ident,snapshot['id'],target,inventory.get('source_volumes',[]))
            apply_exports(target,target)
            for name,(data,mode) in preserved.items():
                p=safe_child(target,name);original=self.work/(ident+'-saved-'+Path(name).name)
                if p.exists():shutil.copy2(p,original)
                p.write_bytes(data);p.chmod(mode)
            self.save(ident,status='files_applied_boot_steps_pending')
            confirm('The offline filesystem and consistent exports are restored. Fresh-install fstab/crypttab/Pi cmdline were preserved for the replacement disk; original versions are in the workspace for comparison. Verify root/boot UUIDs, hostname and network identity. On Ubuntu/Proxmox, chroot from recovery media and regenerate initramfs/bootloader for this disk (update-initramfs/update-grub or the installed Proxmox boot-tool). On Pi verify cmdline root PARTUUID. For replacement data/backup drives whose UUID changed, update fstab, /var/lib/vz/snippets/media-mount-guard.sh and backup-mount-guard.sh, i3 volume marker/config, and backup common.py/server.json volume identities before starting the containers. The kit records the old backup UUID; use blkid/findmnt to record the new one. Restore/copy repository data onto the replacement backup disk separately; it is intentionally not nested in the app backup. Do not overwrite a running Proxmox cluster database. Complete these boot and storage checks before proceeding.',ask=self.ask)
        self.save(ident,status='restored_manual_validation_confirmed',snapshot=snapshot['id'])
        print('Recovery completed with your manual checks confirmed. Reboot/enable remaining services deliberately; this script does not reboot machines.')

    def master(self, selected):
        print('Master recovery coordinates offline disk restores and local Proxmox container restores. Run each wrapper on its appropriate replacement/recovery computer. No SSH shell access is assumed.')
        for ident in ORDER:
            if ident not in selected or ident not in self.kit['repositories']:continue
            previous=self.history['devices'].get(ident,{})
            print('\nNEXT: '+self.kit['repositories'][ident]['name']+'; previous status '+previous.get('status','not started'))
            choice=self.ask('Restore here, show handoff instructions, or skip? [restore/handoff/skip]: ').strip()
            if choice=='skip':self.save(ident,status='skipped');continue
            if choice=='handoff':
                print('Reimage the replacement as required. Copy this PRIVATE recovery kit to it and attach the backup drive (or a verified independent copy). Install Python3/Restic. Run:\n  sudo sh recovery/restore-'+ident+'.sh --disk /path/to/backup-drive --workdir /path/to/separate-recovery-workspace\nThe wrapper selects a real snapshot and prompts before writes. For containers, run it on Proxmox. Keep unlock keys private.')
                confirm('Run that device script, verify its application and service results, then return here. If it did not succeed, stop instead of confirming.',ask=self.ask)
                self.save(ident,status='manual_handoff_confirmed');continue
            if choice!='restore':raise RuntimeError('Stopped; choose restore, handoff or skip on rerun')
            self.device(ident)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=['master','device','list']);parser.add_argument('--kit',default=str(Path(__file__).resolve().parents[1]/'recovery-private.json'))
    parser.add_argument('--disk',required=True,help='Mounted backup drive; never formatted')
    parser.add_argument('--workdir',required=True,help='Private recovery workspace outside the backup disk')
    parser.add_argument('--device');parser.add_argument('--snapshot');parser.add_argument('--target-root')
    parser.add_argument('--stage-only',action='store_true');parser.add_argument('--devices',help='Comma-separated master selection')
    parser.add_argument('--restic',default=shutil.which('restic') or '/Library/Application Support/Homelab Backup/bin/restic')
    parser.add_argument('--salvage', action='store_true')
    args=parser.parse_args()
    if args.mode != 'device' and (args.stage_only or args.salvage or any(
            value is not None for value in (args.device, args.snapshot, args.target_root))):
        parser.error('Device options require a per-device wrapper')
    if args.mode != 'master' and args.devices is not None:
        parser.error('--devices requires master mode')
    if args.stage_only and args.target_root is not None:
        parser.error('Staging cannot take --target-root')
    if args.salvage and not (args.stage_only and args.snapshot):
        parser.error('--salvage requires --stage-only and --snapshot')
    recovery=Recovery(args.kit,args.disk,args.workdir,args.restic)
    if args.mode=='list':
        for ident in recovery.kit['repositories']:
            try:
                snapshots=json.loads(recovery.rest(ident,'snapshots','--json'))
                print(ident+': '+str(len(snapshots))+' real recovery points')
            except RuntimeError as e:print(ident+': '+str(e))
    elif args.mode=='master':
        selected=args.devices.split(',') if args.devices else ORDER
        if any(ident not in ORDER for ident in selected):parser.error('Unknown device in --devices')
        recovery.master(selected)
    else:
        if not args.device:parser.error('--device is required for device mode')
        recovery.device(args.device,args.snapshot,args.target_root,args.stage_only,args.salvage)


if __name__=='__main__':
    try:main()
    except (RuntimeError,KeyboardInterrupt,EOFError,OSError,ValueError,KeyError) as error:
        print('\nRECOVERY STOPPED: '+str(error),file=sys.stderr);raise SystemExit(1)
