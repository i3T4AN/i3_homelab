#!/usr/bin/python3
"""Private homelab dashboard with background collection and confirmed controls."""
import base64
import concurrent.futures
import hashlib
import hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import mimetypes
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import threading
import time
from urllib.parse import urlsplit, parse_qs
from terminal_bridge import TerminalManager
from storage import label_drive, summarize

STATIC=Path(__file__).with_name('static')
COOKIE='homelab_session'
RELAY_HASH=Path('/etc/command-center-lapi.sha256')

def interval_cpu(previous,current):
    """Linux aggregate busy time between successful snapshots of one boot."""
    a=previous.get('cpu_ticks');b=current.get('cpu_ticks')
    elapsed=current.get('uptime',0)-previous.get('uptime',0)
    if (not a or not b or len(a)!=8 or len(b)!=8 or elapsed<1
            or not current.get('boot_id') or previous.get('boot_id')!=current['boot_id']):
        return None
    delta=[y-x for x,y in zip(a,b)]
    if any(x<0 for x in delta) or sum(delta)<=0:return None
    return round(100*(1-(delta[3]+delta[4])/sum(delta)),1)

class App:
    def __init__(self,config):
        self.launch_tickets={}
        self.config=config; self.lock=threading.RLock();self.devices={};self.confirmations={};self.stopping=threading.Event();self.collecting=threading.Lock()
        self.db=sqlite3.connect(config['database'],check_same_thread=False)
        self.db.execute('CREATE TABLE IF NOT EXISTS devices (id TEXT PRIMARY KEY, data TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS drives (device TEXT, id TEXT, data TEXT, seen REAL, PRIMARY KEY(device,id))')
        self.db.execute('CREATE TABLE IF NOT EXISTS actions (id INTEGER PRIMARY KEY, timestamp REAL, device TEXT, label TEXT, action TEXT, status TEXT, detail TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS revoked_sessions (digest TEXT PRIMARY KEY, expires REAL NOT NULL)')
        self.db.execute('DELETE FROM revoked_sessions WHERE expires < ?', (time.time(),))
        self.revoked_sessions={row[0] for row in self.db.execute('SELECT digest FROM revoked_sessions')}
        self.terminals=TerminalManager(config)
        for ident,data in self.db.execute('SELECT id,data FROM devices'):self.devices[ident]=json.loads(data)
        self.db.commit()

    def ssh(self,device,command,timeout=35):
        args=['ssh','-T','-i',self.config['ssh_key'],'-o','IdentitiesOnly=yes','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile='+self.config['known_hosts'],'-o','ConnectTimeout=5','-o','ServerAliveInterval=5','-o','ServerAliveCountMax=2',device['ssh_user']+'@'+device['ip'],command]
        p=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
        try: data=json.loads(p.stdout)
        except ValueError: raise RuntimeError('Device unreachable or monitoring login failed.')
        if p.returncode or data.get('error'):raise RuntimeError(data.get('error','Device command failed.'))
        return data

    def probe(self,d):
        now=time.time();start=time.monotonic();result={**d,'checked_at':now,'online':False}
        try:
            if d.get('ssh_user'):
                data=self.ssh(d,'snapshot');result.update(data);result['online']=True
            else:
                for port in d.get('ports',[80,443]):
                    try:
                        with socket.create_connection((d['ip'],port),timeout=2):pass
                        result['online']=True;break
                    except OSError:pass
                if not result['online']:raise RuntimeError('Device did not respond to its management ports.')
                result.update(drives=[],services=[],rebootable=False)
            result['latency_ms']=round((time.monotonic()-start)*1000)
            result['last_seen']=now;result['error']=None
        except Exception as e:
            with self.lock:old=self.devices.get(d['id'],{})
            result={**old,**d,'online':False,'checked_at':now,'error':str(e)[:180]}
        return result

    def save_device(self,d):
        now=time.time();ident=d['id']
        with self.lock:
            previous=self.devices.get(ident,{})
            if d.get('online') and 'cpu_ticks' in d:
                d['cpu']=interval_cpu(previous,d)
            def event(label,detail,status='observed'):
                self.db.execute('INSERT INTO actions(timestamp,device,label,action,status,detail) VALUES(?,?,?,?,?,?)',(now,ident,d['name'],label,status,detail))
            if previous.get('checked_at') and bool(previous.get('online'))!=bool(d.get('online')):
                event('Device back online' if d.get('online') else 'Device went offline','Monitoring reached the device again.' if d.get('online') else 'Monitoring could not reach the device.','observed' if d.get('online') else 'attention')
            if d.get('online'):
                current={str(x['id']) for x in d.get('drives',[])}
                for old_drive in previous.get('drives',[]):
                    before=old_drive.get('present',True);after=str(old_drive['id']) in current
                    if before!=after:
                        labeled=label_drive(old_drive,self.config.get('drive_roles'))
                        event('Drive connected' if after else 'Drive disconnected',labeled['label'],'observed' if after or labeled['offsite'] else 'attention')
                for drive in d.get('drives',[]):
                    self.db.execute('INSERT OR REPLACE INTO drives VALUES(?,?,?,?)',(ident,str(drive['id']),json.dumps(drive),now))
                d['drives']=[{**json.loads(data),'present':driveid in current,'last_seen':seen} for driveid,data,seen in self.db.execute('SELECT id,data,seen FROM drives WHERE device=?',(ident,))]
            self.devices[ident]=d
            self.db.execute('INSERT OR REPLACE INTO devices VALUES(?,?)',(ident,json.dumps(d)))
            self.db.commit()

    def collect(self):
        if not self.collecting.acquire(blocking=False):return
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                for d in pool.map(self.probe,self.config['devices']):
                    self.save_device(d)
                    if d['id']=='proxmox' and d.get('online'):
                        for c in d.get('containers',[]):
                            ident='ct-'+str(c['id']);extra=c.get('snapshot') or {}
                            child={**extra,'id':ident,'name':c['name'],'role':'Container','kind':'container','parent':'proxmox','ctid':c['id'],'ip':'Proxmox CT '+str(c['id']),'online':c['state']=='running','state':c['state'],'checked_at':d['checked_at'],'last_seen':d['checked_at'] if c['state']=='running' else self.devices.get(ident,{}).get('last_seen'),'error':c.get('error'),'rebootable':c['state']=='running','drives':[],'services':extra.get('services',[])}
                            self.save_device(child)
        finally:self.collecting.release()

    def poll(self):
        while not self.stopping.is_set():
            try:self.terminals.prune();self.collect()
            except Exception:pass
            self.stopping.wait(self.config.get('interval',30))

    def public_device(self,d):
        d=dict(d);d.pop('ssh_user',None);d.pop('containers',None)
        d['services']=[s for s in d.get('services',[]) if s.get('id') not in ('nftables','ufw')]
        d.setdefault('firewall',{'manager':'Not reported','status':'unknown','detail':'This device does not expose firewall telemetry.'})
        if d.get('id')=='proxmox' and d['firewall'].get('manager')=='Local firewall' and d['firewall'].get('status')=='inactive':
            d['firewall']={**d['firewall'],'status':'unconfigured','detail':'No local policy configured. Informational; this dashboard does not require one for this host.'}
        d['drives']=[label_drive(x,self.config.get('drive_roles')) for x in d.get('drives',[])]
        warnings=[]
        if not d.get('online'):d['health']='offline'
        elif time.time()-d.get('checked_at',0)>95:d['health']='unknown';warnings.append('Monitoring data is stale.')
        else:
            for drive in d.get('drives',[]):
                if drive.get('offsite'):continue
                if not drive.get('present',True):warnings.append(drive['label']+' is disconnected.')
                elif drive.get('free') is not None:
                    total=sum(v.get('total',0) for v in drive.get('volumes',[])) or drive.get('size',0)
                    if total and drive['free']/total<.10:warnings.append(drive['label']+' has less than 10% free space.')
            if d['firewall'].get('status')=='inactive':warnings.append('The local firewall reports inactive.')
            if d.get('memory_total') and d.get('memory_used',0)/d['memory_total']>.95:warnings.append('Memory usage exceeds 95%.')
            if (d.get('temperature') or 0)>85:warnings.append('Temperature exceeds 85°C.')
            for s in d.get('services',[]):
                if s['status']=='failed':warnings.append(s['id']+' has failed.')
            if d.get('error'):warnings.append(d['error'])
            d['health']='attention' if warnings else 'healthy'
        d['warnings']=warnings
        d['terminal_available']=self.terminals.available(d['id'])
        d['actions']=[]
        if d.get('kind')=='container':
            d['actions']=[{'id':'reboot' if d.get('online') else 'start','label':'Restart container' if d.get('online') else 'Start container'}]
        elif d.get('online') and d.get('rebootable'):d['actions']=[{'id':'reboot','label':'Restart device'}]
        return d

    def snapshot(self):
        with self.lock:
            devices=[self.public_device(d) for d in self.devices.values()]
            order={d['id']:i for i,d in enumerate(self.config['devices'])}
            devices.sort(key=lambda d:(d.get('kind')=='container',order.get(d['id'],100),d['id']))
            drives=[{**drive,'device_id':d['id'],'device_name':d['name'],'device_online':d.get('online',False)} for d in devices for drive in d.get('drives',[])]
            return {'time':time.time(),'refresh_interval':self.config.get('interval',30),'devices':devices,'drives':drives,'storage':summarize(drives),'summary':{'online':sum(bool(d.get('online')) for d in devices),'total':len(devices),'attention':sum(d['health'] in ['attention','offline','unknown'] for d in devices)},'activity':self.activity()}

    def activity(self):
        with self.lock:
            return [dict(zip(['id','time','device_id','device_name','action','status','detail'],r)) for r in self.db.execute('SELECT * FROM actions ORDER BY id DESC LIMIT 40')]

    def target(self,ident,action):
        with self.lock:d=self.devices.get(ident)
        if not d:raise ValueError('Unknown device.')
        p=self.public_device(d)
        if action in {x['id'] for x in p['actions']}:return d
        if action.startswith('restart:') and any(s['id']==action[8:] and s.get('restartable') for s in p.get('services',[])):return d
        raise ValueError('This action is unavailable on this device.')

    def prepare(self,ident,action,session):
        d=self.target(ident,action);token=secrets.token_urlsafe(32)
        message='Restart '+d['name']+'?'
        if action=='start':message='Start '+d['name']+'?'
        elif action.startswith('restart:'):message='Restart '+action[8:]+' on '+d['name']+'?'
        warning='This will briefly interrupt services on this device.'
        if ident=='proxmox' and action=='reboot':warning='This restarts Proxmox, Plex, the Tailscale gateway, and this dashboard. Remote access will be unavailable until they return.'
        elif ident=='ct-@@container.gateway@@':warning='This may briefly disconnect remote access through Tailscale. It starts automatically again.'
        elif ident=='ct-@@container.media@@':warning='Plex, qBittorrent, Magnet Drop, and this dashboard will be interrupted.'
        elif ident=='mac':warning='This is your control computer.'
        with self.lock:
            self.confirmations={k:v for k,v in self.confirmations.items() if v['expires']>time.time()}
            self.confirmations[token]={'device':ident,'action':action,'session':session,'expires':time.time()+90}
        return {'token':token,'title':message,'warning':warning}

    def execute(self,token,session):
        with self.lock:
            c=self.confirmations.pop(token,None)
            if not c or c['expires']<time.time() or not hmac.compare_digest(c['session'],session):raise ValueError('Confirmation expired. Please confirm the action again.')
            d=self.target(c['device'],c['action'])
            cur=self.db.execute('INSERT INTO actions(timestamp,device,label,action,status,detail) VALUES(?,?,?,?,?,?)',(time.time(),d['id'],d['name'],c['action'],'requested','Waiting for the device to accept the command.'));self.db.commit();ident=cur.lastrowid
        threading.Thread(target=self.action_worker,args=(ident,d,c['action']),daemon=True).start()
        return {'ok':True,'id':ident,'message':'Request sent. Device status refreshes automatically.'}

    def action_worker(self,ident,d,action):
        try:
            if d.get('kind')=='container':
                parent=next(x for x in self.config['devices'] if x['id']=='proxmox');result=self.ssh(parent,'ct:'+str(d['ctid'])+':'+action,timeout=20)
            else:result=self.ssh(d,action,timeout=20)
            if not result.get('accepted'):raise RuntimeError('The device did not accept the action.')
            status,detail='accepted','Device accepted the request; completion is reflected in its live status.'
        except Exception as e:status,detail='failed',str(e)[:200]
        with self.lock:self.db.execute('UPDATE actions SET status=?,detail=? WHERE id=?',(status,detail,ident));self.db.commit()

    def session(self,cookie):
        try:
            c=SimpleCookie();c.load(cookie);raw=c[COOKIE].value;payload,sig=raw.rsplit('.',1)
            expected=hmac.new(self.config['session_secret'].encode(),payload.encode(),hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig,expected):return None
            with self.lock:
                if hashlib.sha256(raw.encode()).hexdigest() in self.revoked_sessions:return None
            if payload.startswith('t-'):payload=payload[2:]
            body=json.loads(base64.urlsafe_b64decode(payload+'='*(-len(payload)%4)))
            return raw if body['exp']>time.time() else None
        except Exception:return None

    def new_session(self,terminal=False):
        p=base64.urlsafe_b64encode(json.dumps({'exp':time.time()+(3600 if terminal else 30*86400),'nonce':secrets.token_hex(16)}).encode()).decode().rstrip('=')
        if terminal:p='t-'+p
        return p+'.'+hmac.new(self.config['session_secret'].encode(),p.encode(),hashlib.sha256).hexdigest()

    def csrf(self,session):return hmac.new(self.config['session_secret'].encode(),('csrf:'+session).encode(),hashlib.sha256).hexdigest()

    def launch_ticket(self,session):
        now=time.monotonic()
        digest=hashlib.sha256(session.encode()).hexdigest()
        with self.lock:
            self.launch_tickets={k:v for k,v in self.launch_tickets.items() if v[0]>now}
            ticket=secrets.token_urlsafe(32)
            self.launch_tickets[ticket]=(now+20,digest)
            return ticket

    def consume_ticket(self,ticket):
        with self.lock:
            record=self.launch_tickets.pop(ticket,None) if isinstance(ticket,str) else None
            return bool(record and record[0]>time.monotonic() and record[1] not in self.revoked_sessions)

    def logout(self,session):
        digest=hashlib.sha256(session.encode()).hexdigest()
        with self.lock:
            self.revoked_sessions.add(digest)
            self.db.execute('INSERT OR REPLACE INTO revoked_sessions VALUES(?,?)',(digest,time.time()+30*86400))
            self.db.commit()
            self.terminals.logout(session)

    def open_terminal(self,session,data):
        with self.lock:
            if hashlib.sha256(session.encode()).hexdigest() in self.revoked_sessions:
                raise ValueError('Your session has ended. Sign in again.')
            ident=str(data.get('device',''))
            result=self.terminals.open(session,ident,data.get('cols',80),data.get('rows',24))
            if not result['resumed']:
                name=self.devices.get(ident,{}).get('name',ident)
                self.db.execute('INSERT INTO actions(timestamp,device,label,action,status,detail) VALUES(?,?,?,?,?,?)',
                    (time.time(),ident,name,'Terminal opened','accepted','Interactive SSH session opened.'))
                self.db.commit()
            return result

