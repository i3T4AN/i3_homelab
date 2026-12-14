"""Bounded federated Kiwix search, stable pagination and an in-memory page cache."""
from collections import OrderedDict, Counter
import concurrent.futures
from html import unescape
import json
import logging
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

LOG = logging.getLogger('i3.search')
POOL = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix='archive-search')
LOCK = threading.Lock()
CACHE = OrderedDict()
INFLIGHT = {}
CACHE_BYTES = 0
MAX_CACHE_BYTES = 16 * 1024 * 1024
TTL = 300
PAGE = 20
BUDGET = 25
LABELS = {'wikipedia':'Wikipedia','stackoverflow':'Stack Overflow','technical':'Technical Q&A',
          'docs':'Documentation','dictionary':'Wiktionary','saved':'Saved pages'}
ORDER = ['wikipedia','stackoverflow','technical','docs','dictionary','saved']


class SearchUnavailable(RuntimeError):
    pass


def reader_page(query, group, archives, start):
    if group=='saved':
        return __import__('saved_pages').search(query,start)
    params = [('pattern',query),('format','xml'),('pageLength',str(PAGE)),('start',str(start))]
    if group == 'docs':
        params.append(('books.filter.tag','devdocs'))
    else:
        params.extend(('books.name',Path(a['filename']).stem) for a in archives)
    url = 'http://127.0.0.1:@@port.kiwix@@/i3nternet/read/search?' + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url,timeout=12) as response:
            data=response.read(4*1024*1024)
    except urllib.error.HTTPError as error:
        detail=error.read(2048).decode(errors='replace');error.close()
        LOG.warning('Kiwix %s search HTTP%s: %s',group,error.code,detail[:400])
        raise SearchUnavailable('Source search failed') from error
    root=ET.fromstring(data)
    total=next((int(e.text.replace(',','')) for e in root.iter() if e.tag.split('}')[-1]=='totalResults'),0)
    items=[]
    for node in root.iter():
        if node.tag.split('}')[-1] not in ['item','entry']:continue
        values={e.tag.split('}')[-1]:''.join(e.itertext()) for e in node}
        parsed=urllib.parse.urlsplit(values.get('link',''))
        if not parsed.path.startswith('/i3nternet/read/content/'):continue
        path=parsed.path+('?' + parsed.query if parsed.query else '')
        archive=next((a for a in archives if '/'+Path(a['filename']).stem+'/' in path),{})
        snippet=unescape(re.sub('<[^>]*>','',values.get('description',values.get('summary',''))))
        items.append({'title':unescape(values.get('title','Article')),'url':path,'snippet':snippet,
                      'source':archive.get('title',values.get('book','')),
                      'sourceId':archive.get('id',''),'category':archive.get('category','')})
    # Kiwix's RSS startIndex is one-based; request/API offsets are zero-based.
    return {'items':items,'total':total,'start':start,'nextStart':start+len(items),
            'more':bool(items) and start+len(items)<total}


def clear_cache():
    global CACHE_BYTES
    with LOCK:
        CACHE.clear();CACHE_BYTES=0


def cached_page(query, group, archives, start):
    global CACHE_BYTES
    key=(query,group,tuple((a['id'],a['filename']) for a in archives),start)
    with LOCK:
        entry=CACHE.get(key)
        if entry and entry[0]>time.monotonic():
            CACHE.move_to_end(key)
            if entry[2]:raise SearchUnavailable(entry[2])
            return entry[1]
        if key in INFLIGHT:
            future=INFLIGHT[key];owner=False
        else:
            future=concurrent.futures.Future();INFLIGHT[key]=future;owner=True
    if not owner:return future.result()
    result=None;failure=None
    try:
        result=reader_page(query,group,archives,start)
    except Exception as error:
        LOG.warning('Source %s unavailable: %s',group,error)
        failure='Source temporarily unavailable'
    with LOCK:
        if key in CACHE:CACHE_BYTES-=CACHE.pop(key)[3]
        size=len(json.dumps(result).encode()) if result is not None else 128
        CACHE[key]=(time.monotonic()+(15 if failure else TTL),result,failure,size)
        CACHE_BYTES+=size
        while CACHE and (CACHE_BYTES>MAX_CACHE_BYTES or len(CACHE)>256):
            _,old=CACHE.popitem(last=False);CACHE_BYTES-=old[3]
        INFLIGHT.pop(key,None)
        if failure:future.set_exception(SearchUnavailable(failure))
        else:future.set_result(result)
    if failure:raise SearchUnavailable(failure)
    return result


