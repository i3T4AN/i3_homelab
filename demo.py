"""Start one isolated web handler with fictional data. No production entrypoints."""
import argparse
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

APPS = ('command-center','i3mation','backup','sentinal','lapi','magnet-drop','tv','i3nternet')
ROOT = Path(__file__).resolve().parent


def restrict(event, args):
    if event in ('socket.connect', 'subprocess.Popen', 'os.system'):
        raise PermissionError('Disabled in the preview')


def fixtures(app, folder, server):
    now = int(time.time())
    names = ['Compute host','Archive node','Media server','DNS resolver','Backup vault','Gateway']
    ids = ['proxmox','linux','media','pi','backup','gateway']
    devices = [dict(id=k, name=names[i], label=names[i], kind='linux', platform='Linux',
                    ip=f'192.0.2.{i+11}', online=True, health='healthy', actions=[], services=[],
                    latency_ms=2+i, uptime=82000, checked_at=now, drives=[], warnings=[], issues=[],
                    cpu=12+i, memory_total=16*2**30, memory_used=5*2**30, counts={'login':i},
                    seen=now-10, last_verified=now-3600, last_backup=now-3600, last_status='success',
                    address='Example network', coverage='System and application data')
               for i,k in enumerate(ids)]
    disk = dict(total=4*10**12, used=10**12, free=3*10**12, used_percent=25, ready=True, connected_drives=3)
    data = {'/api/session':dict(authenticated=True, csrf='preview')}
    if app == 'command-center':
        data['/command/sentinal/api/health'] = dict(devices=devices)
        disk['allocation'] = [dict(id='plex',label='Media',used=650*10**9,total=2*10**12),
                              dict(id='backups',label='Backups',used=350*10**9,total=2*10**12)]
        data['/api/status'] = dict(time=now, refresh_interval=30, devices=devices, drives=[],
                                   storage=disk, activity=[], summary=dict(online=6,total=6,attention=0))
    if app == 'backup':
        data['/api/status'] = dict(devices=devices, jobs=[], storage=disk, external_drives=[],
                                   activated=True, last_full_backup=now-3600, timezone='UTC',
                                   generations=dict(latest=dict(sources={k:dict(status='success') for k in ids})))
    if app == 'sentinal':
        data['/api/report'] = dict(devices=devices, events=[], review=[], now=now, days=1)
    if app == 'i3nternet':
        data['/api/sources'] = dict(sources=[dict(id='reference',title='Reference',ready=True)])
    if app == 'magnet-drop':
        data['/api/storage'] = disk
        data['/api/library'] = dict(page_size=50, library='Movies', path='', total=2, offset=0,
                                    entries=[dict(name=x,directory=True) for x in ('Solar Atlas','Night Sky')])
        data['/api/downloads'] = dict(downloads=[])
    if app == 'tv':
        start = now - now % 1800
        channels = []
        for i,name in enumerate(['Nature','Science','Travel','Studio','History','Design']):
            titles = ['Tidal pools','Deep space','City walks','On location','Lost maps','Form and light']
            programs = [dict(title=titles[(i+j)%6], start=start+3600*j, end=start+3600*(j+1),
                             year=2025) for j in range(6)]
            channels.append(dict(id=str(i), name=name, number=i+1, programs=programs))
        data['/api/guide'] = dict(now=now, start=start, end=start+21600, channels=channels)
    if app == 'lapi':
        registry = {d['id']:dict(name=d['name'],lan=d['ip'],aliases=[],units={'demo':'sample.service'})
                    for d in devices}
        data['list'] = dict(result=[])
        data['login'] = dict(result='preview')
        data['registry'] = dict(role='read',result=dict(devices=registry,operations=server.OPS))
        data['health'] = dict(result={k:dict(state='online',age_s=i+2) for i,k in enumerate(ids)})
    if app == 'i3mation':
        data['draft'] = None
        data['versions'] = []
        import store
        store.local_commands = lambda: []
        store.planning.thermal_catalog = lambda: {}
        store.engine.services.connection_options = lambda: {}
        db = store.Store(':memory:')
        flows = json.loads((folder/'telegram-reports.json').read_text())
        flows.insert(0,json.loads((folder/'morning-check.json').read_text()))
        for i, flow in enumerate(flows):
            db.db.execute("INSERT INTO flows VALUES(?,1,?,NULL)",(str(i+1),json.dumps(flow)))
        for op in ('catalog','list','overview','results','history'):
            data[op] = db.request(dict(op=op),'preview')
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app', choices=APPS)
    parser.add_argument('--port', type=int, default=8900)
    args = parser.parse_args()
    folder = ROOT/'preview/apps'/args.app
    if not (folder/'server.py').is_file():
        sys.exit('Run python3 configure.py --demo first')
    sys.path.insert(0, str(folder))
    sys.addaudithook(restrict)
    with tempfile.TemporaryDirectory() as temp:
        config = Path(temp)/'preview.json'
        config.write_text(json.dumps(dict(root=temp,catalog_directory=temp)))
        os.environ['I3NTERNET_CONFIG'] = os.environ['MAGNET_DROP_CONFIG'] = str(config)
        import server
        samples = fixtures(args.app, folder, server)
        assets = {'/', '/favicon.ico'} | {'/'+p.name for p in (folder/'static').iterdir()
                                          if p.is_file() and not p.is_symlink()}
        if args.app == 'lapi':
            assets.add('/v1')

        class Preview(server.Handler):
            def host_ok(self):
                return True

            allowed = frontend = host_ok

            def sample(self, key):
                value = samples.get(key, {'error':'Preview only. Actions are disabled.'})
                body = json.dumps(value).encode()
                self.send_response(200 if key in samples else 403)
                self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = urlsplit(self.path).path
                if path in assets and path != '/favicon.ico':
                    return super().do_GET()
                if path in samples and path.startswith('/'):
                    return self.sample(path)
                self.send_error(404)

            def do_POST(self):
                if (args.app,self.path) not in [('i3mation','/api'),('lapi','/v1/login'),('lapi','/v1/run'),('lapi','/v1/terminal')]:
                    return self.sample(None)
                n = int(self.headers.get('Content-Length','0'))
                if not 0 < n <= 4096:
                    return self.send_error(400)
                body = json.loads(self.rfile.read(n))
                if not isinstance(body,dict) or not isinstance(body.get('op',''),str):
                    return self.send_error(400)
                self.sample('login' if self.path == '/v1/login' else body.get('op'))

        with ThreadingHTTPServer(('127.0.0.1',args.port), Preview) as web:
            web.agent_only = False
            web.app = SimpleNamespace(session=lambda cookie: None)
            print('Preview',args.app,'http://127.0.0.1:'+str(web.server_port),flush=True)
            web.serve_forever()


if __name__ == '__main__':
    main()
