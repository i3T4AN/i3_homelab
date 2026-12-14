#!/usr/bin/env python3
"""Private, on-demand cable TV. Plex supplies metadata; files never leave auth gates."""
from contextlib import contextmanager
import base64
import hashlib
import hmac
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import sqlite3
import subprocess
import threading
import time
from http.cookies import SimpleCookie,CookieError
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlsplit,parse_qs
from urllib.request import Request,urlopen
import xml.etree.ElementTree as ET
from schedule import Schedules,public_guide
from catalog import discover

ROOT=Path(__file__).parent
COOKIE='tv_session'
LOG=logging.getLogger('homelab-tv')


class App:
    def __init__(self,cfg):
        self.cfg=cfg;self.state=Path(cfg.get('state','/var/lib/homelab-tv'));self.state.mkdir(parents=True,exist_ok=True)
        self.runtime=Path(cfg.get('runtime','/run/homelab-tv'));self.runtime.mkdir(parents=True,exist_ok=True)
        self.database=str(self.state/'tv.sqlite3');self.lock=threading.RLock();self.viewers={};self.workers={};self.closing=threading.Event()
        with self.db() as db:db.execute('CREATE TABLE IF NOT EXISTS sessions(digest TEXT PRIMARY KEY,expires REAL NOT NULL)')
        self.catalog_lock=threading.RLock();self.refresh_lock=threading.Lock();self.catalog_data=None;self.catalog_updated=None
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS catalog(id INTEGER PRIMARY KEY,updated REAL,data TEXT)')
            row=db.execute('SELECT updated,data FROM catalog WHERE id=1').fetchone()
            if row:self.catalog_updated=row[0];self.catalog_data=json.loads(row[1])
        self.schedule=Schedules(self.database,self.snapshot)
    @contextmanager
    def db(self):
        connection=sqlite3.connect(self.database,timeout=30)
        try:
            with connection:yield connection
        finally:connection.close()
    def plex(self,path):
        if not path.startswith('/library/'):raise ValueError('Invalid Plex path')
        token=self.cfg['plex_token']
        with urlopen(Request('http://127.0.0.1:@@port.plex@@'+path,headers={'X-Plex-Token':token,'X-Plex-Product':'i3 TV'}),timeout=30) as r:return ET.fromstring(r.read())
    def catalog(self):return discover(self.plex,self.cfg.get('media_root','@@path.library@@'))
    def snapshot(self):
        with self.catalog_lock:
            cached=self.catalog_data
        return cached if cached is not None else self.refresh_catalog(only_if_empty=True)
    def refresh_catalog(self,only_if_empty=False):
        with self.refresh_lock:
            if only_if_empty and self.catalog_data is not None:return self.catalog_data
            libraries=self.catalog();updated=time.time()
            with self.db() as db:db.execute('INSERT OR REPLACE INTO catalog VALUES(1,?,?)',(updated,json.dumps(libraries)))
            with self.catalog_lock:self.catalog_data=libraries;self.catalog_updated=updated
            self.schedule.sync(libraries,updated)
            valid={c['id'] for c in libraries}
            with self.lock:
                for key in [k for k,v in self.viewers.items() if v['channel'] not in valid]:self.viewers.pop(key)
                self.reap()
            return libraries
    def guide(self):
        libraries=self.snapshot();now=time.time();self.schedule.sync(libraries,now)
        data=public_guide(self.schedule.get(now),now)
        data['discovery']={'updated':self.catalog_updated,'new_items':self.schedule.pending(libraries,now),'interval':300}
        return data
    def regenerate(self):
        libraries=self.refresh_catalog()
        with self.lock:
            self.schedule.regenerate(libraries,time.time())
            for channel in list(self.workers):self.stop_worker(channel)
            for viewer in self.viewers.values():viewer['last']=time.time()
        return self.guide()
    def discover_loop(self):
        while not self.closing.is_set():
            try:self.refresh_catalog()
            except Exception:LOG.exception('Plex discovery failed; keeping the saved catalog and lineup')
            self.closing.wait(300)
    def login(self,code):
        digest=hashlib.pbkdf2_hmac('sha256',str(code)[:64].encode(),base64.b64decode(self.cfg['pin_salt']),210000).hex()
        if not hmac.compare_digest(digest,self.cfg['pin_hash']):raise PermissionError('Incorrect access code')
        token=secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute('DELETE FROM sessions WHERE expires<?',(time.time(),))
            db.execute('INSERT INTO sessions VALUES(?,?)',(hashlib.sha256(token.encode()).hexdigest(),time.time()+30*86400))
        return token
    def session(self,cookie):
        try:
            c=SimpleCookie();c.load(cookie);token=c[COOKIE].value;digest=hashlib.sha256(token.encode()).hexdigest()
            with self.db() as db:row=db.execute('SELECT expires FROM sessions WHERE digest=?',(digest,)).fetchone()
            return digest if row and row[0]>time.time() else None
        except (KeyError,ValueError,CookieError):return None
    def logout(self,owner):
        with self.lock:
            with self.db() as db:db.execute('DELETE FROM sessions WHERE digest=?',(owner,))
            for key in [k for k,v in self.viewers.items() if v['owner']==owner]:self.viewers.pop(key)
            self.reap()
    def tune(self,owner,channel,viewer=None):
        self.snapshot()
        with self.lock:
            self.schedule.current(channel,time.time())
            if viewer in self.viewers:
                if self.viewers[viewer]['owner']!=owner:raise PermissionError('Viewer belongs to another session')
            elif not isinstance(viewer,str) or not re.fullmatch(r'[A-Za-z0-9_-]{20,80}',viewer):viewer=secrets.token_urlsafe(24)
            self.viewers[viewer]={'owner':owner,'channel':channel,'last':time.time()}
            self.reap();worker=self.ensure(channel)
            return {'viewer':viewer,'stream':'./stream/'+viewer+'/'+worker['generation']+'/index.m3u8','channel':channel}
    def probe(self,file):
        r=subprocess.run(['ffprobe','-v','error','-show_streams','-of','json',file],capture_output=True,text=True,timeout=20,check=True)
        streams=json.loads(r.stdout)['streams'];audio=[s for s in streams if s.get('codec_type')=='audio'];video=any(s.get('codec_type')=='video' and not s.get('disposition',{}).get('attached_pic') for s in streams)
        english=next((i for i,s in enumerate(audio) if s.get('tags',{}).get('language','').lower() in ('eng','en','english')),0)
        return video,english,bool(audio)
    def command(self,program,folder):
        offset=max(0,time.time()-program['start']);remaining=max(.1,program['end']-time.time());video,audio,has_audio=self.probe(program['file'])
        cmd=['ffmpeg','-nostdin','-hide_banner','-loglevel','error','-threads','2','-re','-ss',str(offset),'-i',program['file']]
        if not video:cmd+=['-re','-f','lavfi','-i','color=c=0x17103b:s=1280x720:r=24']
        cmd+=['-map','0:v:0' if video else '1:v:0']
        if has_audio:cmd+=['-map','0:a:'+str(audio),'-c:a','aac','-ac','2','-b:a','160k']
        else:cmd+=['-an']
        cmd+=['-t',str(remaining),'-vf','scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1',
              '-c:v','libx264','-preset','ultrafast','-crf','23','-pix_fmt','yuv420p','-threads','2','-r','24','-g','48','-keyint_min','48','-sc_threshold','0',
              '-f','hls','-hls_time','2','-hls_list_size','4','-hls_delete_threshold','2','-hls_flags','delete_segments+independent_segments+temp_file+program_date_time',
              '-hls_segment_filename',str(folder/'seg%06d.ts'),str(folder/'index.m3u8')]
        return cmd
    def stop_worker(self,channel):
        worker=self.workers.pop(channel,None)
        if not worker:return
        process=worker['process']
        if process.poll() is None:
            process.terminate()
            try:process.wait(timeout=3)
            except subprocess.TimeoutExpired:process.kill();process.wait(timeout=3)
        worker['log'].close();shutil.rmtree(worker['folder'],ignore_errors=True)
    def ensure(self,channel):
        _,program=self.schedule.current(channel,time.time());worker=self.workers.get(channel)
        if worker and worker['program']==program['id'] and worker['process'].poll() is None:return worker
        self.stop_worker(channel)
        folder=self.runtime/secrets.token_hex(12);folder.mkdir(mode=0o700)
        try:
            cmd=self.command(program,folder);log=(folder/'ffmpeg.log').open('w')
            process=subprocess.Popen(cmd,stdout=subprocess.DEVNULL,stderr=log)
        except Exception:
            shutil.rmtree(folder,ignore_errors=True);raise
        worker={'program':program['id'],'folder':folder,'generation':folder.name,'process':process,'log':log,'started':time.time()}
        self.workers[channel]=worker;return worker
    def reap(self):
        now=time.time()
        for key in [k for k,v in self.viewers.items() if now-v['last']>25]:self.viewers.pop(key)
        active={v['channel'] for v in self.viewers.values()}
        for channel in list(self.workers):
            if channel not in active:self.stop_worker(channel)
    def stream(self,owner,viewer,generation,name):
        if not re.fullmatch(r'index\.m3u8|seg\d{6}\.ts',name):raise ValueError('Unknown stream file')
        with self.lock:
            v=self.viewers.get(viewer)
            if not v or v['owner']!=owner:raise PermissionError('Viewer expired; tune again')
            v['last']=time.time();worker=self.ensure(v['channel'])
            if worker['generation']!=generation:return None
            path=worker['folder']/name
        if not path.exists():return b''
        return path.read_bytes()
    def publish_counts(self):
        # Runtime only. No owner, viewer tokens, playback paths or titles.
        counts={}
        for entry in self.viewers.values():
            k=entry['channel']
            counts[k]=counts.get(k,0)+1
        tmp=self.runtime/'viewer-counts.next'
        tmp.write_text(json.dumps(dict(stamp=time.time(),counts=counts)))
        tmp.replace(self.runtime/'viewer-counts.json')

    def watch(self):
        published=0
        while not self.closing.wait(1):
            with self.lock:
                self.reap()
                if time.monotonic()-published>=10:
                    published=time.monotonic()
                    try:self.publish_counts()
                    except OSError:LOG.exception('Viewer count unavailable')
                for channel in list(self.workers):
                    try:
                        w=self.workers[channel]
                        if w['process'].poll() is not None and time.time()-w['started']<8:continue
                        self.ensure(channel)
                    except Exception:LOG.exception('Channel unavailable: %s',channel)
    def close(self):
        self.closing.set()
        with self.lock:
            for channel in list(self.workers):self.stop_worker(channel)


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    @property
    def app(self):return self.server.app
    def respond(self,status,data,mime='application/json',cookie=None):
        if mime=='application/json':data=json.dumps(data).encode()
        self.send_response(status);self.send_header('Content-Type',mime);self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','no-store' if mime!='application/javascript' else 'public, max-age=3600');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','same-origin')
        if cookie:self.send_header('Set-Cookie',cookie)
        self.end_headers()
        try:self.wfile.write(data)
        except (BrokenPipeError,ConnectionResetError):pass
    def session(self):
        if self.headers.get('X-Command-Session'):
            import launcher_auth
            return launcher_auth.verify(self.headers,'tv')
        return self.app.session(self.headers.get('Cookie',''))
    def owner(self):
        owner=self.session()
        if not owner:raise PermissionError('Enter your access code')
        return owner
    def do_GET(self):
        try:
            path=urlsplit(self.path).path
            static={'/':'index.html','/app.js':'app.js','/style.css':'style.css','/hls.min.js':'hls.min.js','/manifest.webmanifest':'manifest.webmanifest','/icon.svg':'icon.svg'}
            if path in static:
                p=ROOT/'static'/static[path];return self.respond(200,p.read_bytes(),mimetypes.guess_type(p)[0] or 'application/octet-stream')
            if path=='/api/session':return self.respond(200,{'authenticated':bool(self.session())})
            owner=self.owner()
            if path=='/api/guide':return self.respond(200,self.app.guide())
            if path.startswith('/stream/'):
                parts=path.split('/')
                if len(parts)!=5:raise ValueError('Invalid stream path')
                data=self.app.stream(owner,*parts[2:])
                if data is None:return self.respond(409,{'error':'Program changed; tune again'})
                if not data:return self.respond(425,{'error':'Tuning channel'})
                return self.respond(200,data,'application/vnd.apple.mpegurl' if path.endswith('.m3u8') else 'video/mp2t')
            return self.respond(404,{'error':'Not found'})
        except PermissionError as e:self.respond(401,{'error':str(e)})
        except ValueError as e:self.respond(400,{'error':str(e)})
        except FileNotFoundError:self.respond(404,{'error':'Not found'})
        except Exception:LOG.exception('Request failed');self.respond(503,{'error':'Channel unavailable; try tuning again'})
    def do_POST(self):
        try:
            if self.headers.get('Origin')!='https://'+self.headers.get('Host','') or self.headers.get('Host','').split(':')[0] not in self.app.cfg.get('allowed_hosts',['@@address.media@@','127.0.0.1','localhost']):raise PermissionError('Open TV directly')
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=4096 or self.headers.get('Content-Type','').split(';')[0]!='application/json':raise ValueError('JSON required')
            data=json.loads(self.rfile.read(size));path=urlsplit(self.path).path
            if not isinstance(data,dict):raise ValueError('Invalid request')
            if path=='/api/login':
                token=self.app.login(data.get('code',''));return self.respond(200,{'ok':True},cookie=COOKIE+'='+token+'; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=2592000')
            owner=self.owner()
            if path=='/api/logout':self.app.logout(owner);return self.respond(200,{'ok':True},cookie=COOKIE+'=; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=0')
            if path=='/api/regenerate':return self.respond(200,self.app.regenerate())
            if path=='/api/tune':return self.respond(200,self.app.tune(owner,str(data.get('channel','')),data.get('viewer')))
            if path=='/api/leave':
                with self.app.lock:
                    viewer=self.app.viewers.get(data.get('viewer'))
                    if viewer and viewer['owner']==owner:self.app.viewers.pop(data['viewer']);self.app.reap()
                return self.respond(200,{'ok':True})
            return self.respond(404,{'error':'Not found'})
        except PermissionError as e:self.respond(401,{'error':str(e)})
        except (ValueError,TypeError) as e:self.respond(400,{'error':str(e)})
        except Exception:LOG.exception('Request failed');self.respond(503,{'error':'Unable to tune right now'})


def main():
    logging.basicConfig(level=logging.INFO)
    app=App(json.loads(Path(os.environ.get('TV_CONFIG','/etc/homelab-tv.json')).read_text()))
    http=ThreadingHTTPServer(('127.0.0.1',@@port.tv@@),Handler);http.app=app;http.daemon_threads=True
    threading.Thread(target=app.watch,daemon=True).start()
    threading.Thread(target=app.discover_loop,daemon=True).start()
    def shutdown(*_):threading.Thread(target=http.shutdown,daemon=True).start()
    signal.signal(signal.SIGTERM,shutdown);signal.signal(signal.SIGINT,shutdown)
    try:http.serve_forever()
    finally:app.close();http.server_close()


if __name__=='__main__':main()
