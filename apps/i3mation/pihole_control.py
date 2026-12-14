"""Dedicated pinned SSH client for the selected Pi-hole's fixed actions."""
import json
from pathlib import Path
import subprocess

ROOT=Path('/etc/i3mation/pihole')
DURATIONS=(30,60,120,300)
ALLOWED={'status','resume',*(f'pause-{n}' for n in DURATIONS)}


def ready():
    return all((ROOT/name).is_file() for name in ('identity','known_hosts'))


def run(action):
    if action not in ALLOWED or not ready():raise ValueError('Pi-hole control is not enrolled')
    args=['/usr/bin/ssh','-F','/dev/null','-T','-i',str(ROOT/'identity'),
          '-o','UserKnownHostsFile='+str(ROOT/'known_hosts'),'-o','GlobalKnownHostsFile=/dev/null',
          '-o','StrictHostKeyChecking=yes','-o','HostKeyAlgorithms=ssh-ed25519',
          '-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','ConnectTimeout=4',
          'i3mation-dns@@@address.pi@@',action]
    result=subprocess.run(args,stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=25)
    if result.returncode or len(result.stdout)>4096:raise RuntimeError('Pi-hole could not confirm the requested state')
    data=json.loads(result.stdout)
    if not isinstance(data,dict) or set(data)!={'blocking','timer_seconds'} or data['blocking'] not in ('enabled','disabled'):
        raise RuntimeError('Pi-hole confirmation was invalid')
    return data
