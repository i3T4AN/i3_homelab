#!/usr/bin/python3
"""Resumable, checksum-verified archive acquisition; no writable web API."""
import concurrent.futures
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from common import config, volume_ready, atomic_json

STOP = threading.Event()
NS = {'m': 'urn:ietf:params:xml:ns:metalink'}


def catalog_entries(library):
    """Recognize the exact file and Kiwix name already in the persisted catalog."""
    try:
        books = ET.parse(library).getroot()
    except (OSError, ET.ParseError):
        return set()
    return {((library.parent / book.get('path')).resolve(), book.get('name'))
            for book in books.findall('book') if book.get('path') and book.get('name')}


def resolve(a, cache):
    if a['filename'] in cache: return a, cache[a['filename']]
    request = urllib.request.Request(a['metalink'], headers={'User-Agent': 'i3nternet/1.0 Kiwix offline library'})
    document = ET.fromstring(urllib.request.urlopen(request, timeout=30).read())
    item = document.find('m:file', NS)
    if item is None or item.attrib['name'] != a['filename']: raise RuntimeError('Unexpected Metalink file')
    digest = next((h.text for h in item.findall('m:hash', NS) if h.attrib.get('type') == 'sha-256'), None)
    urls = [u.text for u in item.findall('m:url', NS) if u.text.startswith('https://')]
    if not digest or not urls: raise RuntimeError('Archive has no SHA-256/HTTPS download metadata')
    return a, {'size': int(item.findtext('m:size', namespaces=NS)), 'sha256': digest, 'urls': urls[:6]}

def publish(a, root, records, *, downloaded):
    state_dir = root / "state"
    incoming = root / 'incoming' / a['filename']; destination = root / 'archives' / a['filename']
    if downloaded:
        if incoming.stat().st_size != records[a['id']]['size']:
            raise RuntimeError('Completed archive size mismatch')
        if destination.exists():
            raise RuntimeError('Archive already exists. Preserve both files for inspection.')
        incoming.replace(destination)
    library = state_dir / 'library.xml'; pending = state_dir / 'library.next.xml'
    pending.write_text(library.read_text() if library.exists() else '<?xml version="1.0"?><library version="20110515"></library>')
    result = subprocess.run(['kiwix-manage', str(pending), 'add', str(destination)],
                            capture_output=True, text=True)
    if result.returncode: raise RuntimeError('Archive metadata check failed: ' + result.stderr[-250:])
    pending.replace(library)
    records[a['id']].update(status='ready', completed=records[a['id']]['size'], speed=0, error='')
    print('Ready: ' + a['title'], flush=True)

