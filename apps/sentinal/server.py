"""Sentinal. Collect only authenticated agent summaries. Serve UI through CT@@container.media@@."""
import base64
import collections
from contextlib import closing
import hashlib
import hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import secrets
import sqlite3
import ssl
import time
from urllib.parse import urlsplit, parse_qs

ROOT = Path(__file__).resolve().parent
DB = '/var/lib/sentinal/history.db'
NAMES = dict(mac='Mac control', linux='Linux workstation', workstation='Workstation', pi='Raspberry Pi',
             proxmox='Proxmox', media='Media · CT@@container.media@@', gateway='Gateway · CT@@container.gateway@@',
             backup='Backups · CT@@container.backup@@', sentinal='Sentinal · CT@@container.sentinal@@', lapi='LAPI · CT@@container.lapi@@')
OFFLINE = 210


def initialize():
    with closing(sqlite3.connect(DB)) as db:
        db.executescript('''
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS agents(id TEXT PRIMARY KEY, seen INTEGER, payload TEXT);
        CREATE TABLE IF NOT EXISTS events(ts INTEGER, device TEXT, kind TEXT, info TEXT);
        CREATE INDEX IF NOT EXISTS times ON events(ts);
        CREATE TABLE IF NOT EXISTS polls(hour INTEGER, device TEXT, n INTEGER, PRIMARY KEY(hour,device));
        CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, expires INTEGER);
        ''')


def report_record(ident, data):
    if not isinstance(data,dict) or not all(isinstance(data.get(k),t) for k,t in
            [('checks',dict),('issues',list),('events',list)]):
        raise ValueError
    if len(data['events'])>300 or not all(type(v)==bool for v in data['checks'].values()):
        raise ValueError
    record = {k:data[k] for k in ('boot','checks','files','issues') if k in data}
    if ident in ('gateway','pi') and 'tail' in data:
        record['tail'] = data['tail']
    if ident=='pi' and 'dns' in data:
        record['dns'] = data['dns']
    return record


def detect_changes(previous, record, add):
    if 'boot' in previous and 'boot' in record and record['boot']!=previous['boot']:
        add('restart','System restarted')
    for key,good in record['checks'].items():
        if previous.get('checks',{}).get(key,True)!=good:
            add('recovery' if good else 'service',key+(' active' if good else ' inactive'))
    for issue in record['issues']:
        if issue not in previous.get('issues',[]):
            add('collection',issue)
    if 'files' in previous:
        files = record.setdefault('files',previous['files'])
        for path in set(files)|set(previous['files']):
            if files.get(path)!=previous['files'].get(path):
                add('change',path)
    if 'tail' in record and 'tail' in previous:
        def peers(r):
            return {addr:name for name,addr,online in r['tail']['peers']}
        before,after=peers(previous),peers(record)
        for addr in after.keys()-before.keys():
            add('peer','Peer appeared · '+after[addr]+' · '+addr)
        for addr in before.keys()-after.keys():
            add('peer','Peer disappeared · '+before[addr]+' · '+addr)


