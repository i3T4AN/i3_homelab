"""Render a new tree without modifying templates or rotating installed secrets."""
import argparse
import datetime
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tomllib
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ROOT = Path(__file__).resolve().parent
EXAMPLE = json.loads((ROOT / 'example.json').read_text())
TOKEN = re.compile(r'@@(\w+)\.(\w+)@@')


def validate(cfg):
    if set(cfg) != set(EXAMPLE):
        raise ValueError('Check section names against lab.toml')
    for group, fields in EXAMPLE.items():
        if not isinstance(cfg[group], dict) or cfg[group].keys() != fields.keys():
            raise ValueError('Check fields in ' + group)
        for key, sample in fields.items():
            value = cfg[group][key]
            invalid = ValueError('Check ' + group + '.' + key)
            if type(value) is not type(sample) or not value:
                raise invalid
            if group == 'credentials':
                if key == 'pin' and not re.fullmatch('[0-9]{6}', value):
                    raise invalid
                if key == 'telegram_chat' and value != 'disabled' and not re.fullmatch('[1-9][0-9]{0,19}',value):
                    raise invalid
                if key == 'telegram_token' and value != 'disabled' and not re.fullmatch('[1-9][0-9]{0,19}:[A-Za-z0-9_-]{35,}',value):
                    raise invalid
            elif group == 'site' and key == 'restore_start':
                if datetime.date.fromisoformat(value).isoformat() != value:
                    raise invalid
            elif group == 'library':
                if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9 _-]{0,48}', value):
                    raise invalid
            elif group in ('directory','drive'):
                if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', value):
                    raise invalid
            elif group == 'address':
                ipaddress.IPv4Address(value)
            elif group == 'port':
                if not 1024 <= value <= 65535:
                    raise invalid
            elif group == 'container':
                if not 100 <= value <= 999999999:
                    raise invalid
            elif group == 'site' and key == 'network':
                network = ipaddress.IPv4Network(value)
                if network.prefixlen < 8 or ipaddress.IPv4Address(cfg['address']['media']) not in network:
                    raise invalid
            elif group == 'site' and key == 'timezone':
                if not re.fullmatch(r'[A-Za-z0-9_+/-]+', value):
                    raise invalid
                ZoneInfo(value)
            elif group == 'site' and key == 'coordinates':
                if not re.fullmatch(r'-?\d+(\.\d+)?,-?\d+(\.\d+)?', value):
                    raise invalid
                lat, lon = map(float, value.split(','))
                if abs(lat) > 90 or abs(lon) > 180:
                    raise invalid
            elif group == 'path':
                if not re.fullmatch(r'(/[a-zA-Z0-9_][a-zA-Z0-9_.-]*)+', value):
                    raise invalid
            elif group == 'volume':
                pattern = r'[\da-fA-F]{4}-[\da-fA-F]{4}' if len(sample)==9 else r'[\da-fA-F]{8}(-[\da-fA-F]{4}){3}-[\da-fA-F]{12}'
                if not re.fullmatch(pattern, value):
                    raise invalid
            elif group == 'sensor':
                if not re.fullmatch(r'[a-f0-9]{12}', value):
                    raise invalid
            elif not re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_-]{0,63}', value):
                raise invalid
    cred = cfg['credentials']
    if (cred['telegram_chat'] == 'disabled') != (cred['telegram_token'] == 'disabled'):
        raise ValueError('Configure both Telegram fields or disable both')
    for group in ('container', 'volume','drive','library','directory','port'):
        if len(set(cfg[group].values())) != len(cfg[group]):
            raise ValueError('Duplicate values in ' + group)


def render(cfg, dest):
    validate(cfg)
    dest.mkdir(mode=0o700)
    public = {k:v for k,v in cfg.items() if k != 'credentials'}
    for src in sorted((ROOT / 'apps').rglob('*')):
        if src.is_symlink():
            raise ValueError('Unexpected symlink')
        if not src.is_file() or '__pycache__' in src.parts:
            continue
        target = dest / src.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        if src.suffix == '.png':
            shutil.copyfile(src, target)
            continue
        data = TOKEN.sub(lambda m: str(public[m[1]][m[2]]), src.read_text())
        if TOKEN.search(data):
            raise ValueError('Unresolved template in ' + src.name)
        if src.suffix == '.py':
            compile(data, str(target), 'exec')
        if src.suffix in ('.json', '.webmanifest'):
            json.loads(data)
        target.write_text(data)
        shutil.copymode(src, target)
    apps = dest / 'apps'
    center = apps / 'command-center'
    for app in ('magnet-drop','backup','tv','sentinal','i3mation'):
        shutil.copyfile(center/'launcher_auth.py', apps/app/'launcher_auth.py')
    for src in [*(center/'static').glob('xterm*'), center/'XTERM-LICENSE']:
        shutil.copyfile(src, apps/'lapi/static'/src.name)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--demo', action='store_true', help='use fictional settings in preview/')
    args = parser.parse_args()
    try:
        cfg = EXAMPLE if args.demo else tomllib.loads((ROOT/'site.toml').read_text())
        output = ROOT / ('preview' if args.demo else 'build')
        if not args.demo and any(cfg['credentials'].get(k) == v for k,v in EXAMPLE['credentials'].items()
                                 if v != 'disabled'):
            raise ValueError('Replace all example credentials')
        render(cfg, output)
        if not args.demo:
            from native import generate
            generate(cfg, output)
        print('Rendered', output.name)
    except (ValueError, OSError, KeyError, ZoneInfoNotFoundError) as exc:
        sys.exit(str(exc))
