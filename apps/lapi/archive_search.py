"""Bounded read-only proxy to i3nternet's local archive API."""
from http.client import HTTPConnection
import json
import re
import threading
from urllib.parse import unquote, urlencode, urlsplit

SLOTS = threading.BoundedSemaphore(2)
FIELDS = ("title","snippet","source","sourceId","category")
GROUPS = ("all","wikipedia","stackoverflow","technical","docs","dictionary","saved")


def options(query, source, start):
    if not isinstance(query,str) or not 1<=len(query.strip())<=200:
        raise ValueError("Use a search query with 1–200 characters")
    if not isinstance(source,str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}",source):
        raise ValueError("Invalid archive source")
    if type(start) is not int or not 0<=start<=10000:
        raise ValueError("Invalid result offset")
    return {"q":query.strip(),"source":source,"start":start}


def local_link(value):
    if not isinstance(value,str) or len(value)>2048 or re.search(r"[\\\x00-\x20]",value):
        return False
    parsed=urlsplit(value)
    path=unquote(parsed.path)
    return (not parsed.scheme and not parsed.netloc and path.startswith("/i3nternet/")
            and not re.search(r"[\\\x00-\x1f]",path)
            and not any(x in (".","..") for x in path.split("/"))
            and not path.startswith(("/i3nternet/web","/i3nternet/api/")))


def clean(result, start):
    items=[]
    for item in result["items"][:20]:
        if not isinstance(item,dict) or not local_link(item.get("url")):
            continue
        row={k:(" ".join(str(item.get(k,"")).split())[:500 if k=="snippet" else 200]) for k in FIELDS}
        row["url"]=item["url"]
        items.append(row)
    cursor=result.get("nextStart")
    more=result.get("more") is True and type(cursor) is int and start<cursor<=10000
    return dict(items=items,count=len(items),total=result.get("total",0),start=start,
                nextStart=cursor if more else None,more=more,partial=result.get("partial") is True,
                unavailableSources=[s[:100] for s in result.get("unavailableSources",[])[:20] if isinstance(s,str)],
                message=" ".join(str(result.get("message","")).split())[:240])


def search(query, source="all", start=0):
    params=options(query,source,start)
    if not SLOTS.acquire(timeout=1):
        raise RuntimeError("The archive search is busy")
    conn=None
    try:
        conn=HTTPConnection("@@address.media@@",80,timeout=28)
        conn.request("GET","/i3nternet/api/search?"+urlencode(params),
                     headers={"Accept":"application/json"})
        reply=conn.getresponse()
        if reply.status==400:
            raise ValueError("Invalid archive search")
        if reply.status!=200:
            raise RuntimeError("Archive search temporarily unavailable")
        data=reply.read(512*1024+1)
        if len(data)>512*1024:
            raise RuntimeError("Archive result exceeds response limit")
        return clean(json.loads(data),start)
    finally:
        if conn is not None:
            conn.close()
        SLOTS.release()
