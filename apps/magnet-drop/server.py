#!/usr/bin/env python3
"""Small LAN-only magnet submission gateway. No third-party Python dependencies."""
import base64
import hashlib
import hmac
import http.cookiejar
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import stat
import threading
import time
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPCookieProcessor
from magnet_catalog import Catalog

CONFIG = json.loads(Path(os.environ.get('MAGNET_DROP_CONFIG', '/etc/magnet-drop.json')).read_text())
CATALOG = Catalog(CONFIG.get('catalog_directory', '/var/lib/magnet-drop'))
STATIC = Path(__file__).parent / 'static'
QBIT = 'http://127.0.0.1:@@port.qbit@@'
HOSTS = set(CONFIG.get('allowed_hosts', ['@@address.media@@', '127.0.0.1', 'localhost']))
LOCK = threading.Lock()
FILES = {'/': ('index.html', 'text/html; charset=utf-8'), '/app.js': ('app.js', 'text/javascript'), '/style.css': ('style.css', 'text/css'), '/manifest.webmanifest': ('manifest.webmanifest', 'application/manifest+json'), '/icon-192.png': ('icon-192.png', 'image/png'), '/icon-512.png': ('icon-512.png', 'image/png'), '/apple-touch-icon.png': ('apple-touch-icon.png', 'image/png')}

FILES.update({
    '/theme.js': ('theme.js', 'text/javascript'),
    '/palette.css': ('palette.css', 'text/css'),
})
MEDIA_ROOT = Path('@@path.library@@')
LIBRARIES = {'@@library.collection@@': MEDIA_ROOT / '@@directory.collection@@', '@@library.films@@': MEDIA_ROOT / '@@directory.films@@', '@@library.extra_films@@': MEDIA_ROOT / '@@directory.extra_films@@', '@@library.series@@': MEDIA_ROOT / '@@directory.series@@', '@@library.extra_series@@': MEDIA_ROOT / '@@directory.extra_series@@'}

def browse_library(query):
    library = query.get('library', ['@@library.collection@@'])[0]
    relative = query.get('path', [''])[0]
    search = query.get('search', [''])[0].strip().casefold()
    offset = int(query.get('offset', ['0'])[0])
    if library not in LIBRARIES or len(relative) > 4096 or len(search) > 200 or offset < 0:
        raise ValueError()
    if relative.startswith('/') or '\x00' in relative or any(part in ('.', '..') for part in relative.split('/')):
        raise ValueError()
    root = LIBRARIES[library]
    if root.is_symlink():
        raise ValueError()
    target = root
    for part in Path(relative).parts:
        target = target / part
        if target.is_symlink():
            raise ValueError()
    target = target.resolve(strict=True)
    if not target.is_relative_to(root) or not target.is_dir():
        raise ValueError()
    entries = []
    with os.scandir(target) as iterator:
        for entry in iterator:
            if entry.name.startswith('.') or (search and search not in entry.name.casefold()):
                continue
            try:
                metadata = entry.stat(follow_symlinks=False)
            except (FileNotFoundError, PermissionError):
                continue
            directory = stat.S_ISDIR(metadata.st_mode)
            if not directory and not stat.S_ISREG(metadata.st_mode):
                continue
            entries.append({'name': entry.name, 'directory': directory, 'size': None if directory else metadata.st_size, 'modified': int(metadata.st_mtime)})
    entries.sort(key=lambda entry: (not entry['directory'], entry['name'].casefold()))
    page_size = 100
    return {'library': library, 'path': relative, 'entries': entries[offset:offset + page_size], 'total': len(entries), 'offset': offset, 'page_size': page_size}

class Qbit:
    def __init__(self):
        self.client = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.lock = threading.Lock()
        self.logged_in = False

    def raw(self, endpoint, data=None):
        request = Request(QBIT + '/api/v2/' + endpoint, data=urlencode(data).encode() if data is not None else None, headers={'Referer': QBIT})
        with self.client.open(request, timeout=12) as response:
            return response.read()

    def call(self, endpoint, data=None):
        with self.lock:
            for attempt in range(2):
                if not self.logged_in:
                    result = self.raw('auth/login', {'username': CONFIG['qbit_username'], 'password': CONFIG['qbit_password']})
                    if result.strip() != b'Ok.':
                        raise RuntimeError('Download service login failed')
                    self.logged_in = True
                try:
                    return self.raw(endpoint, data)
                except HTTPError as error:
                    if error.code != 403 or attempt:
                        raise
                    self.logged_in = False

