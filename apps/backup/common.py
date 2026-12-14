"""Shared backup policy, subprocess handling and recovery instructions."""
import json
import os
from pathlib import Path
import re
import subprocess
import time

VOLUME_UUID = '@@volume.backup@@'
EXCLUDES = ['/srv/i3nternet', '/srv/i3nternet/**', '/srv/i3nternet-remount', '/srv/i3nternet-remount/**', '@@path.index@@', '@@path.index@@/**', '/srv/.homelab-usb-*', '/lost+found', '**/lost+found', '/dev/**', '/proc/**', '/sys/**', '/run/**', '/tmp/**', '/var/tmp/**',
            '/swapfile', '/swap.img', '/var/cache/**', '/var/lib/homelab-backup/restores/**',
            '/var/lib/homelab-backup/server.sqlite*', '@@path.library@@/**', '@@path.store@@/**', '/mnt/i3nternet/**',
            '@@path.external@@/**', '@@path.backup@@/**',
            '/home/@@user.workstation@@/Documents/homelab/**']


def atomic_json(path, value):
    path = Path(path);path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.next')
    with tmp.open('w') as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(value, stream, indent=2);stream.flush();os.fsync(stream.fileno())
    tmp.replace(path)


def atomic_bytes(path, data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(path.name+'.next')
    with tmp.open('wb') as f:
        os.fchmod(f.fileno(),0o600);f.write(data);f.flush();os.fsync(f.fileno())
    tmp.replace(path)


def volume_ready(root):
    p = Path(root)
    try:
        return (p.stat().st_dev != Path('/').stat().st_dev and
                (p / '.backup-volume').read_text().strip() == VOLUME_UUID)
    except OSError:return False


def restic_args(args, env):
    if env and env.get('HOMELAB_BACKUP_SFTP_COMMAND'):
        return [args[0], '-o', 'sftp.command=' + env['HOMELAB_BACKUP_SFTP_COMMAND']] + args[1:]
    return args


def execute(args, env=None, timeout=120, on_line=None):
    args = restic_args(args, env)
    result = subprocess.run(args, env=env, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(('Command failed: ' + Path(args[0]).name + ': ' + result.stderr[-1500:]).strip())
    return result.stdout


def repo_env(password, from_password=None):
    env = dict(os.environ, RESTIC_PASSWORD=password, RESTIC_CACHE_DIR='/var/cache/homelab-backup')
    if from_password is not None:env['RESTIC_FROM_PASSWORD'] = from_password
    return env


def guide(device):
    kind = device.get('kind', 'linux')
    common = [
        'Keep the original disk and backups unchanged until the replacement works. Obtain the offline recovery kit and repository password.',
        'Use a temporary address or isolate the replacement so it cannot conflict with the surviving original. Establish LAN and temporary DNS first.',
    ]
    specific = {
        'mac': ['Reinstall a compatible macOS using Recovery. Recreate the account, install the backup agent/Restic and grant the required Full Disk Access.',
                'Select the Mac snapshot and restore into the recovery folder. User data is stored under System/Volumes/Data when that is the snapshot source.',
                'Copy recovered Users, application data and configuration into the replacement with ownership/xattrs preserved. Reinstall apps and restore Keychain through supported macOS procedures; do not replace the signed OS volume.'],
        'proxmox': ['Install Proxmox on the replacement system disk. Record disk serials and attach existing data drives without formatting them.',
                    'Restore host /etc, private Git, snippets and package/disk inventories into a recovery folder. Recover networking and storage definitions selectively; do not overwrite a running pmxcfs database.',
                    'Recreate CT@@container.media@@/@@container.gateway@@/@@container.backup@@/@@container.sentinal@@/@@container.lapi@@ from their saved resources, UID mappings and bind mounts. Restore i3 and other data onto appropriately sized replacement data storage, then recover container files and applications.'],
        'container': ['Recreate the Debian container with the saved CPU/RAM, address, UID mapping and mount configuration. Install its recorded packages and the backup agent.',
                      'Restore its selected snapshot into the recovery folder. Stop only services being recovered before applying their matching configuration, data and ownership.',
                      'Reconnect external data mounts. Restore Tailscale/Syncthing identities only on the replacement; never run two clones with the same identity.'],
        'network': ['Use the repository device guides and available saved configuration exports to rebuild router reservations, DNS settings, switch and JetKVM configuration.',
                    'This source contains documentation and available exports, not a full live image of the appliances. Obtain missing native exports before treating this coverage as complete.'],
    }.get(kind, ['Reinstall the recorded Linux distribution (the Pi uses its compatible SD-card image). Recreate accounts/UIDs, networking and SSH access.',
                 'Install recorded packages and the backup agent. Select the snapshot and restore into the recovery folder.',
                 'With affected services stopped, copy restored user/service data and configuration to their recorded locations with ownership, ACLs and xattrs preserved. Recreate boot configuration for the new disk.'])
    return common + specific + [
        'For guided rebuilding, download the private recovery kit. Run its recovery/restore-all.sh master or recovery/restore-<device>.sh wrapper with --disk and --workdir. The scripts stop for required manual steps before proceeding; the original dashboard is not needed.',
        'Restore application databases from the consistent recovery exports, not an arbitrary live SQLite/WAL copy. Inspect recovery/inventory.json and recovery/exports.json in the snapshot.',
        'Review and enable recorded services. Verify DNS, networking, remote access, data permissions and application behavior before making the replacement authoritative.',
        'Resume Syncthing only after reconciling restored/shared files. Plex videos are excluded; use the magnet catalog for optional redownloads, subject to missing links and peer availability.',
    ]


def export_sqlite(source, target, timeout=3):
    """Bound online-backup lock waits; capture stable DB/journal bytes if exclusive."""
    import hashlib
    import shutil
    import sqlite3
    import tempfile
    from contextlib import closing
    source=Path(source);target=Path(target)
    def copy_database(src_path,out):
        start=time.monotonic();last_progress=[start,None]
        def progress(status,remaining,total):
            now=time.monotonic()
            if status==sqlite3.SQLITE_OK and (last_progress[1] is None or remaining<last_progress[1]):last_progress[:]=[now,remaining]
            if now-last_progress[0]>timeout or now-start>60:raise TimeoutError('Database backup lock wait exceeded limit')
        with closing(sqlite3.connect(src_path.as_uri()+'?mode=ro',uri=True,timeout=.2)) as src, closing(sqlite3.connect(out)) as dst:
            src.backup(dst,pages=256,progress=progress,sleep=.05)
            if dst.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise RuntimeError('SQLite integrity check failed')
    def fingerprint(paths):
        result={}
        for suffix,p in paths.items():
            try:
                before=p.stat();digest=hashlib.sha256()
                with p.open('rb') as f:
                    for block in iter(lambda:f.read(1024*1024),b''):digest.update(block)
                after=p.stat()
                if (before.st_ino,before.st_size,before.st_mtime_ns)!=(after.st_ino,after.st_size,after.st_mtime_ns):raise RuntimeError('Database changed during capture')
                result[suffix]=(after.st_size,after.st_mtime_ns,digest.hexdigest())
            except FileNotFoundError:result[suffix]=None
        return result
    target.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.sqlite-export-',dir=target.parent) as tmp:
        work=Path(tmp);out=work/'export.sqlite3'
        try:
            copy_database(source,out)
        except TimeoutError:
            for p in work.iterdir():p.unlink()
            paths={suffix:Path(str(source)+suffix) for suffix in ['', '-wal', '-journal']}
            for attempt in range(8):
                try:
                    before=fingerprint(paths);clone=work/'capture.sqlite3'
                    for suffix,p in paths.items():
                        dest=Path(str(clone)+suffix)
                        if before[suffix] is None:dest.unlink(missing_ok=True);continue
                        shutil.copyfile(p,dest)
                        if hashlib.sha256(dest.read_bytes()).hexdigest()!=before[suffix][2]:raise RuntimeError('Database changed during capture')
                    if fingerprint(paths)!=before:raise RuntimeError('Database changed during capture')
                    # Private copies have no browser's exclusive lock. Open writable
                    # once to recover copied WAL/rollback journals, then export.
                    with closing(sqlite3.connect(clone)) as c:c.execute('PRAGMA schema_version').fetchone()
                    copy_database(clone,out)
                    break
                except (RuntimeError,sqlite3.Error,FileNotFoundError):
                    for p in work.iterdir():p.unlink()
                    if attempt==7:raise
                    time.sleep(.1)
        target_tmp=target.with_name(target.name+'.next')
        shutil.copyfile(out,target_tmp);target_tmp.chmod(0o600)
        with target_tmp.open('rb') as f:os.fsync(f.fileno())
        target_tmp.replace(target)
        for suffix in ['-wal','-shm','-journal']:Path(str(target)+suffix).unlink(missing_ok=True)
