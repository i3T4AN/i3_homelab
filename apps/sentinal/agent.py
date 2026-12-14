"""Read local security signals. No incoming listener or remote commands."""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import ssl
import subprocess
import sys
import time
import urllib.request

MAC = sys.platform == 'darwin'
ROOT = Path(__file__).resolve().parent
BLOCKED = '(1,4,5,6,7,8,9,10,11,15,16,18)'
SERVICES = {
    'linux': ['ssh', 'ufw'], 'workstation': ['ssh', 'ufw', 'homelab-sync', 'homelab-protected-folder'],
    'pi': ['pihole-FTL', 'tailscaled'], 'media': [
        'nginx', 'warp-svc', 'qbit-warp-network', 'qbit-warp-firewall', 'qbittorrent', 'qbit-web.socket',
        'plexmediaserver', 'command-center', 'magnet-drop', 'homelab-tv', 'i3mation',
        'i3nternet', 'i3nternet-library', 'i3nternet-download'],
    'gateway': ['tailscaled', 'nftables'], 'proxmox': ['pveproxy', 'pvedaemon', 'pve-cluster', 'pvestatd', 'homelab-usb-recover.timer'],
    'backup': ['homelab-backup'], 'sentinal': ['sentinal'], 'lapi': ['lapi'],
}


def command(*args):
    return subprocess.check_output(args, timeout=12, text=True, errors='replace', stderr=subprocess.DEVNULL)


def classify(message, monitor_key=None):
    # Never transmit full log messages, keys, command lines or passwords.
    match = re.search(r'(Accepted|Failed) (?:publickey|password|keyboard-interactive\S*) for (?:invalid user )?(\S+) from ([\da-fA-F:.]+)', message)
    if match:
        action, user, addr = match.groups()
        if (action == 'Accepted' and addr == '@@address.media@@' and monitor_key
                and message.rstrip().endswith(' '+monitor_key)):
            return 'monitor', 'Command Center'
        return ('login' if action == 'Accepted' else 'failure', f'{user[:48]} from {addr[:48]}')
    if re.search('authentication failure|incorrect password|not in sudoers|failed password|authentication failed', message, re.I):
        return 'failure', 'Authentication rejected'
    return None


def auth(since, end, monitor_key):
    if MAC:
        raw = command('/usr/bin/log', 'show', '--style', 'ndjson', '--start', '@'+str(since),
                      '--end', '@'+str(end), '--predicate', 'process IN {"sshd","sshd-session","sudo","screensharingd"}')
    else:
        raw = command('journalctl', '-q', '--no-pager', '-o', 'json', '--since', '@'+str(since),
                      '--until', '@'+str(end), '-n', '2000', '-t', 'sshd', '-t', 'sshd-session', '-t', 'sudo')
    events = []
    for line in raw.splitlines():
        row = json.loads(line)
        event = classify(str(row.get('eventMessage') if MAC else row.get('MESSAGE')), monitor_key)
        if event:
            ts = int(row.get('__REALTIME_TIMESTAMP', end*1000000))//1000000
            if MAC and row.get('timestamp'):
                from datetime import datetime
                ts = int(datetime.strptime(row['timestamp'], '%Y-%m-%d %H:%M:%S.%f%z').timestamp())
            events.append([ts, *event])
    return events


# Watch deployed access controls and application code, excluding mutable databases.
APP_DIRS = {'media': ('command-center','magnet-drop','homelab-tv','i3nternet','i3mation'),
            'backup': ('homelab-backup',), 'sentinal': ('sentinal',), 'lapi': ('lapi',)}