def main():
    cfg = config()
    if not volume_ready(cfg):
        raise RuntimeError('Dedicated i3nternet volume is unavailable')
    root = Path(cfg['root']); state_dir = root / 'state'
    lock = (state_dir / 'downloader.lock').open('a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    manifest = json.loads(Path('/opt/i3nternet/archives.json').read_text())
    records = {a['id']: dict(a, status='queued', completed=0, speed=0) for a in manifest}
    cache_file = state_dir / 'resolved.json'
    try: cache = json.loads(cache_file.read_text())
    except (OSError, ValueError): cache = {}
    secret_file = Path('/var/lib/i3nternet/rpc-secret')
    if not secret_file.exists():
        secret_file.write_text(secrets.token_urlsafe(32)); secret_file.chmod(0o600)
    token = secret_file.read_text().strip()
    session = state_dir / 'aria2.session'; session.touch(exist_ok=True)
    aria_config = Path('/var/lib/i3nternet/aria2.conf')
    aria_config.write_text('\n'.join([
        'enable-rpc=true', 'rpc-listen-all=false', 'rpc-listen-port=@@port.aria@@',
        'rpc-secret=' + token, 'dir=' + str(root / 'incoming'),
        'max-concurrent-downloads=4', 'max-connection-per-server=4', 'split=4',
        'min-split-size=16M', 'file-allocation=none', 'continue=true',
        'check-integrity=true', 'max-tries=10', 'retry-wait=15', 'timeout=30',
        'connect-timeout=15', 'auto-file-renaming=false', 'allow-overwrite=false',
        'save-session=' + str(session), 'input-file=' + str(session),
        'save-session-interval=15', 'max-download-result=1000',
        'console-log-level=warn', 'summary-interval=0', 'enable-color=false',
    ]) + '\n'); aria_config.chmod(0o600)
    aria = subprocess.Popen(['aria2c', '--conf-path=' + str(aria_config)])

    def rpc(method, *params):
        body = json.dumps({'jsonrpc': '2.0', 'id': 'i3nternet',
                           'method': 'aria2.' + method, 'params': ['token:' + token, *params]}).encode()
        request = urllib.request.Request('http://127.0.0.1:@@port.aria@@/jsonrpc', data=body,
                                         headers={'Content-Type': 'application/json'})
        result = json.load(urllib.request.urlopen(request, timeout=10))
        if 'error' in result: raise RuntimeError(result['error']['message'])
        return result['result']

    def save():
        if not volume_ready(cfg): raise RuntimeError('Archive volume disappeared')
        atomic_json(state_dir / 'downloads.json', {'updated': time.time(), 'archives': list(records.values())})

    try:
        for _ in range(30):
            try: rpc('getVersion'); break
            except Exception:
                if aria.poll() is not None: raise RuntimeError('aria2 failed to start')
                time.sleep(.3)
        existing = rpc('tellActive') + rpc('tellWaiting', 0, 1000) + rpc('tellStopped', 0, 1000)
        by_name = {Path(f['path']).name: job for job in existing for f in job.get('files', [])}
        indexed = catalog_entries(state_dir / "library.xml")
        jobs = {}
        save()
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futures = {pool.submit(resolve, a, cache): a for a in manifest}
            for future in concurrent.futures.as_completed(futures):
                if STOP.is_set(): return
                a = futures[future]; record = records[a['id']]
                try:
                    _, details = future.result(); cache[a['filename']] = details
                    record['size'] = details['size']; destination = root / 'archives' / a['filename']
                    if destination.exists() and destination.stat().st_size == details['size']:
                        # Re-adding an indexed ZIM reloads the entire library on every write.
                        if (destination.resolve(), a['id']) in indexed:
                            record.update(status='ready', completed=details['size'], speed=0, error='')
                        else:
                            publish(a, root, records, downloaded=False)
                        continue
                    job = by_name.get(a['filename'])
                    if job and job['status'] not in ['error', 'removed']:
                        gid = job['gid']
                    else:
                        gid = rpc('addUri', details['urls'], {
                            'out': a['filename'], 'checksum': 'sha-256=' + details['sha256'],
                            'dir': str(root / 'incoming')})
                    jobs[gid] = a
                except Exception as error:
                    record.update(status='error', error=str(error)[:250])
                save()
            atomic_json(cache_file, cache)
        while not STOP.is_set():
            if aria.poll() is not None: raise RuntimeError('aria2 exited unexpectedly')
            all_jobs = rpc('tellActive') + rpc('tellWaiting', 0, 1000) + rpc('tellStopped', 0, 1000)
            for job in all_jobs:
                a = jobs.get(job['gid'])
                if not a: continue
                record = records[a['id']]
                record.update(completed=int(job.get('completedLength', 0)),
                              speed=int(job.get('downloadSpeed', 0)),
                              status='verifying' if job.get('verifyIntegrityPending') == 'true' else
                              {'active': 'downloading', 'waiting': 'queued'}.get(job['status'], job['status']))
                if job['status'] == 'complete':
                    try:
                        publish(a, root, records, downloaded=True); rpc('removeDownloadResult', job['gid']); del jobs[job['gid']]
                    except Exception as error:
                        record.update(status='error', error=str(error)[:250])
                elif job['status'] == 'error':
                    record.update(status='error', error=job.get('errorMessage', 'Download failed'))
            save()
            remaining = [r for r in records.values() if r['status'] != 'ready']
            if not remaining:
                print('All selected archives are downloaded and verified.', flush=True)
                while not STOP.wait(30): pass
            if remaining and all(r['status'] == 'error' for r in remaining):
                raise RuntimeError('Unfinished archives will retry after service restart')
            STOP.wait(2)
    finally:
        try: rpc('saveSession'); rpc('shutdown')
        except Exception: pass
        try: aria.wait(timeout=15)
        except subprocess.TimeoutExpired: aria.terminate()


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    signal.signal(signal.SIGINT, lambda *_: STOP.set())
    main()
