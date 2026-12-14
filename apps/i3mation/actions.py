"""Bounded transforms, named connections and approval replies."""
import concurrent.futures
from datetime import datetime
import json
import math
import operator
from pathlib import Path
import re
import secrets
import subprocess
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

ZONE=ZoneInfo('@@site.timezone@@')
ROOT=Path('/var/lib/i3mation/files')
FIELDS={'transform':'operation source argument as','logic':'operator fields as','switch':'field cases fallback as',
        'parallel':'queries as','counter':'key operation amount as','connection':'operation target body as',
        'comment':'text','stop':'text','return':'text','approve':'text','call':'target text as',
        'workflow':'target operation as','report':'name as','until':'count as field compare value'}
TRANSFORMS=['add','subtract','multiply','divide','percent','get','json','filter','sort','count','split','join',
            'replace','format date','seconds between','convert','random']
UNITS={'B':1,'KB':1000,'MB':10**6,'GB':10**9,'TB':10**12,'MiB':2**20,'GiB':2**30,'TiB':2**40}
SAFE={'transform','logic','switch','parallel','comment'}
MATH={'add':operator.add,'subtract':operator.sub,'multiply':operator.mul,'divide':operator.truediv,
      'percent':lambda a,b:a/b*100}


def transform(op,x,arg,field):
    if op in MATH:
        result=MATH[op](float(x),float(arg))
        if not math.isfinite(result):raise ValueError('Expected finite numbers')
        return result
    if op=='get':return field(x,arg)
    if op=='json':return json.loads(x)
    if op=='count':return len(x)
    if op=='split':return str(x).split(arg,499)
    if op=='replace':
        old,new=json.loads(arg)
        if not old:raise ValueError('Enter a nonempty search string')
        return str(x).replace(old,new,500)
    if op in ('sort','filter','join','random'):
        if not isinstance(x,list) or len(x)>500:raise ValueError('Expected a list of at most 500 items')
        if op=='random':return secrets.choice(x)
        if op=='join':return arg.join(map(str,x))
        if op=='sort':return sorted(x,key=lambda v:v if arg=='-' else field(v,arg))
        key,expected=arg.split('=',1)
        return [v for v in x if str(field(v,key))==expected]
    def stamp(v):
        try:return datetime.fromtimestamp(float(v),ZONE)
        except ValueError:
            d=datetime.fromisoformat(str(v).replace('Z','+00:00'))
            return d if d.tzinfo else d.replace(tzinfo=ZONE)
    if op=='seconds between':return stamp(arg).timestamp()-stamp(x).timestamp()
    if op=='format date':
        if re.search(r'%[^YymdHMSzZabABIpFTR%]',arg):raise ValueError('Use a simple date format')
        return stamp(x).astimezone(ZONE).strftime(arg)
    if op=='convert':
        a,b=arg.split()
        if (a,b)==('C','F'):return float(x)*1.8+32
        if (a,b)==('F','C'):return (float(x)-32)/1.8
        return float(x)*UNITS[a]/UNITS[b]
    raise ValueError('Unknown transform')


def calculate(step,values,expand,field,call,ops):
    def val(text):
        if re.fullmatch(r'\{\{[^{}]+\}\}',text):return field(values,text[2:-2].strip())
        return expand(text,values)
    kind=step['type']
    if kind=='transform':
        return transform(step['operation'],val(step['source']),expand(step['argument'],values),field)
    if kind=='switch':
        cases=json.loads(step['cases'])
        if not isinstance(cases,dict):raise ValueError('Cases must be a JSON object')
        key=str(field(values,step["field"]))
        return cases[key] if key in cases else expand(step["fallback"],values)
    if kind=='logic':
        flags=[field(values,k.strip()) for k in step['fields'].split(',')]
        if not all(isinstance(x,bool) for x in flags):raise ValueError('Use boolean fields')
        if step['operator']=='NOT':
            if len(flags)!=1:raise ValueError('NOT takes one field')
            return not flags[0]
        return (all if step['operator']=='AND' else any)(flags)
    pairs=parallel_pairs(step["queries"],ops)
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        return dict(zip(('_'.join(pair) for pair in pairs),pool.map(lambda p:call(*p),pairs)))



def parallel_pairs(text,ops):
    pairs=[tuple(v.split()) for v in text.split(',')]
    if not 1<=len(pairs)<=3 or any(len(p)!=2 or p[1] not in ops.get(p[0],()) for p in pairs):
        raise ValueError('Choose up to three read queries')
    if len(set(pairs))!=len(pairs):
        raise ValueError('Duplicate query would overwrite its result')
    return pairs


def file_path(name):
    if not re.fullmatch('[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,79}',name):raise ValueError('Use a filename without directories')
    path=ROOT/name
    if path.is_symlink():raise ValueError('No symbolic links')
    return path


class Direct(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):return None


def connection_aliases():
    config=Path('/etc/i3mation/connections.json')
    endpoints=json.loads(config.read_text()) if config.exists() else {}
    if not isinstance(endpoints,dict):
        raise ValueError('Invalid approved connection configuration')
    return {k:v for k,v in endpoints.items() if isinstance(k,str) and isinstance(v,str)
            and v.startswith('https://') and re.fullmatch(r'[A-Za-z0-9_.-]{1,60}',k)}


def connection(op,target,body,preview,call,*,timeout=10,overwrite=True,response_format="json"):
    if op=='Ping':
        node=call('lab','registry')['devices'][target]
        return subprocess.run(['/bin/ping','-n','-c','1','-W','2',node['lan']],
                              capture_output=True,timeout=4).returncode==0
    if op in ('Read','Write'):
        path=file_path(target)
        if op=='Read':
            with path.open() as f:return f.read(8192)
        if not overwrite and path.exists():raise ValueError('Destination already exists')
        if preview:return 'Would write '+target
        ROOT.mkdir(mode=0o700,exist_ok=True)
        if not path.exists() and len(list(ROOT.iterdir()))>=100:raise ValueError('File quota reached')
        with path.open('w' if overwrite else 'x') as f:f.write(body)
        return target
    url=connection_aliases().get(target)
    if not url:raise ValueError('Choose an approved HTTPS endpoint')
    data=json.dumps(json.loads(body)).encode() if op=='POST' else None
    if op=='POST' and preview:return 'Would post to '+target
    if op=='Download':
        path=file_path(body)
        if not overwrite and path.exists():raise ValueError('Destination already exists')
        if preview:return 'Would download '+body
    start=time.monotonic()
    req=urllib.request.Request(url,data,{'Content-Type':'application/json'})
    try:
        response=urllib.request.build_opener(Direct).open(req,timeout=timeout)
    except urllib.error.HTTPError as error:
        if op!='Check website':raise
        error.close()
        return dict(status=error.code,ms=round((time.monotonic()-start)*1000),ok=False)
    with response:
        if op=='Check website':
            return dict(status=response.status,ms=round((time.monotonic()-start)*1000),ok=200<=response.status<300)
        raw=response.read(65537)
        if len(raw)>65536:raise ValueError('Response exceeds 64 KiB')
        if op=='Download':
            ROOT.mkdir(mode=0o700,exist_ok=True)
            if not path.exists() and len(list(ROOT.iterdir()))>=100:raise ValueError('File quota reached')
            with path.open('wb' if overwrite else 'xb') as f:f.write(raw)
            return body
        return raw.decode('utf-8') if response_format=="text" else json.loads(raw)