WATCH = {
    'media': ('/etc/nginx/sites-available/homelab-web','/etc/command-center.json',
              '/etc/command-center-lapi.sha256','/etc/magnet-drop.json','/etc/homelab-tv.json',
              '/etc/i3mation/config.json','/etc/i3mation/token','/etc/i3mation/server.crt',
              '/etc/i3mation/backup.key','/etc/i3mation/backup.crt',
              '/etc/systemd/system/i3mation.service','/etc/command-launch-i3mation.key',
              '/etc/i3nternet.json','/etc/command-launch-magnet.key','/etc/command-launch-tv.key',
              '/var/lib/command-center/terminal_ed25519','/etc/nginx/lapi/server.crt',
              '/etc/nginx/lapi/backend.crt','/etc/nginx/lapi/server.key'),
    'backup': ('/etc/command-launch-backup.key','/etc/homelab-backup/server.json'),
    'sentinal': ('/etc/command-launch-sentinal.key','/opt/sentinal/server.json',
                 '/opt/sentinal/server.crt','/opt/sentinal/server.key'),
    'lapi': ('/etc/lapi/relay','/etc/lapi/i3mation','/etc/lapi/identity','/etc/lapi/login.json','/etc/lapi/known_hosts',
             '/etc/lapi/server.crt','/etc/lapi/server.key','/opt/lapi/server.crt'),
    'proxmox': ('/opt/lapi-bridge/bridge.py','/opt/lapi-bridge/registry.py'),
    'mac': ('/Users/@@user.mac@@/.config/lapi/mac-automation','/Users/@@user.mac@@/.config/lapi/mac-shell','/Users/@@user.mac@@/.config/lapi/token',
            '/Users/@@user.mac@@/.config/lapi/server.crt','/Users/@@user.mac@@/Library/Python/3.9/bin/lapi'),
}


def required_paths(ident):
    required = [Path(name) for name in WATCH.get(ident, ())]
    for folder in APP_DIRS.get(ident, ()):
        root = Path('/opt')/folder
        required.append(root/'server.py')
        if folder!='lapi' and folder!='i3nternet':
            required.append(root/'launcher_auth.py')
    return required


