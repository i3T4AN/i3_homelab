"""Durable pending magnets and deduplicated, post-scan recovery exports."""
import base64
from contextlib import contextmanager
import fcntl
import http.cookiejar
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPCookieProcessor

STATE = Path('/var/lib/magnet-drop')
MEDIA_DIRS = {'@@directory.collection@@', '@@directory.films@@', '@@directory.extra_films@@', '@@directory.series@@', '@@directory.extra_series@@'}


def identities(magnet):
    keys = []
    for xt in parse_qs(urlsplit(magnet).query).get('xt', []):
        if re.fullmatch(r'urn:btih:[a-f0-9]{40}', xt, re.I):
            keys.append(xt[9:].lower())
        elif re.fullmatch(r'urn:btih:[a-z2-7]{32}', xt, re.I):
            keys.append(base64.b32decode(xt[9:].upper()).hex())
        elif re.fullmatch(r'urn:btmh:1220[a-f0-9]{64}', xt, re.I):
            keys.append(xt[13:].lower())
    if not keys:
        raise ValueError('Magnet has no supported info hash')
    return list(dict.fromkeys(keys))


class Catalog:
    def __init__(self, directory=STATE):
        self.directory = Path(directory)

    @contextmanager
    def database(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Serialize SQLite updates AND export replacement across web/scan processes.
        with (self.directory / 'catalog.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            db = sqlite3.connect(self.directory / 'magnet-catalog.sqlite3', timeout=30)
            os.chmod(self.directory / 'magnet-catalog.sqlite3', 0o600)
            db.row_factory = sqlite3.Row
            try:
                db.execute('PRAGMA synchronous=FULL')
                db.execute('''CREATE TABLE IF NOT EXISTS magnets (
                    hash TEXT PRIMARY KEY, magnet TEXT NOT NULL, name TEXT,
                    category TEXT, content_path TEXT, first_seen REAL NOT NULL,
                    completed_at REAL, archived_at REAL, provenance TEXT)''')
                yield db
                db.commit()
                self.export(db)
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

    def export(self, db):
        rows = [dict(row) for row in db.execute(
            'SELECT * FROM magnets WHERE archived_at IS NOT NULL ORDER BY first_seen,hash')]
        outputs = {'magnets.txt': ''.join(row['magnet'] + '\n' for row in rows),
                   'magnets.json': json.dumps({'version': 1, 'magnets': rows}, indent=2) + '\n'}
        for name, value in outputs.items():
            pending = self.directory / (name + '.next')
            with pending.open('w') as f:
                os.fchmod(f.fileno(), 0o600)
                f.write(value)
                f.flush()
                os.fsync(f.fileno())
            pending.replace(self.directory / name)
        descriptor = os.open(self.directory, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def record(self, db, magnet, category='', name=''):
        keys = identities(magnet)
        row = db.execute('SELECT hash FROM magnets WHERE hash IN (' +
                         ','.join('?' for _ in keys) + ')', keys).fetchone()
        key = row['hash'] if row else keys[0]
        db.execute('''INSERT OR IGNORE INTO magnets
            (hash,magnet,name,category,first_seen) VALUES (?,?,?,?,?)''',
                   (key, magnet, name, category, time.time()))
        return key

    def stage(self, links, category):
        with self.database() as db:
            for link in links:
                name = parse_qs(urlsplit(link).query).get('dn', [''])[0]
                self.record(db, link, category, name)

    def observe(self, rows):
        with self.database() as db:
            for row in rows:
                path = Path(row.get('content_path') or row.get('save_path') or '')
                if not (len(path.parts) >= 4 and path.parts[:3] == ('/', 'srv', 'media')
                        and path.parts[3] in MEDIA_DIRS):
                    continue
                magnet = row.get('magnet_uri')
                if not magnet:
                    continue
                key = self.record(db, magnet, row.get('category', ''), row.get('name', ''))
                completed = (row.get('progress', 0) >= 1 and row.get('amount_left', -1) == 0
                             and row.get('state') in
                             {'uploading', 'stalledUP', 'stoppedUP', 'pausedUP', 'queuedUP', 'forcedUP'})
                # Never erase a completion observation when a queue entry is removed.
                db.execute('''UPDATE magnets SET name=?,category=?,content_path=?,
                    completed_at=CASE WHEN ? THEN COALESCE(completed_at,?) ELSE completed_at END
                    WHERE hash=?''', (row.get('name', ''), row.get('category', ''), str(path),
                                     completed, time.time(), key))

    def ready(self):
        with self.database() as db:
            return [dict(row) for row in db.execute('''SELECT hash,content_path FROM magnets
                WHERE completed_at IS NOT NULL AND archived_at IS NULL''')]

    def archive(self, hashes):
        with self.database() as db:
            for key in hashes:
                db.execute('''UPDATE magnets SET archived_at=?,provenance='completed_plex_scan'
                    WHERE hash=? AND completed_at IS NOT NULL AND archived_at IS NULL''',
                           (time.time(), key))

    def seed(self, rows):
        with self.database() as db:
            for row in rows:
                key = self.record(db, row['magnet'], row.get('category', ''), row.get('name', ''))
                db.execute('''UPDATE magnets SET archived_at=?,provenance='historical_recovery'
                    WHERE hash=? AND archived_at IS NULL''', (time.time(), key))


def download_rows():
    cfg = json.loads(Path('/etc/magnet-drop.json').read_text())
    base = 'http://127.0.0.1:@@port.qbit@@'
    client = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(endpoint, data=None):
        request = Request(base + '/api/v2/' + endpoint,
                          data=urlencode(data).encode() if data is not None else None,
                          headers={'Referer': base})
        with client.open(request, timeout=20) as response:
            return response.read()

    assert call('auth/login', {'username': cfg['qbit_username'],
                               'password': cfg['qbit_password']}).strip() == b'Ok.'
    try:
        return json.loads(call('torrents/info'))
    finally:
        call('auth/logout', {})


def main():
    catalog = Catalog()
    if sys.argv[1:] == ['ready']:
        try:
            catalog.observe(download_rows())
        except (OSError, ValueError, AssertionError):
            # Preserve Plex scanning and already-observed completions during a
            # downloader outage. New completions are retried by the scan timer.
            print('Downloader unavailable; using durable completion observations.', file=sys.stderr)
        print(json.dumps(catalog.ready()))
    elif sys.argv[1:] == ['archive']:
        catalog.archive(json.load(sys.stdin))
    elif sys.argv[1:] == ['seed']:
        catalog.seed(json.load(sys.stdin))
    else:
        raise SystemExit('Use ready, archive, or seed (JSON on stdin).')


if __name__ == '__main__':
    main()