def collect(jobs,deadline):
    futures={POOL.submit(cached_page,*args):key for key,args in jobs.items()}
    done,pending=concurrent.futures.wait(futures,timeout=max(0,deadline-time.monotonic()))
    pages={};failed=set()
    for future in done:
        key=futures[future]
        try:pages[key]=future.result()
        except Exception:failed.add(key)
    for future in pending:
        failed.add(futures[future]);future.cancel()
    return pages,failed


def allocation(totals,start,length=PAGE):
    """Slice an interleaving of relevance-ranked lists without fetching old pages."""
    if start>=sum(totals):return [0]*len(totals),[]
    low,high=0,start+1
    while low+1<high:
        mid=(low+high)//2
        if sum(min(total,mid) for total in totals)<=start:low=mid
        else:high=mid
    before=[min(total,low) for total in totals]
    eligible=[i for i,total in enumerate(totals) if total>low]
    skipped=start-sum(before)
    for i in eligible[:skipped]:before[i]+=1
    plan=eligible[skipped:]
    round_number=low+1
    while len(plan)<length:
        row=[i for i,total in enumerate(totals) if total>round_number]
        if not row:break
        plan.extend(row);round_number+=1
    return before,plan[:length]


def search(query,source,archives,start=0):
    if not archives:return {'items':[],'total':0,'message':'This source is not downloaded yet.'}
    deadline=time.monotonic()+BUDGET
    if source!='all':
        pages,failed=collect({source:(query,source,archives,start)},deadline)
        if failed:raise SearchUnavailable('Search service is temporarily unavailable. Please retry.')
        return pages[source]
    groups={category:[a for a in archives if a['category']==category] for category in ORDER}
    groups={key:value for key,value in groups.items() if value}
    first,failed=collect({key:(query,key,value,0) for key,value in groups.items()},deadline)
    if not first:raise SearchUnavailable('Search service is temporarily unavailable. Please retry.')
    keys=[key for key in groups if key in first]
    totals=[first[key]['total'] for key in keys]
    before,plan=allocation(totals,start)
    needed=Counter(plan);jobs={};pages={(key,0):value for key,value in first.items()}
    for i,count in needed.items():
        key=keys[i];offset=before[i]
        for page_start in range(offset//PAGE*PAGE,(offset+count-1)//PAGE*PAGE+1,PAGE):
            if (key,page_start) not in pages:
                jobs[(key,page_start)]=(query,key,groups[key],page_start)
    if jobs:
        extra,errors=collect(jobs,deadline);pages.update(extra);failed.update(key for key,_ in errors)
    cursors=list(before);items=[];seen=set()
    for i in plan:
        key=keys[i];offset=cursors[i];cursors[i]+=1
        page=pages.get((key,offset//PAGE*PAGE),{}).get('items',[])
        if offset%PAGE>=len(page):continue
        item=page[offset%PAGE]
        if item['url'] not in seen:items.append(item);seen.add(item['url'])
    total=sum(totals);next_start=start+len(plan)
    return {'items':items,'total':total,'start':start,'nextStart':next_start,
            'more':bool(plan) and next_start<total,'partial':bool(failed),
            'unavailableSources':[LABELS.get(key,key) for key in groups if key in failed],
            'searchedSources':[LABELS[key] for key in keys]}