def fingerprints(ident):
    required = required_paths(ident)
    for folder in APP_DIRS.get(ident, ()):
        root = Path('/opt')/folder
        required.extend(root.glob('*.py'))
        if folder == 'i3mation':
            required.extend(p for p in Path('/etc/i3mation/commands.d').glob('*')
                            if p.is_file() and not p.is_symlink())
        for pattern in ('*.js','*.html','*.css'):
            required.extend((root/'static').glob(pattern))

    files = [Path('/etc/passwd'), Path('/etc/group'), Path('/etc/sudoers'), Path('/etc/ssh/sshd_config')]
    for pattern in ('/etc/ssh/sshd_config.d/*.conf', '/etc/sudoers.d/*', '/root/.ssh/authorized_keys',
                    '/var/root/.ssh/authorized_keys', '/home/*/.ssh/authorized_keys', '/Users/*/.ssh/authorized_keys'):
        files.extend(Path('/').glob(pattern[1:]))
    result = {}
    for p in set(files+required):
        if p.is_symlink() or not p.is_file():
            continue
        stat = p.stat()
        if stat.st_size < 1048576:
            result[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
    return result


def blocked_hours(db, end):
    # Rolling hour buckets keep the graph aligned with the 24-hour total.
    start = end - 86400
    bins = [0] * 24
    sql = ('SELECT CAST((timestamp-?)/3600 AS INTEGER),count(*) FROM queries '
           'WHERE timestamp>=? AND timestamp<? AND status IN '+BLOCKED+' GROUP BY 1')
    for index, count in db.execute(sql, (start, start, end)):
        bins[index] = count
    return [[start + hour*3600, n] for hour, n in enumerate(bins)]


def dns():
    db = sqlite3.connect('file:/etc/pihole/pihole-FTL.db?mode=ro', uri=True, timeout=2)
    try:
        end = int(time.time())
        cutoff = end - 86400
        db.execute("BEGIN")
        where = ' FROM queries WHERE timestamp>=? AND timestamp<? AND status IN '+BLOCKED
        total = db.execute('SELECT count(*) FROM queries WHERE timestamp>=? AND timestamp<?', (cutoff,end)).fetchone()[0]
        hourly = blocked_hours(db, end)
        blocked = sum(n for _, n in hourly)
        top = db.execute('SELECT domain,count(*) AS n'+where+' GROUP BY domain ORDER BY n DESC LIMIT 10', (cutoff,end))
        recent = db.execute('SELECT timestamp,domain,client'+where+' ORDER BY timestamp DESC LIMIT 12', (cutoff,end))
        return dict(total=total, blocked=blocked, hourly=hourly, top=top.fetchall(), recent=recent.fetchall())
    finally:
        db.close()


def tailscale():
    data = json.loads(command('tailscale', 'status', '--json'))
    peers = sorted([[x.get('HostName','')[:90], (x.get('TailscaleIPs') or [''])[0], bool(x.get('Online'))]
                    for x in data.get('Peer', {}).values()])
    return dict(state=data['BackendState'], peers=peers, ip=(data.get('TailscaleIPs') or [''])[0])


def collect(ident, since, end, monitor_key=None):
    report = {'checks': {}, 'events': [], 'issues': []}
    def read(key, fn):
        try:
            report[key] = fn()
        except Exception as exc:
            report['issues'].append(key+' unavailable')
            print(key, type(exc).__name__, flush=True)
    read('files', lambda: fingerprints(ident))
    if ident in WATCH and 'files' in report:
        report['checks']['Access files present'] = all(str(p) in report['files'] for p in required_paths(ident))
    read('events', lambda: auth(since, end, monitor_key))
    if MAC:
        for label in ('com.homelab.backup-agent','com.homelab.sentinal'):
            try:
                report['checks'][label] = 'state = running' in command('/bin/launchctl','print','system/'+label)
            except subprocess.SubprocessError:
                report['checks'][label] = False
        read('boot', lambda: command('/usr/sbin/sysctl', '-n', 'kern.boottime').split(',')[0])
        try:
            state = command('/usr/libexec/ApplicationFirewall/socketfilterfw', '--getglobalstate')
            report['checks']['Application firewall'] = bool(re.search(r'State\s*=\s*[12]', state))
        except Exception:
            report['issues'].append('Firewall unavailable')
    else:
        read('boot', lambda: Path('/proc/sys/kernel/random/boot_id').read_text().strip())
        units = SERVICES[ident] + ['homelab-backup-agent','sentinal-agent']
        for unit in units:
            try:
                report['checks'][unit] = command('systemctl','is-active',unit).strip() == 'active'
            except subprocess.SubprocessError:
                report['checks'][unit] = False
        if ident in ('pi','gateway'):
            read('tail', tailscale)
        if ident == 'pi':
            read('dns', dns)
    return report


def main():
    cfg = json.loads((ROOT/'agent.json').read_text())
    ctx = ssl.create_default_context(cafile=str(ROOT/'server.crt'))
    cursor = Path(cfg['cursor'])
    while True:
        try:
            end = int(time.time())-2
            since = max(int(cursor.read_text()) if cursor.exists() else end-300, end-3600)
            data = collect(cfg['id'], since, end, cfg.get('monitor_key'))
            if len(data['events']) > 300:
                data['issues'].append('Event limit reached')
                data['events'] = data['events'][-300:]
            req = urllib.request.Request('https://@@address.sentinal@@:@@port.sentinal@@/ingest/'+cfg['id'], json.dumps(data).encode(),
                                         {'Authorization':'Bearer '+cfg['token']})
            with urllib.request.urlopen(req, context=ctx, timeout=12) as resp:
                if resp.status == 204 and 'events unavailable' not in data['issues']:
                    cursor.with_suffix('.tmp').write_text(str(end))
                    cursor.with_suffix('.tmp').replace(cursor)
        except Exception as exc:
            print('Collection retry',type(exc).__name__,flush=True)
        time.sleep(60)


if __name__ == '__main__':
    main()