class Handler(BaseHTTPRequestHandler):
    server_version='Homelab'
    def log_message(self,*args):pass
    @property
    def app(self):return self.server.app
    def reply(self,code,data,cookie=None,content_type='application/json'):
        body=json.dumps(data).encode() if content_type=='application/json' else data
        self.send_response(code);self.send_header('Content-Type',content_type);self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store' if self.path.startswith('/api/') else 'no-cache');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','no-referrer');self.send_header('Content-Security-Policy',"default-src 'self'; img-src 'self' data:; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-src 'self' https://@@address.media@@/lapi/embedded; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if cookie:self.send_header('Set-Cookie',cookie)
        self.end_headers();self.wfile.write(body)
    def host_ok(self):return self.headers.get('Host','') in self.app.config['allowed_hosts']
    def do_GET(self):
        if not self.host_ok():return self.reply(403,{'error':'Invalid host.'})
        path=urlsplit(self.path).path;session=self.app.session(self.headers.get('Cookie',''))
        if path=='/api/session':return self.reply(200,{'authenticated':bool(session),'csrf':self.app.csrf(session) if session else None})
        if path.startswith('/api/'):
            if not session:return self.reply(401,{'error':'Enter your access code.'})
            if path.startswith('/api/launcher/'):
                import launcher_auth
                app=path.split('/')[-1]
                if session.startswith('t-') or app not in launcher_auth.APPS or self.client_address[0]!='127.0.0.1':
                    return self.reply(403,{'error':'Access denied.'})
                value=launcher_auth.issue(self.app.config['session_secret'],app,session)
                self.send_response(204)
                self.send_header('X-Command-Session',value)
                self.send_header('Cache-Control','no-store')
                self.end_headers()
                return
            if path=='/api/status':return self.reply(200,self.app.snapshot())
            if path=='/api/terminal/read':
                try:
                    query=parse_qs(urlsplit(self.path).query)
                    terminal=self.app.terminals.owned(session,query.get('id',[''])[0])
                    return self.reply(200,terminal.read(int(query.get('cursor',['0'])[0])))
                except ValueError as e:return self.reply(400,{'error':str(e)})
            return self.reply(404,{'error':'Not found.'})
        file=STATIC/('index.html' if path=='/' else path.lstrip('/'))
        if not file.resolve().is_relative_to(STATIC.resolve()) or not file.is_file():return self.reply(404,{'error':'Not found.'})
        kind=mimetypes.guess_type(file.name)[0] or 'application/octet-stream'
        return self.reply(200,file.read_bytes(),content_type=kind)
    def do_POST(self):
        if not self.host_ok():return self.reply(403,{'error':'Invalid host.'})
        if self.headers.get('Origin')!='https://'+self.headers.get('Host'):return self.reply(403,{'error':'Same-origin requests are required.'})
        if self.headers.get('Content-Type','').split(';')[0]!='application/json':return self.reply(415,{'error':'JSON is required.'})
        try:
            length=int(self.headers.get('Content-Length','0'))
            if not 0<length<=65536:raise ValueError()
            data=json.loads(self.rfile.read(length));assert isinstance(data,dict)
        except Exception:return self.reply(400,{'error':'Invalid request.'})
        path=urlsplit(self.path).path;session=self.app.session(self.headers.get('Cookie',''))
        if path=='/api/login' and 'relay' in data:
            digest=hashlib.sha256(str(data['relay']).encode()).hexdigest()
            if (self.client_address[0]!='127.0.0.1' or not RELAY_HASH.is_file()
                    or not hmac.compare_digest(digest,RELAY_HASH.read_text().strip())):
                return self.reply(401,{'error':'Access denied.'})
            if 'ticket' in data and not self.app.consume_ticket(data['ticket']):
                return self.reply(401,{'error':'Expired launch.'})
            session=self.app.new_session(terminal=True)
            return self.reply(200,{'ok':True,'csrf':self.app.csrf(session),'launched':'ticket' in data},
                cookie=COOKIE+'='+session+'; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=3600')
        if path=='/api/login':
            with self.app.lock:
                digest=hashlib.pbkdf2_hmac('sha256',str(data.get('code',''))[:64].encode(),base64.b64decode(self.app.config['pin_salt']),210000).hex()
                if not hmac.compare_digest(digest,self.app.config['pin_hash']):return self.reply(401,{'error':'Incorrect access code.'})
            session=self.app.new_session();return self.reply(200,{'ok':True,'csrf':self.app.csrf(session)},cookie=COOKIE+'='+session+'; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=2592000')
        if not session:return self.reply(401,{'error':'Enter your access code.'})
        if session.startswith('t-') and path!='/api/logout' and not path.startswith('/api/terminal/'):
            return self.reply(403,{'error':'Terminal session only.'})
        if not hmac.compare_digest(self.headers.get('X-CSRF-Token',''),self.app.csrf(session)):return self.reply(403,{'error':'Refresh the page and try again.'})
        try:
            if path=='/api/lapi-ticket':
                return self.reply(200,{'ticket':self.app.launch_ticket(session)})
            if path=='/api/actions/prepare':return self.reply(200,self.app.prepare(str(data.get('device','')),str(data.get('action','')),session))
            if path=='/api/actions/execute':return self.reply(200,self.app.execute(str(data.get('token','')),session))
            if path=='/api/terminal/diagnostic':
                if not session.startswith('t-') or set(data) != {'device','command'}:
                    return self.reply(403,{'error':'Relay only.'})
                return self.reply(200,self.app.terminals.diagnostic(data['device'],data['command']))
            if path=='/api/terminal/open':return self.reply(200,self.app.open_terminal(session,data))
            if path in ['/api/terminal/input','/api/terminal/resize','/api/terminal/close']:
                terminal=self.app.terminals.owned(session,str(data.get('id','')))
                if path.endswith('/input'):terminal.write(data.get('data'))
                elif path.endswith('/resize'):terminal.resize(data.get('cols'),data.get('rows'))
                else:self.app.terminals.disconnect(session,terminal.id)
                return self.reply(200,{'ok':True})
            if path=='/api/logout':
                self.app.logout(session)
                return self.reply(200,{'ok':True},cookie=COOKIE+'=; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=0')
            return self.reply(404,{'error':'Not found.'})
        except ValueError as e:return self.reply(400,{'error':str(e)})

def main():
    config=json.loads(Path(os.environ.get('COMMAND_CENTER_CONFIG','/etc/command-center.json')).read_text());app=App(config)
    server=ThreadingHTTPServer((config['bind'],config['port']),Handler);server.app=app
    threading.Thread(target=app.poll,daemon=True).start()
    server.serve_forever()

if __name__=='__main__':main()