def ingest(ident, data, now):
    record = report_record(ident, data)
    with closing(sqlite3.connect(DB,timeout=10)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT seen,payload FROM agents WHERE id=?',(ident,)).fetchone()
        previous = json.loads(row[1]) if row else {}
        def add(kind, info, ts=now):
            db.execute('INSERT INTO events VALUES(?,?,?,?)',(ts,ident,kind,str(info)[:180]))
        if not row:
            add('agent','First check-in')
        elif now-row[0]>OFFLINE:
            add('gap',f'Check-in resumed after {(now-row[0])//60} minutes')
        detect_changes(previous, record, add)
        for ts,kind,info in data['events']:
            if kind not in ('monitor','login','failure') or type(ts)!=int or not now-7200<ts<now+120:
                continue
            if kind == 'monitor':
                db.execute('INSERT INTO polls VALUES(?,?,1) ON CONFLICT(hour,device) DO UPDATE SET n=n+1',
                           (ts//3600*3600,ident))
            else:
                add(kind,info,ts)
        db.execute('INSERT OR REPLACE INTO agents VALUES(?,?,?)',(ident,now,json.dumps(record)))
        db.execute('DELETE FROM events WHERE ts<?',(now-30*86400,))
        db.execute('DELETE FROM polls WHERE hour<?',(now-31*86400,))
        db.execute('DELETE FROM sessions WHERE expires<?',(now,))
        db.execute('DELETE FROM events WHERE rowid <= (SELECT rowid FROM events ORDER BY rowid DESC LIMIT 1 OFFSET 100000)')


def report(days, now):
    start = now-days*86400
    with closing(sqlite3.connect(DB)) as db:
        latest = {k:(ts,json.loads(p)) for k,ts,p in db.execute('SELECT * FROM agents')}
        counts = collections.defaultdict(dict)
        for ident,kind,total in db.execute('SELECT device,kind,count(*) FROM events WHERE ts>=? GROUP BY device,kind',(start,)):
            counts[ident][kind]=total
        for ident,total in db.execute('SELECT device,sum(n) FROM polls WHERE hour>=? GROUP BY device',(start,)):
            counts[ident]['monitor']=total
        events = db.execute("SELECT * FROM events WHERE ts>=? ORDER BY ts DESC,rowid DESC LIMIT 100",(start,)).fetchall()
        review = db.execute("SELECT * FROM events WHERE ts>=? AND kind NOT IN ('login','agent') ORDER BY ts DESC LIMIT 60",(start,)).fetchall()
        trend = [0]*days*24
        for hour,n in db.execute("SELECT (? - ts)/3600,count(*) FROM events WHERE ts>=? AND kind='failure' GROUP BY 1",(now,start)):
            trend[max(0,len(trend)-1-hour)]=n
    result=[]
    for ident,name in NAMES.items():
        ts,data=latest.get(ident,(0,{}))
        issues=list(data.get('issues',[]))
        issues.extend(k+' inactive' for k,v in data.get('checks',{}).items() if not v)
        if data.get('tail',{}).get('state','Running')!='Running':
            issues.append('Tailscale disconnected')
        result.append(dict(id=ident,name=name,seen=ts,online=now-ts<=OFFLINE,checks=data.get('checks',{}),
                           issues=issues,watched=len(data.get('files',{})),counts=counts[ident],
                           dns=data.get('dns'),tail=data.get('tail')))
    return dict(devices=result,events=events,review=review,trend=trend,now=now,days=days)


def health_summary(now):
    """Minimal current dashboard flags; no history, accounts, paths, or queries."""
    with closing(sqlite3.connect(DB,timeout=2)) as db:
        latest={ident:(seen,checks,issues,tail) for ident,seen,checks,issues,tail in db.execute(
            "SELECT id,seen,json_extract(payload,'$.checks'),json_extract(payload,'$.issues'),"
            "json_extract(payload,'$.tail.state') FROM agents")}
    devices=[]
    for ident,name in NAMES.items():
        seen,checks,issues,tail=latest.get(ident,(0,None,None,None))
        flags=list(json.loads(issues or '[]'))
        flags.extend(k+' inactive' for k,v in json.loads(checks or '{}').items() if not v)
        if tail not in (None,'Running'):
            flags.append('Tailscale disconnected')
        devices.append(dict(id=ident,name=name,online=now-seen<=OFFLINE,issues=flags))
    return dict(devices=devices)


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def reply(self,status,data=None,mime='application/json',cookie=None):
        body=data if isinstance(data,bytes) else json.dumps(data).encode() if data is not None else b''
        self.send_response(status)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Security-Policy',"default-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'")
        if cookie:
            self.send_header('Set-Cookie','sentinal_session='+cookie+'; Path=/sentinal/; SameSite=Strict; HttpOnly; Secure; Max-Age=2592000')
        elif cookie=='':
            self.send_header('Set-Cookie','sentinal_session=; Path=/sentinal/; Max-Age=0; HttpOnly; Secure; SameSite=Strict')
        self.end_headers()
        if body:self.wfile.write(body)

    def frontend(self):
        return self.client_address[0]=='@@address.media@@' and self.headers.get('Host') in ('@@address.media@@','@@address.media@@:443')

    def session(self):
        cookies=SimpleCookie(self.headers.get('Cookie',''))
        return hashlib.sha256((cookies['sentinal_session'].value if 'sentinal_session' in cookies else '').encode()).hexdigest()

    def do_GET(self):
        if not self.frontend():return self.reply(403)
        url=urlsplit(self.path)
        if url.path in ('/','/index.html','/style.css','/app.js','/manifest.webmanifest','/icon.svg'):
            p=ROOT/'static'/(url.path[1:] or 'index.html')
            return self.reply(200,p.read_bytes(),mimetypes.guess_type(p.name)[0])
        if url.path not in ('/api/report','/api/health'):return self.reply(404)
        if self.headers.get('X-Command-Session'):
            import launcher_auth
            if not launcher_auth.verify(self.headers,'sentinal'):return self.reply(401)
        else:
            with closing(sqlite3.connect(DB)) as db:
                if not db.execute('SELECT 1 FROM sessions WHERE id=? AND expires>?',(self.session(),time.time())).fetchone():
                    return self.reply(401)
        if url.path=='/api/health':return self.reply(200,health_summary(int(time.time())))
        days=parse_qs(url.query).get('days',['1'])[0]
        if days not in ('1','7','30'):return self.reply(400)
        self.reply(200,report(int(days),int(time.time())))

    def do_POST(self):
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=98304:return self.reply(413)
            now=int(time.time())
            if self.path.startswith('/ingest/'):
                ident=self.path[8:]
                if ident not in NAMES or not hmac.compare_digest(self.headers.get('Authorization',''),'Bearer '+CFG['agents'][ident]):
                    return self.reply(403)
                ingest(ident,json.loads(self.rfile.read(size)),now)
                return self.reply(204)
            if not self.frontend() or self.headers.get('Origin')!='https://@@address.media@@':return self.reply(403)
            data=json.loads(self.rfile.read(size))
            with closing(sqlite3.connect(DB)) as db, db:
                if self.path=='/api/logout':
                    db.execute('DELETE FROM sessions WHERE id=?',(self.session(),))
                    return self.reply(204,cookie='')
                if self.path!='/api/login':return self.reply(404)
                digest=hashlib.pbkdf2_hmac('sha256',str(data.get('code',''))[:64].encode(),base64.b64decode(CFG['pin_salt']),210000)
                if not hmac.compare_digest(digest.hex(),CFG['pin_hash']):return self.reply(401)
                token=secrets.token_urlsafe(32)
                db.execute('INSERT INTO sessions VALUES(?,?)',(hashlib.sha256(token.encode()).hexdigest(),now+2592000))
                db.commit()
                self.reply(204,cookie=token)
        except (ValueError,TypeError,KeyError,AttributeError):
            self.reply(400)


if __name__=='__main__':
    CFG=json.loads((ROOT/'server.json').read_text())
    initialize()
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(ROOT/'server.crt',ROOT/'server.key')
    http=ThreadingHTTPServer(('0.0.0.0',@@port.sentinal@@),Handler)
    http.socket=ctx.wrap_socket(http.socket,server_side=True,do_handshake_on_connect=False)
    http.serve_forever()
