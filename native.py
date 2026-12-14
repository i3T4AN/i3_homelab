"""Build private, per-host configuration files for a fresh lab."""
import base64
import hashlib
import hmac
import json
import runpy
import secrets
import shlex
import sys


def generate(cfg, dest):
    address, paths, users = cfg['address'], cfg['path'], cfg['user']
    private = dest/'hosts'
    credentials = cfg['credentials']

    def write(host, name, data):
        target = private/host/name
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, dict):
            data = json.dumps(data, indent=2) + '\n'
        with target.open('xb') as f:
            target.chmod(0o600)
            f.write(data.encode() if isinstance(data,str) else data)

    def auth():
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac('sha256', credentials['pin'].encode(), salt, 210000)
        return dict(pin_salt=base64.b64encode(salt).decode(), pin_hash=digest.hex())

    def key():
        return secrets.token_hex(32)

    devices = []
    for name in ('proxmox','linux','mac','workstation','pi','router','switch','jetkvm'):
        user = 'root' if name == 'proxmox' else users.get(name)
        devices.append(dict(id=name, name=name.title(), ip=address[name], role=name.title(),
                            kind='host' if user else 'network', ssh_user=user))
    center = key()
    hosts = [address['media'],address['media']+':443','localhost','127.0.0.1']
    state = '/var/lib/command-center/'
    write('media','etc/command-center.json',dict(
        **auth(), bind='127.0.0.1', port=cfg['port']['command'], allowed_hosts=hosts, session_secret=center,
        devices=devices, database=state+'state.sqlite3', known_hosts=state+'known_hosts',
        ssh_key=state+'id_ed25519', terminal_key=state+'terminal_ed25519',
        terminal_containers=list(cfg['container'].values())))
    for app in ('backup','sentinal','magnet','tv','i3mation'):
        host = app if app in ('backup','sentinal') else 'media'
        write(host,'etc/command-launch-'+app+'.key',
              hmac.digest(center.encode(), ('launcher-v1/'+app).encode(), 'sha256'))
    write('media','etc/magnet-drop.json',dict(**auth(), session_secret=key(), allowed_hosts=hosts,
          qbit_username=credentials['qbit_user'],qbit_password=credentials['qbit_password']))
    write('media','etc/homelab-tv.json',dict(**auth(), plex_token=credentials['plex_token'],
                                            media_root=paths['library']))
    write('media','etc/i3nternet.json',dict(root=paths['index'],uuid=cfg['volume']['archives']))
    write('lapi','etc/lapi/login.json',auth())
    relay = key()
    write('lapi','etc/lapi/relay',relay)
    write('media','etc/command-center-lapi.sha256',hashlib.sha256(relay.encode()).hexdigest())
    automation = key()
    write('lapi','etc/lapi/i3mation',automation)
    write('media','etc/i3mation/config.json',dict(**auth(),relay=automation))
    if credentials['telegram_token'] != 'disabled':
        write('media','etc/i3mation/telegram.key',credentials['telegram_token'])
        write('media','etc/i3mation/telegram.json',dict(chat_id=int(credentials['telegram_chat'])))

    folder = dest/'apps/backup'
    sys.path.insert(0,str(folder))
    previous = sys.modules.pop('common',None)
    try:
        specs = runpy.run_path(str(folder/'policy.py'))['DEVICES']
    finally:
        sys.path.pop(0)
        sys.modules.pop('common',None)
        if previous is not None:
            sys.modules['common'] = previous
    for spec in specs.values():
        spec['password'] = key()
    agents = {s['agent']:key() for s in specs.values()}
    sentinal = {name:key() for name in agents}
    write('sentinal','opt/sentinal/server.json',dict(**auth(),agents=sentinal))
    session = key()
    write('media','etc/i3mation/backup.key',
          hmac.digest(session.encode(),b'i3mation/full-backup/v1','sha256').hex())
    offsite = dict(export_uuid=cfg['volume']['offsite'],export_serial=cfg['drive']['offsite'])
    write('backup','etc/homelab-backup/server.json',dict(
        **auth(),database='/var/lib/homelab-backup/server.sqlite', store=paths['store'],
        volume_uuid=cfg['volume']['backup'],certificate='/etc/homelab-backup/server.crt',
        certificate_key='/etc/homelab-backup/server.key',session_secret=session,
        devices=specs,agents=agents,**offsite))
    for name, token in agents.items():
        mac = name == 'mac'
        base = '/Library/Application Support/Homelab Backup' if mac else '/etc/homelab-backup'
        cursor = '/Library/Application Support/Sentinal/cursor' if mac else '/var/lib/sentinal-agent/cursor'
        write(name,'opt/sentinal-agent/agent.json',dict(id=name,token=sentinal[name],cursor=cursor))
        selected = {}
        ssh = []
        for device,spec in specs.items():
            if spec['agent'] != name:
                continue
            alias = 'homelab-backup-'+device
            ssh.extend(['Host '+alias,' HostName '+address['backup'],' User bkp-'+device,
                        f' IdentityFile "{base}/id_ed25519"',f' UserKnownHostsFile "{base}/known_hosts"',
                        ' StrictHostKeyChecking yes',' IdentitiesOnly yes',' BatchMode yes'])
            command = shlex.join(['/usr/bin/ssh','-F',base+'/ssh_config',alias,'-s','sftp'])
            selected[device] = dict(spec, repository='sftp:'+alias+':/repo',ssh_command=command)
        write(name,base[1:]+'/ssh_config','\n'.join(ssh)+'\n')
        write(name,base[1:]+'/agent.json' if mac else 'etc/homelab-backup-agent.json',
              dict(id=name,token=token,server='https://'+address['backup']+':'+str(cfg['port']['backup_agent']),
                   ca_file=base+'/server.crt',devices=selected,user=users['mac'] if mac else '',
                   state=base if mac else '/var/lib/homelab-backup',
                   restic=base+'/bin/restic' if mac else '/usr/bin/restic',
                   **(offsite if name=='proxmox' else {})))
