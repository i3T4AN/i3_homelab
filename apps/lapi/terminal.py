"""One private Command Center login per temporary terminal bearer."""
import http.client
import json
from pathlib import Path
import ssl
from urllib.parse import urlencode

from operations import canonical
from registry import GUESTS, NODES

FIELDS = {'list': (), 'open': ('target','cols','rows'), 'read': ('id','cursor'),
          'input': ('id','data'), 'resize': ('id','cols','rows'), 'close': ('id',)}
HOST = '@@address.media@@'


class Terminal:
    def __init__(self, code, ticket=None):
        self.context = ssl.create_default_context(cafile=str(Path(__file__).with_name('server.crt')))
        self.headers = {'Content-Type':'application/json', 'Origin':'https://'+HOST}
        credentials = ({'relay':Path('/etc/lapi/relay').read_text().strip()}
                       if code is None else {'code':code})
        if ticket is not None:
            credentials['ticket']=ticket
        result = self.request('login', credentials)
        self.headers['X-CSRF-Token'] = result['csrf']
        # An older relay can accept its own key while ignoring a new ticket field.
        if ticket is not None and result.get('launched') is not True:
            self.request('logout',{})
            raise PermissionError()

    def request(self, endpoint, body=None):
        conn = http.client.HTTPSConnection(HOST, context=self.context, timeout=30)
        try:
            conn.request('GET' if body is None else 'POST', '/_lapi_cc/'+endpoint,
                         None if body is None else json.dumps(body), self.headers)
            response = conn.getresponse()
            if response.status == 401:
                raise PermissionError()
            if response.status == 400:
                raise ValueError()
            if response.status != 200:
                raise RuntimeError('Command Center unavailable')
            if endpoint == 'login':
                self.headers['Cookie'] = response.getheader('Set-Cookie').split(';',1)[0]
            return json.load(response)
        finally:
            conn.close()

    def run(self, op, args):
        if op not in FIELDS or args.keys() - set(FIELDS[op]):
            raise ValueError()
        if op == 'list':
            available = {d['id'] for d in self.request('status')['devices'] if d.get('terminal_available')}
            return [name for name in NODES if device_id(name) in available]
        if op == 'open':
            args['device'] = device_id(canonical(args.pop('target')))
        else:
            if not isinstance(args['id'], str):
                raise ValueError()
            if op == 'read':
                if type(args.get('cursor',0)) is not int:
                    raise ValueError()
                return self.request('terminal/read?'+urlencode(args))
        return self.request('terminal/'+op, args)


def device_id(name):
    if name not in NODES:
        raise ValueError()
    return 'ct-'+str(GUESTS[name]) if name in GUESTS else name