QB = Qbit()

def session_cookie():
    expires = str(int(time.time()) + 365 * 86400)
    signature = hmac.new(CONFIG['session_secret'].encode(), expires.encode(), hashlib.sha256).hexdigest()
    return expires + '.' + signature

def magnet_valid(value):
    if not isinstance(value, str) or len(value) > 8192 or any(ord(c) < 32 for c in value):
        return False
    try:
        parts = urlsplit(value)
        xts = parse_qs(parts.query).get('xt', [])
        return parts.scheme.lower() == 'magnet' and not parts.netloc and any(re.fullmatch(r'urn:btih:(?:[a-fA-F0-9]{40}|[a-zA-Z2-7]{32})|urn:btmh:1220[a-fA-F0-9]{64}', xt, re.I) for xt in xts)
    except ValueError:
        return False

class Handler(BaseHTTPRequestHandler):
    server_version = 'MagnetDrop'
    def setup(self):
        super().setup()
        self.connection.settimeout(15)
    def log_message(self, fmt, *args):
        logging.info('%s %s', self.client_address[0], fmt % args)

    def reply(self, status, data, content_type='application/json', cookie=None):
        body = json.dumps(data).encode() if content_type == 'application/json' else data
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store' if self.path.startswith('/api/') else 'no-cache')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'")
        if cookie:
            self.send_header('Set-Cookie', cookie)
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        try:
            host = urlsplit('http://' + self.headers.get('Host', '')).hostname
            address = ipaddress.ip_address(self.client_address[0])
            return host in HOSTS and (address.is_loopback or address in ipaddress.ip_network('@@site.network@@'))
        except ValueError:
            return False

    def authenticated(self):
        if self.headers.get('X-Command-Session'):
            import launcher_auth
            return bool(launcher_auth.verify(self.headers,'magnet'))
        try:
            cookie = SimpleCookie(self.headers.get('Cookie', ''))
            expires, signature = cookie['magnet_session'].value.split('.')
            expected = hmac.new(CONFIG['session_secret'].encode(), expires.encode(), hashlib.sha256).hexdigest()
            return int(expires) > time.time() and hmac.compare_digest(signature, expected)
        except (KeyError, ValueError, CookieError):
            return False

    def do_GET(self):
        if not self.allowed():
            return self.reply(403, {'error': 'Available on your home network only.'})
        path = urlsplit(self.path).path
        if path == '/api/session':
            return self.reply(200, {'authenticated': self.authenticated()})
        if path == '/api/magnets/backup':
            if not self.authenticated():
                return self.reply(401, {'error': 'Enter your access code to continue.'})
            try:
                return self.reply(200, (CATALOG.directory / 'magnets.txt').read_bytes(),
                                  'text/plain; charset=utf-8')
            except OSError:
                return self.reply(503, {'error': 'The magnet backup is unavailable.'})
        if path in ('/api/storage', '/api/library'):
            if not self.authenticated():
                return self.reply(401, {'error': 'Enter your access code to continue.'})
            if not os.path.ismount(MEDIA_ROOT):
                return self.reply(503, {'error': 'The media drive is not mounted.'})
            try:
                if path == '/api/storage':
                    usage = shutil.disk_usage(MEDIA_ROOT)
                    return self.reply(200, {'name': 'Media drive', 'total': usage.total, 'used': usage.used, 'free': usage.free, 'used_percent': round(usage.used / usage.total * 100, 1)})
                return self.reply(200, browse_library(parse_qs(urlsplit(self.path).query, keep_blank_values=True)))
            except (ValueError, FileNotFoundError, NotADirectoryError):
                return self.reply(400, {'error': 'Choose a folder inside one of your five libraries.'})
            except OSError:
                return self.reply(503, {'error': 'This folder is unavailable or cannot be read.'})
        if path == '/api/downloads':
            if not self.authenticated():
                return self.reply(401, {'error': 'Enter your access code to continue.'})
            try:
                rows = json.loads(QB.call('torrents/info?sort=added_on&reverse=true'))
                active_states = {'downloading', 'forcedDL', 'metaDL', 'forcedMetaDL', 'checkingDL', 'allocating', 'moving'}
                rows.sort(key=lambda row: 0 if row['state'] in active_states else 1 if row['state'] == 'queuedDL' else 2)
                safe = [{k: r.get(k) for k in ['hash', 'name', 'progress', 'state', 'dlspeed', 'eta', 'category', 'size']} for r in rows]
                summary = {
                    'total': len(rows),
                    'downloading': sum(row['state'] in {'downloading', 'forcedDL'} for row in rows),
                    'queued': sum(row['state'] == 'queuedDL' for row in rows),
                    'download_speed': sum(row.get('dlspeed', 0) for row in rows),
                }
                return self.reply(200, {'downloads': safe, 'summary': summary})
            except (OSError, URLError, RuntimeError, ValueError):
                return self.reply(503, {'error': 'The download service is unavailable. Try again shortly.'})
        if path in FILES:
            filename, content_type = FILES[path]
            return self.reply(200, (STATIC / filename).read_bytes(), content_type)
        self.reply(404, {'error': 'Not found.'})

    def do_POST(self):
        if not self.allowed():
            return self.reply(403, {'error': 'Available on your home network only.'})
        host = self.headers.get('Host', '')
        origin = self.headers.get('Origin')
        if origin != 'https://' + host or self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
            return self.reply(403, {'error': 'Open this page directly to continue.'})
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 100000:
                return self.reply(413, {'error': 'Please submit up to 10 links at a time.'})
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError()
        except (ValueError, UnicodeError):
            return self.reply(400, {'error': 'Invalid request.'})
        path = urlsplit(self.path).path
        if path == '/api/login':
            with LOCK:
                pin = str(data.get('code', ''))[:64]
                digest = hashlib.pbkdf2_hmac('sha256', pin.encode(), base64.b64decode(CONFIG['pin_salt']), 210000).hex()
                if not hmac.compare_digest(digest, CONFIG['pin_hash']):
                    return self.reply(401, {'error': 'That code didn’t match. Try again.'})
            return self.reply(200, {'ok': True}, cookie='magnet_session=' + session_cookie() + '; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=31536000')
        if not self.authenticated():
            return self.reply(401, {'error': 'Enter your access code to continue.'})
        if path == '/api/logout':
            return self.reply(200, {'ok': True}, cookie='magnet_session=; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=0')
        if path == '/api/downloads/remove':
            torrent_hash = data.get('hash')
            if not isinstance(torrent_hash, str) or not re.fullmatch(r'(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})', torrent_hash):
                return self.reply(400, {'error': 'Choose one queue item to remove.'})
            try:
                rows = json.loads(QB.call('torrents/info?' + urlencode({'hashes': torrent_hash})))
                if not rows:
                    return self.reply(404, {'error': 'This item is already out of the queue. Refresh to see the latest.'})
                # Save completion evidence before removing the downloader's record.
                CATALOG.observe(rows)
                # Queue removal must never delete media, even if a caller asks.
                QB.call('torrents/delete', {'hashes': torrent_hash, 'deleteFiles': 'false'})
                return self.reply(200, {'ok': True})
            except (OSError, URLError, RuntimeError, ValueError, sqlite3.Error):
                return self.reply(503, {'error': 'Could not remove the item. Try again shortly.'})
        if path != '/api/magnets':
            return self.reply(404, {'error': 'Not found.'})
        links = data.get('links')
        category = data.get('category', '@@library.films@@')
        if not isinstance(links, list) or not 1 <= len(links) <= 10 or not all(magnet_valid(v) for v in links):
            return self.reply(400, {'error': 'Paste a valid magnet link, with one link per line (up to 10).'})
        if not isinstance(category, str) or category not in LIBRARIES:
            return self.reply(400, {'error': 'Choose a valid library.'})
        links = list(dict.fromkeys(links))
        try:
            # Persist first: a lost HTTP reply/restart must not lose an accepted link.
            # Pending links are exported only after completed-download + scan evidence.
            CATALOG.stage(links, category)
            result = QB.call('torrents/add', {'urls': '\n'.join(links), 'category': category, 'autoTMM': 'true', 'ratioLimit': 0})
            if result.strip() not in [b'Ok.', b'']:
                return self.reply(422, {'error': 'The download service could not accept these links.'})
            self.reply(200, {'ok': True, 'count': len(links)})
        except (OSError, URLError, RuntimeError, sqlite3.Error):
            self.reply(503, {'error': 'The download service is unavailable. Your links are still here—try again.'})

if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    server = ThreadingHTTPServer((os.environ.get('BIND', '127.0.0.1'), int(os.environ.get('PORT', '@@port.magnet@@'))), Handler)
    server.daemon_threads = True
    server.serve_forever()
