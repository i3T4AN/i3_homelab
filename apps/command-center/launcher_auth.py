"""Short-lived, app-specific assertions for the internal Nginx auth subrequest."""
import hashlib
import hmac
from pathlib import Path
import time

APPS = ('backup', 'sentinal', 'magnet', 'tv', 'i3mation')


def key_for(secret, app):
    if app not in APPS:
        raise ValueError('Unknown launcher app')
    return hmac.digest(secret.encode(), ('launcher-v1/'+app).encode(), 'sha256')


def issue(secret, app, session):
    key = key_for(secret, app)
    owner = hmac.digest(key, session.encode(), 'sha256').hex()
    message = str(int(time.time()))+'.'+owner
    return message+'.'+hmac.digest(key, message.encode(), 'sha256').hex()


def verify(headers, app):
    value = headers.get('X-Command-Session', '')
    if len(value) != 140 or app not in APPS:
        return None
    try:
        stamp, owner, signature = value.split('.')
        if len(owner) != 64 or not -3 <= time.time()-int(stamp) <= 15:
            return None
        key = Path('/etc/command-launch-'+app+'.key').read_bytes()
        if len(key) != 32:
            return None
        expected = hmac.digest(key, (stamp+'.'+owner).encode(), 'sha256').hex()
        if hmac.compare_digest(expected, signature):
            return owner
    except (OSError, ValueError, TypeError):
        pass
    return None
