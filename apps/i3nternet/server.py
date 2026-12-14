#!/usr/bin/python3
"""i3nternet search, lightweight reader and explicit saved-page snapshots."""
import concurrent.futures
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from common import config, volume_ready
import saved_pages

CFG = config()
STATIC = Path(__file__).with_name('static')
MANIFEST = json.loads(Path(__file__).with_name('archives.json').read_text())
SEARCHES = threading.BoundedSemaphore(2)
LOADED = {"time": 0, "names": set()}
LOADED_LOCK = threading.Lock()


def loaded_names():
    with LOADED_LOCK:
        if time.monotonic() - LOADED["time"] < 2:
            return LOADED["names"]
        names = set()
        try:
            data = urllib.request.urlopen("http://127.0.0.1:@@port.kiwix@@/i3nternet/read/catalog/v2/entries?count=-1", timeout=3).read(8 * 1024 * 1024)
            for entry in ET.fromstring(data):
                if entry.tag.split("}")[-1] == "entry":
                    names.update(e.text for e in entry if e.tag.split("}")[-1] == "name")
        except (OSError, ET.ParseError):
            pass
        LOADED.update(time=time.monotonic(), names=names)
        return names
ARTICLE_CSP = "default-src 'none'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'none'; object-src 'none'; base-uri 'none'; frame-ancestors 'self'; form-action 'none'"
CSP = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'self'"


def live_transfers():
    """Read local aria2 progress during downloader recovery as well as normal runs."""
    try:
        token = Path('/var/lib/i3nternet/rpc-secret').read_text().strip()
        fields = ['files', 'status', 'totalLength', 'completedLength', 'downloadSpeed', 'verifyIntegrityPending']
        calls = [{'methodName': 'aria2.tellActive', 'params': ['token:'+token, fields]},
                 {'methodName': 'aria2.tellWaiting', 'params': ['token:'+token, 0, 1000, fields]}]
        payload = json.dumps({'jsonrpc': '2.0', 'id': 'status', 'method': 'system.multicall', 'params': [calls]}).encode()
        request = urllib.request.Request('http://127.0.0.1:@@port.aria@@/jsonrpc', data=payload,
                                         headers={'Content-Type': 'application/json'})
        result = json.loads(urllib.request.urlopen(request, timeout=1).read(4*1024*1024))['result']
        return {Path(file['path']).name: job for group in result for job in group[0] for file in job['files']}
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return {}


def status():
    online = volume_ready(CFG)
    state = {}
    if online:
        try: state = json.loads((Path(CFG['root']) / 'state/downloads.json').read_text())
        except (OSError, ValueError): pass
    records = {a['id']: a for a in state.get('archives', [])}
    resolved = {}
    if online:
        try: resolved = json.loads((Path(CFG['root']) / 'state/resolved.json').read_text())
        except (OSError, ValueError): pass
    transfers = live_transfers() if online else {}
    archives = []
    loaded = loaded_names() if online else set()
    for archive in MANIFEST:
        item = dict(archive)
        item.update({k: records.get(archive['id'], {}).get(k, default) for k, default in [
            ('status', 'queued'), ('completed', 0), ('speed', 0), ('error', '')]})
        item['size'] = resolved.get(archive['filename'], {}).get('size', records.get(archive['id'], {}).get('size', archive['size']))
        job = transfers.get(archive['filename'])
        if job:
            item.update(completed=int(job.get('completedLength', 0)), speed=int(job.get('downloadSpeed', 0)),
                        status='verifying' if job.get('verifyIntegrityPending') == 'true' else
                        {'active': 'downloading', 'waiting': 'queued'}.get(job['status'], job['status']))
        if online:
            try:
                if (Path(CFG['root']) / 'archives' / archive['filename']).stat().st_size == item['size']:
                    item.update(status='ready', completed=item['size'], speed=0, error='')
            except OSError: pass
        item['reader'] = '/i3nternet/read/content/' + urllib.parse.quote(Path(item['filename']).stem) + '/'
        if not online: item['status'] = 'unavailable'
        elif item['status'] == 'ready' and item['id'] not in loaded: item['status'] = 'indexing'
        archives.append(item)
    disk = None
    if online:
        stat = __import__('os').statvfs(CFG['root'])
        disk = {'total': stat.f_blocks * stat.f_frsize, 'free': stat.f_bavail * stat.f_frsize,
                'used': (stat.f_blocks - stat.f_bfree) * stat.f_frsize}
    return {'online': online, 'disk': disk, 'archives': archives, 'updated': state.get('updated'),
            'ready': sum(a['status'] == 'ready' for a in archives), 'total': len(archives),
            'speed': sum(a['speed'] for a in archives),
            'completed': sum(a['completed'] for a in archives),
            'expected': sum(a['size'] for a in archives)}


