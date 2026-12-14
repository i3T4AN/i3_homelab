"""Shared storage identity checks. Never fall back to container storage."""
import json
import os
from pathlib import Path

CONFIG = Path(os.environ.get('I3NTERNET_CONFIG', '/etc/i3nternet.json'))


def config():
    return json.loads(CONFIG.read_text())


def volume_ready(cfg):
    root = Path(cfg['root'])
    try:
        return ((root / '.i3nternet-volume').read_text().strip() == cfg['uuid']
                and root.stat().st_dev != Path('/').stat().st_dev)
    except OSError:
        return False


def atomic_json(path, value):
    path = Path(path)
    pending = path.with_name(path.name + '.next')
    pending.write_text(json.dumps(value, separators=(',', ':')))
    pending.replace(path)
