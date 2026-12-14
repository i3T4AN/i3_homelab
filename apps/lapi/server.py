"""Private LAPI JSON interface. API keys are random and stored only as hashes."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import base64
from http.client import HTTPSConnection
import hmac
import threading
import hashlib
import json
import mimetypes
import re
import secrets
import sqlite3
import ssl
import sys
import time

from terminal import Terminal, FIELDS, device_id
from operations import OPS, VERSION, canonical, perform, lab_block
from archive_search import search as archive_search

DB='/var/lib/lapi/state.db'
AUTOMATION_OPS=('list','catalog','history','preview','save','run','delete','toggle','jobs','pause','resume','stop','send','webhook')
ROOT=Path(__file__).resolve().parent
TERMINAL_ASSETS=('xterm.js','xterm-fit.js','xterm.css','XTERM-LICENSE')
FILES={**{name:'static/'+name for name in TERMINAL_ASSETS},'shell.js':'static/shell.js','':'static/index.html','style.css':'static/style.css','app.js':'static/app.js',
       'server.crt':'server.crt','client.py':'client.py','SKILL.md':'skill/lapi/SKILL.md','mcp.json':'mcp.json'}


@contextmanager
def database():
    db=sqlite3.connect(DB,timeout=3)
    db.row_factory=sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def init():
    with database() as db:
        db.executescript('''
          CREATE TABLE IF NOT EXISTS clients(id INTEGER PRIMARY KEY AUTOINCREMENT,
              name TEXT UNIQUE,role TEXT,digest TEXT UNIQUE,created INTEGER);
          CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,ts INTEGER,client TEXT,
              target TEXT,op TEXT,status INTEGER,elapsed_ms INTEGER);
        ''')


def issue(role,name):
    if name=='console' or role not in ('read','operator','shell','automation','runner') or not re.fullmatch('[a-zA-Z0-9_-]{1,32}',name):
        raise ValueError('Invalid role or name')
    token=secrets.token_urlsafe(36)
    with database() as db:
        db.execute('INSERT INTO clients(name,role,digest,created) VALUES(?,?,?,?)',
                   (name,role,hashlib.sha256(token.encode()).hexdigest(),int(time.time())))
    return token


LOGIN=threading.Lock()
SESSIONS={}
TERMINALS={}
ATTEMPTS=[]


def end_session(token):
    with LOGIN:
        SESSIONS.pop(token,None)
        terminal=TERMINALS.pop(token,None)
    if terminal:
        terminal.request('logout',{})


def expire_sessions():
    while True:
        time.sleep(30)
        with LOGIN:
            expired=[k for k,v in SESSIONS.items() if v<=time.monotonic()]
        for k in expired:
            try:
                end_session(k)
            except Exception:
                # Local access is revoked. Command Center also prunes idle PTYs.
                pass


def login(code,terminal=False):
    now=time.monotonic()
    with LOGIN:
        ATTEMPTS[:]=[t for t in ATTEMPTS if now-t<30]
        if len(ATTEMPTS)>=10 or not re.fullmatch('[0-9]{6}',code):
            raise PermissionError()
        cfg=json.loads(Path('/etc/lapi/login.json').read_text())
        digest=hashlib.pbkdf2_hmac('sha256',code.encode(),base64.b64decode(cfg['pin_salt']),210000)
        if not hmac.compare_digest(digest.hex(),cfg['pin_hash']):
            ATTEMPTS.append(now)
            raise PermissionError()
    return start_session(Terminal(code) if terminal else None)


def start_session(channel,owner=None,lifetime=43200):
    now=time.monotonic()
    with LOGIN:
        token=secrets.token_urlsafe(36)
        if channel:
            channel.owner=owner
            TERMINALS[token]=channel
        SESSIONS[token]=now+(3600 if channel else lifetime)
        return token


def authenticate(value):
    if not value.startswith('Bearer '):
        return None
    with LOGIN:
        if SESSIONS.get(value[7:],0)>time.monotonic():
            channel=TERMINALS.get(value[7:])
            if channel:
                if channel.owner:
                    with database() as db:
                        row=db.execute("SELECT name FROM clients WHERE id=? AND role='shell'",(channel.owner,)).fetchone()
                    if not row:
                        return None
                    return dict(id=channel.owner,name=row['name'],role='terminal',channel=channel)
                return dict(id=0,name='terminal',role='terminal',channel=channel)
            return dict(id=0,name='console',role='admin')
    with database() as db:
        return db.execute('SELECT id,name,role FROM clients WHERE digest=? AND role!="admin"',
                          (hashlib.sha256(value[7:].encode()).hexdigest(),)).fetchone()


def admin(client,op,data):
    if client['role']!='admin':
        raise PermissionError()
    if op=='issue':
        if data.get('role') not in ('read','operator','automation'):
            raise ValueError('Select read, operator or automation')
        return {'token':issue(data['role'],data['name'])}
    with database() as db:
        if op=='clients':
            return [dict(row) for row in db.execute('SELECT id,name,role,created FROM clients WHERE role!="admin"')]
        if op=='audit':
            return [dict(row) for row in db.execute('SELECT * FROM audit ORDER BY id DESC LIMIT 60')]
        if op=='revoke' and data.get('confirm') is True and data['id']!=client['id']:
            cur=db.execute("DELETE FROM clients WHERE id=? AND role!='admin'",(int(data['id']),))
            db.commit()
            with LOGIN:
                active=[k for k,v in TERMINALS.items() if v.owner==int(data['id'])]
            for token in active:
                end_session(token)
            return {'revoked':bool(cur.rowcount)}
    raise ValueError('Invalid request')


DIAGNOSTICS = ('hostname','uptime','disk','kernel','clock')


def device_command(target, command, role, confirm):
    if role not in ('runner','operator','admin') or confirm is not True:
        raise PermissionError()
    if command not in DIAGNOSTICS:
        raise ValueError()
    device = device_id(target)
    channel = Terminal(None)
    try:
        return channel.request('terminal/diagnostic', {'device':device,'command':command})
    finally:
        channel.request('logout',{})


def automation(data, role):
    if role not in ('automation','admin'):
        raise PermissionError()
    if data.get('op') not in AUTOMATION_OPS:
        raise ValueError()
    if data['op'] in ('save','run','delete','toggle','pause','resume','stop','send','webhook') and data.get('confirm') is not True:
        raise ValueError()
    ctx=ssl.create_default_context(cafile=str(ROOT/'server.crt'))
    conn=HTTPSConnection('@@address.media@@',context=ctx,timeout=10)
    try:
        key=Path('/etc/lapi/i3mation').read_text().strip()
        conn.request('POST','/_i3mation',json.dumps(data),{'Authorization':'Bearer '+key,
                                                         'Content-Type':'application/json'})
        response=conn.getresponse()
        result=json.load(response)
        if response.status==400:
            raise InvalidAutomation(result['error'])
        if response.status!=200:
            raise RuntimeError()
        return result
    finally:
        conn.close()


class InvalidAutomation(ValueError):
    pass


def audit(client,target,op,status,start):
    with database() as db:
        db.execute('INSERT INTO audit(ts,client,target,op,status,elapsed_ms) VALUES(?,?,?,?,?,?)',
                   (int(time.time()),client,target,op,status,int((time.monotonic()-start)*1000)))
        db.execute('DELETE FROM audit WHERE id <= (SELECT max(id)-5000 FROM audit)')


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def reply(self,status,data,mime='application/json',*,embedded=False):
        body=data if isinstance(data,bytes) else json.dumps(data,separators=(',',':')).encode()
        self.send_response(status)
        self.send_header('Content-Type',mime)
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        ancestors="https://@@address.media@@" if embedded else "'none'"
        self.send_header('Content-Security-Policy',f"default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors {ancestors}; base-uri 'none'; form-action 'none'")
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        key=self.path[1:]
        if key=='embedded':
            return self.reply(200,(ROOT/FILES['']).read_bytes(),'text/html',embedded=True)
        if key=='v1':
            return self.reply(200,{'version':VERSION,'operations':OPS,'terminal':dict(FIELDS,connect=[]),'automation':AUTOMATION_OPS,'diagnostics':DIAGNOSTICS})
        if key not in FILES:
            return self.reply(404,{'error':'Not found'})
        p=ROOT/FILES[key]
        self.reply(200,p.read_bytes(),mimetypes.guess_type(str(p))[0] or 'text/plain')

    def read_object(self, limit):
        size = int(self.headers.get('Content-Length','0'))
        if not 0 < size <= limit or self.headers.get_content_type() != 'application/json':
            raise ValueError()
        data = json.loads(self.rfile.read(size))
        if not isinstance(data, dict):
            raise ValueError()
        return data

    def session_request(self):
        start=time.monotonic()
        try:
            data = self.read_object(256)
            if self.path=='/v1/launch':
                ticket=data['ticket']
                if not isinstance(ticket,str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}',ticket):
                    raise PermissionError()
                channel=Terminal(None,ticket)
                payload={'result':{'console':start_session(None,lifetime=3600),
                                   'terminal':start_session(channel)}}
            elif self.path=='/v1/login':
                payload={'result':login(data['code'],data.get('terminal') is True)}
            else:
                end_session(self.headers.get('Authorization','')[7:])
                payload={'result':True}
            status=200
        except (ValueError,TypeError,KeyError,PermissionError):
            status,payload=401,{'error':'Check your code or wait 30 seconds after repeated attempts.'}
        except Exception:
            status,payload=503,{'error':'Session service unavailable'}
        audit('console','session',self.path.split('/')[-1],status,start)
        return self.reply(status,payload)

    def do_POST(self):
        if self.path in ('/v1/login','/v1/logout','/v1/launch'):
            return self.session_request()
        if self.path not in ('/v1/run','/v1/access','/v1/terminal','/v1/automation'):
            return self.reply(404,{'error':'Not found'})
        start=time.monotonic()
        client=authenticate(self.headers.get('Authorization',''))
        op=target='-'
        try:
            if not client:
                raise PermissionError()
            data = self.read_object(32768 if self.path=='/v1/automation' else 4096)
            action=data.get('op','')
            if self.path=='/v1/automation':
                target='i3mation'
                op=action if action in AUTOMATION_OPS else '-'
                result=automation(data,client['role'])
            elif client['role']=='automation':
                raise PermissionError()
            elif client['role']=='shell':
                if self.path!='/v1/terminal' or data!={'op':'connect'}:
                    raise PermissionError()
                op,target='connect','terminal'
                result=start_session(Terminal(None),client['id'])
            elif self.path=='/v1/terminal':
                if client['role']!='terminal':
                    raise PermissionError()
                if action not in FIELDS:
                    raise ValueError()
                op=data.pop('op')
                target='terminal'
                if op=='open':
                    name=canonical(data['target'])
                    if not re.fullmatch('[a-z0-9-]{1,32}',name):
                        raise ValueError()
                    target=name
                result=client['channel'].run(op,data)
            elif client['role']=='terminal':
                raise PermissionError()
            elif self.path=='/v1/access':
                if action not in ('audit','clients','issue','revoke'):
                    raise ValueError()
                op=action
                target='access'
                if op=='issue':target=str(data.get('name',''))[:32]
                if op=='revoke':target=str(int(data['id']))
                result=admin(client,op,data)
            elif self.path=='/v1/run' and action=='lab_block':
                if set(data)!={'op','target','params','confirm'}:
                    raise ValueError()
                op,target='lab_block','i3mation'
                result=lab_block(data['target'],data['params'],data['confirm'],client['role'])
            elif self.path=='/v1/run' and action=='search':
                if client['role'] not in ('read','runner','operator','admin'):
                    raise PermissionError()
                if set(data)-{'op','target','query','source','start'} or canonical(data.get('target','i3'))!='i3':
                    raise ValueError()
                op,target='search','i3'
                result=archive_search(data['query'],data.get('source','all'),data.get('start',0))
            elif action=='diagnostic':
                if set(data) != {'op','target','command','confirm'} or data['command'] not in DIAGNOSTICS:
                    raise ValueError()
                target=canonical(data['target'])
                if not re.fullmatch('[a-z0-9-]{1,32}',target):
                    raise ValueError()
                op='diagnostic-'+data['command']
                result=device_command(target,data['command'],client['role'],data['confirm'])
            else:
                if action not in OPS or set(data)-{'op','target','confirm'}:
                    raise ValueError()
                op=action
                name=canonical(data.get('target','lab'))
                if not re.fullmatch('[a-z0-9-]{1,32}',name):
                    raise ValueError()
                target=name
                result=perform(target,op,client['role'],data.get('confirm'))
            status,payload=200,dict(result=result,role=client['role'])
        except PermissionError:
            status,payload=(403 if client else 401),{'error':'Access denied'}
        except InvalidAutomation as exc:
            status,payload=400,{'error':str(exc)}
        except (KeyError,TypeError,AttributeError,ValueError,sqlite3.IntegrityError):
            status,payload=400,{'error':'Invalid request, duplicate client, or missing confirmation'}
        except Exception:
            status,payload=503,{'error':'Source unavailable. Check the service before retrying.'}
        if status!=200 or self.path!='/v1/terminal' or op in ('connect','open','close','list'):
            audit(client['name'] if client else 'anonymous',target,op,status,start)
        self.reply(status,payload)


class PrivateServer(ThreadingHTTPServer):
    def verify_request(self,request,address):
        return address[0]=='@@address.media@@'

    def get_request(self):
        sock,addr=super().get_request()
        sock.settimeout(8)
        return sock,addr


if __name__=='__main__':
    init()
    if len(sys.argv)==4 and sys.argv[1]=='issue':
        print(issue(sys.argv[2],sys.argv[3]))
    else:
        http=PrivateServer(('@@address.lapi@@',@@port.lapi@@),Handler)
        ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain('/etc/lapi/server.crt','/etc/lapi/server.key')
        http.socket=ctx.wrap_socket(http.socket,server_side=True,do_handshake_on_connect=False)
        threading.Thread(target=expire_sessions,daemon=True).start()
        http.serve_forever()