def search(query, source, start=0):
    import search_engine
    archives=[a for a in status()['archives'] if a['status']=='ready'
              and (source=='all' or a['category']==source or a['id']==source)]
    info=saved_pages.stats()
    if info['count'] and source in ['all','saved']:
        archives.append({'id':'saved','category':'saved','filename':'saved-pages-v'+str(info['revision']),'title':'Saved pages'})
    if source=='saved' and not info['count']:
        return {'items':[],'total':0,'message':'No pages saved yet.'}
    return search_engine.search(query,source,archives,start)


class Handler(BaseHTTPRequestHandler):
    server_version = 'i3nternet'

    def send(self, code, body, kind='application/json; charset=utf-8', cache='no-store', policy=None):
        if isinstance(body, (dict, list)): body = json.dumps(body).encode()
        elif isinstance(body, str): body = body.encode()
        self.send_response(code)
        for key, value in [('Content-Type', kind), ('Content-Length', str(len(body))),
                           ('Cache-Control', cache), ('Content-Security-Policy', policy or CSP),
                           ('X-Content-Type-Options', 'nosniff'), ('Referrer-Policy', 'same-origin')]:
            self.send_header(key, value)
        self.end_headers()
        if self.command != 'HEAD': self.wfile.write(body)

    def do_HEAD(self): self.do_GET()

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path in ['/web','/web-image'] or parsed.path.startswith(('/saved/','/saved-image/')):
            try:
                if parsed.path=='/web':
                    page=saved_pages.snapshot(urllib.parse.parse_qs(parsed.query).get('url',[''])[0])
                    self.send(200,saved_pages.render(page),'text/html; charset=utf-8',policy=ARTICLE_CSP)
                elif parsed.path=='/web-image':
                    image=saved_pages.fetch(urllib.parse.parse_qs(parsed.query).get('url',[''])[0],'image')
                    self.send(200,image['data'],image['mime'],'public, max-age=3600',ARTICLE_CSP)
                elif parsed.path.startswith('/saved-image/'):
                    image=saved_pages.image(parsed.path.rsplit('/',1)[-1])
                    if image:self.send(200,image['data'],image['mime'],'public, max-age=86400',ARTICLE_CSP)
                    else:self.send(404,{'error':'Image not saved'})
                else:
                    page=saved_pages.get(parsed.path.rsplit('/',1)[-1])
                    if page:self.send(200,saved_pages.render(page,saved=True),'text/html; charset=utf-8',policy=ARTICLE_CSP)
                    else:self.send(404,{'error':'Page not saved'})
            except saved_pages.WebError as error:
                self.send(400,'<!doctype html><html><head><meta name=viewport content="width=device-width,initial-scale=1"><link rel=stylesheet href=/i3nternet/web.css><title>Web reader</title></head><body><article><h1>Could not open this page</h1><p>'+__import__('html').escape(str(error))+'</p></article></body></html>','text/html; charset=utf-8',policy=ARTICLE_CSP)
            return
        if parsed.path == '/api/saved':
            try:
                page=saved_pages.find_url(urllib.parse.parse_qs(parsed.query).get('url',[''])[0])
                self.send(200,{'saved':page})
            except saved_pages.WebError as error:self.send(400,{'error':str(error)})
            except OSError:self.send(503,{'error':'Could not check saved pages.'})
            return
        if parsed.path == '/api/sources':
            info = status()
            sources=[{'id':a['id'],'title':a['title'],'category':a['category'],'ready':a['status']=='ready'} for a in info['archives']]
            saved=saved_pages.stats()
            sources.append({'id':'saved','title':'Saved pages','category':'saved','ready':saved['count']>0})
            self.send(200,{'sources':sources})
            return
        if parsed.path == '/api/status':
            try: self.send(200, status())
            except OSError: self.send(503, {'error': 'Archive drive is unavailable.'})
            return
        if parsed.path == '/api/search':
            params = urllib.parse.parse_qs(parsed.query)
            query = params.get('q', [''])[0].strip(); source = params.get('source', ['all'])[0]
            allowed = {'all', 'wikipedia', 'stackoverflow', 'technical', 'dictionary', 'docs', 'saved'} | {a['id'] for a in MANIFEST}
            try: start = int(params.get('start', ['0'])[0])
            except ValueError: start = -1
            if not 1 <= len(query) <= 200 or source not in allowed or not 0 <= start <= 10000:
                self.send(400, {'error': 'Enter a search of 1–200 characters and choose a listed source.'}); return
            if not SEARCHES.acquire(blocking=False):
                self.send(429, {'error': 'A search is already running. Please try again shortly.'}); return
            try: self.send(200, search(query, source, start))
            except Exception as error:
                __import__('logging').getLogger('i3.search').warning('Search failed: %s',error)
                self.send(503, {'error': 'Search service is temporarily unavailable. Please retry.'})
            finally: SEARCHES.release()
            return
        if parsed.path.startswith('/api/'):
            self.send(404, {'error': 'Not found'}); return
        relative = urllib.parse.unquote(parsed.path).lstrip('/') or 'index.html'
        file = (STATIC / relative).resolve()
        if STATIC.resolve() not in file.parents or not file.is_file():
            self.send(404, {'error': 'Not found'}); return
        self.send(200, file.read_bytes(), mimetypes.guess_type(file.name)[0] or 'application/octet-stream',
                  'no-cache' if file.suffix == '.html' else 'public, max-age=3600')

    def do_POST(self):
        if urllib.parse.urlsplit(self.path).path!='/api/save':
            self.send(404,{'error':'Not found'});return
        origin=self.headers.get('Origin')
        if (self.headers.get('X-i3-Request')!='save' or self.headers.get('Sec-Fetch-Site')=='cross-site'
            or (origin and urllib.parse.urlsplit(origin).netloc!=self.headers.get('Host'))):
            self.send(403,{'error':'Save requests must originate from i3.'});return
        try:
            length=int(self.headers.get('Content-Length','0'))
            if not 1<=length<=4096 or not self.headers.get('Content-Type','').startswith('application/json'):
                raise ValueError('Invalid request')
            data=json.loads(self.rfile.read(length))
            if not isinstance(data,dict):raise ValueError('Invalid request')
            token=data.get('snapshot','')
            if not isinstance(token,str) or not re.fullmatch(r'[a-f0-9]{64}',token):raise ValueError('Invalid page snapshot')
            self.send(200,saved_pages.save(token))
        except (ValueError,saved_pages.WebError) as error:self.send(400,{'error':str(error)})
        except Exception:
            __import__('logging').getLogger('i3.save').exception('Could not save page')
            self.send(503,{'error':'Could not save this page. Please try again.'})

    def log_message(self, fmt, *args):
        if self.command != 'GET' or not self.path.startswith('/api/status'):
            super().log_message(fmt, *args)


if __name__ == '__main__':
    ThreadingHTTPServer(('127.0.0.1', @@port.search@@), Handler).serve_forever()
