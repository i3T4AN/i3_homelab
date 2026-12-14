"""Public-web reader snapshots and HDD-backed saved-page full-text search."""
from collections import OrderedDict
import hashlib
import html
from html.parser import HTMLParser
import http.client
import ipaddress
import json
from pathlib import Path
import re
import socket
import sqlite3
import ssl
import threading
import time
import urllib.parse
from common import config, volume_ready

MAX_HTML=3*1024*1024
MAX_IMAGE=1024*1024
IMAGES={'image/png','image/jpeg','image/webp','image/gif','image/avif'}
FETCHES=threading.BoundedSemaphore(3)
LOCK=threading.Lock()
PREVIEWS=OrderedDict()
PREVIEW_BYTES=0
SAVE_LOCK=threading.Lock()


class WebError(ValueError):pass


def normalize_url(value):
    if not isinstance(value,str) or len(value)>2048:raise WebError('Enter a valid web address.')
    try:
        url=urllib.parse.urlsplit(value.strip())
        host=url.hostname.encode('idna').decode() if url.hostname else ''
        if url.scheme not in ['http','https'] or not host or url.username or url.password:raise ValueError()
        port=url.port or (443 if url.scheme=='https' else 80)
        if port not in [80,443]:raise ValueError()
        authority=('['+host+']') if ':' in host else host
        if port != (443 if url.scheme=='https' else 80):authority+=':'+str(port)
        return urllib.parse.urlunsplit((url.scheme,authority,url.path or '/',url.query,''))
    except (ValueError,UnicodeError):raise WebError('Use a full HTTP or HTTPS web address on port 80 or 443.')


def public_addresses(host,port):
    try:addresses=list(dict.fromkeys(item[4][0] for item in socket.getaddrinfo(host,port,type=socket.SOCK_STREAM)))
    except OSError as error:raise WebError('Could not find that website.') from error
    if not addresses or any(not ipaddress.ip_address(ip).is_global for ip in addresses):
        raise WebError('This reader opens public websites only.')
    return addresses


def fetch(value,kind='page',wait=False):
    """Validate and pin every redirect's destination; never use environment proxies."""
    url=normalize_url(value)
    if not (FETCHES.acquire(timeout=3) if wait else FETCHES.acquire(blocking=False)):raise WebError('The web reader is busy. Try again shortly.')
    try:
        for _ in range(6):
            parts=urllib.parse.urlsplit(url);port=parts.port or (443 if parts.scheme=='https' else 80)
            addresses=public_addresses(parts.hostname,port)
            conn=None
            try:
                sock=socket.create_connection((addresses[0],port),timeout=4 if kind=='image' else 10)
                if parts.scheme=='https':sock=ssl.create_default_context().wrap_socket(sock,server_hostname=parts.hostname)
                conn=http.client.HTTPConnection(parts.hostname,port,timeout=10);conn.sock=sock
                path=urllib.parse.quote(parts.path or '/',safe='/%:@!$&\'()*+,;=-._~')
                if parts.query:path+='?'+urllib.parse.quote(parts.query,safe='=&%/?+,:;@!$()*-._~')
                conn.request('GET',path,headers={'Host':parts.netloc,'User-Agent':'Mozilla/5.0 (compatible; i3nternet personal offline reader)', 'Accept-Encoding':'identity','Accept':'text/html,text/plain,image/*;q=0.8'})
                response=conn.getresponse()
                if response.status in [301,302,303,307,308]:
                    location=response.getheader('Location')
                    if not location:raise WebError('The website returned an invalid redirect.')
                    url=normalize_url(urllib.parse.urljoin(url,location));continue
                if response.status!=200:raise WebError('The website returned HTTP '+str(response.status)+'.')
                mime=(response.getheader('Content-Type') or '').split(';')[0].lower().strip()
                if kind=='image' and mime not in IMAGES:raise WebError('This resource is not a supported image.')
                if kind=='page' and mime not in ['text/html','application/xhtml+xml','text/plain']:raise WebError('The reader currently saves HTML pages and plain text.')
                if response.getheader('Content-Encoding','identity') not in ['identity','']:raise WebError('The website returned unsupported compressed content.')
                maximum=MAX_IMAGE if kind=='image' else MAX_HTML
                length=response.getheader('Content-Length')
                if length and int(length)>maximum:raise WebError('This page or image is too large for the reader.')
                data=bytearray();deadline=time.monotonic()+(5 if kind=='image' else 15)
                while len(data)<=maximum:
                    if time.monotonic()>deadline:raise WebError('The website took too long to respond.')
                    chunk=response.read1(min(65536,maximum+1-len(data)))
                    if not chunk:break
                    data.extend(chunk)
                if len(data)>maximum:raise WebError('This page or image is too large for the reader.')
                charset=response.headers.get_content_charset() or 'utf-8'
                return {'url':url,'mime':mime,'data':bytes(data),'charset':charset}
            except (OSError,http.client.HTTPException) as error:raise WebError('Could not load this website. It may block automated readers.') from error
            finally:
                if conn:conn.close()
        raise WebError('The website redirected too many times.')
    finally:FETCHES.release()


class PageParser(HTMLParser):
    DROP={'head','script','style','noscript','iframe','form','nav','aside','footer','svg','canvas','video','audio','object','embed','template'}
    VOID={'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}
    KEEP={'p','div','span','section','article','main','header','h1','h2','h3','h4','h5','h6','ul','ol','li','pre','code','blockquote','strong','b','em','i','u','s','br','hr','a','img','figure','figcaption','table','thead','tbody','tr','td','th','dl','dt','dd','sup','sub','details','summary'}
    def __init__(self,url):
        super().__init__(convert_charrefs=True);self.url=url;self.out=[];self.hidden=[];self.title=[];self.in_title=False;self.starts=[];self.candidates={'article':[],'main':[]};self.images={}
    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        if tag=='title':self.in_title=True
        if self.hidden or tag in self.DROP:
            if tag not in self.VOID:self.hidden.append(tag)
            return
        if tag not in self.KEEP:return
        if tag in ['article','main']:self.starts.append((tag,len(self.out)))
        attributes=''
        if attrs.get('id') and re.fullmatch(r'[\w.-]{1,120}',attrs['id']):attributes+=' id="'+html.escape(attrs['id'],quote=True)+'"'
        if tag=='a':
            href=urllib.parse.urljoin(self.url,attrs.get('href',''))
            if urllib.parse.urlsplit(href).scheme in ['http','https']:
                attributes+=' href="'+html.escape(href,quote=True)+'"'
        if tag=='img':
            src=urllib.parse.urljoin(self.url,attrs.get('src',''))
            try:src=normalize_url(src)
            except WebError:return
            if len(self.images)>=16:return
            key=hashlib.sha256(src.encode()).hexdigest()[:24];self.images[key]=src
            attributes+=' src="/i3nternet/web-image?'+urllib.parse.urlencode({'url':src})+'" loading="lazy" alt="'+html.escape(attrs.get('alt','')[:300],quote=True)+'"'
        self.out.append('<'+tag+attributes+'>')
    def handle_endtag(self,tag):
        if tag=='title':self.in_title=False
        if self.hidden:
            if tag in self.hidden:self.hidden=self.hidden[:len(self.hidden)-1-self.hidden[::-1].index(tag)]
            return
        if tag in self.KEEP and tag not in self.VOID:self.out.append('</'+tag+'>')
        if tag in ['article','main']:
            for i in range(len(self.starts)-1,-1,-1):
                if self.starts[i][0]==tag:
                    _,start=self.starts.pop(i);self.candidates[tag].append(''.join(self.out[start:]));break
    def handle_data(self,data):
        if self.in_title:self.title.append(data)
        if not self.hidden:self.out.append(html.escape(data))


class TextParser(HTMLParser):
    def __init__(self):super().__init__();self.parts=[]
    def handle_data(self,data):self.parts.append(data)


def snapshot(value):
    item=fetch(value)
    try:content=item['data'].decode(item['charset'],errors='replace')
    except LookupError:content=item['data'].decode('utf-8',errors='replace')
    if item['mime']=='text/plain':content='<pre>'+html.escape(content)+'</pre>'
    return from_html(item['url'],content)


def from_html(url,content,assets=None):
    global PREVIEW_BYTES
    url=normalize_url(url)
    if not isinstance(content,str) or len(content.encode())>MAX_HTML:raise WebError('This page is too large to save.')
    parser=PageParser(url)
    parser.feed(content);parser.close()
    body=''.join(parser.out)
    for kind in ['article','main']:
        candidates=[part for part in parser.candidates[kind] if len(part)>200]
        if candidates:body=max(candidates,key=len);break
    text=TextParser();text.feed(body)
    plain=' '.join(' '.join(text.parts).split())
    title=' '.join(''.join(parser.title).split())[:300] or urllib.parse.urlsplit(url).hostname
    if not plain:raise WebError('This site needs JavaScript or did not provide readable page text.')
    record={'url':url,'title':title,'html':body,'text':plain,'images':parser.images,'captured':time.time(),'assets':assets or {}}
    token=hashlib.sha256((record['url']+str(record['captured'])+body).encode()).hexdigest()
    size=len(body.encode())+len(plain.encode())+sum(len(a['data']) for a in record['assets'].values())
    if size>12*1024*1024:raise WebError('This page is too large to save.')
    with LOCK:
        PREVIEWS[token]=(time.monotonic()+1800,record,size);PREVIEW_BYTES+=size
        while PREVIEWS and (PREVIEW_BYTES>12*1024*1024 or len(PREVIEWS)>24):
            _,old=PREVIEWS.popitem(last=False);PREVIEW_BYTES-=old[2]
    record=dict(record,token=token)
    return record


def database(write=False):
    cfg=config()
    if not volume_ready(cfg):raise WebError('The archive drive is unavailable.')
    path=Path(cfg['root'])/'state/saved-pages.sqlite'
    if not write and not path.exists():return None
    db=sqlite3.connect(str(path) if write else 'file:'+urllib.parse.quote(str(path))+'?mode=ro',uri=not write,timeout=5)
    db.row_factory=sqlite3.Row
    if write:
        db.executescript('''PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS pages(id TEXT PRIMARY KEY,url TEXT UNIQUE,title TEXT,html TEXT,text TEXT,saved_at REAL);
CREATE TABLE IF NOT EXISTS images(id TEXT PRIMARY KEY,mime TEXT,data BLOB);
CREATE TABLE IF NOT EXISTS page_images(page_id TEXT,image_id TEXT,PRIMARY KEY(page_id,image_id));
CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value INTEGER);
INSERT OR IGNORE INTO metadata VALUES('revision',0);
CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(title,text,content=pages,content_rowid=rowid);
CREATE TRIGGER IF NOT EXISTS pages_ai AFTER INSERT ON pages BEGIN INSERT INTO pages_fts(rowid,title,text) VALUES(new.rowid,new.title,new.text); END;
CREATE TRIGGER IF NOT EXISTS pages_ad AFTER DELETE ON pages BEGIN INSERT INTO pages_fts(pages_fts,rowid,title,text) VALUES('delete',old.rowid,old.title,old.text); END;
CREATE TRIGGER IF NOT EXISTS pages_au AFTER UPDATE ON pages BEGIN INSERT INTO pages_fts(pages_fts,rowid,title,text) VALUES('delete',old.rowid,old.title,old.text); INSERT INTO pages_fts(rowid,title,text) VALUES(new.rowid,new.title,new.text); END;''')
    return db


def stats():
    try:
        db=database()
        if db is None:return {'count':0,'revision':0}
        with db:
            count=db.execute('SELECT count(*) FROM pages').fetchone()[0]
            revision=db.execute("SELECT value FROM metadata WHERE key='revision'").fetchone()[0]
        db.close();return {'count':count,'revision':revision}
    except (WebError,sqlite3.Error):return {'count':0,'revision':0}


def render(record,saved=False):
    esc=lambda value:html.escape(str(value),quote=True)
    return '<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="i3-url" content="'+esc(record['url'])+'"><meta name="i3-snapshot" content="'+esc(record.get('token',''))+'"><meta name="i3-saved" content="'+('true' if saved else 'false')+'"><title>'+esc(record['title'])+'</title><link rel="stylesheet" href="/i3nternet/web.css"></head><body><article><p class="origin">'+esc(urllib.parse.urlsplit(record['url']).hostname)+(' · Saved offline' if saved else ' · Live reader')+'</p><h1>'+esc(record['title'])+'</h1>'+record['html']+'</article></body></html>'


def save(token):
    with LOCK:
        cached=PREVIEWS.get(token)
        if not cached or cached[0]<time.monotonic():raise WebError('Reopen the page to save a fresh copy.')
        record=dict(cached[1])
    page_id=hashlib.sha256(record['url'].encode()).hexdigest()[:24]
    assets=[];body=record['html'];deadline=time.monotonic()+15
    # Reject a missing disk before downloading any optional page images.
    if not volume_ready(config()):raise WebError('The archive drive is unavailable.')
    for url in record['images'].values():
        src='/i3nternet/web-image?'+urllib.parse.urlencode({'url':url})
        if html.escape(src,quote=True) not in body:continue
        try:
            if time.monotonic()>deadline:raise WebError('Image capture budget reached')
            asset=record.get('assets',{}).get(url) or fetch(url,'image',wait=True);image_id=hashlib.sha256(asset['data']).hexdigest()
            assets.append((image_id,asset['mime'],asset['data']))
            replacement='/i3nternet/saved-image/'+image_id
        except WebError:replacement=''
        body=body.replace(html.escape(src,quote=True),replacement)
    with SAVE_LOCK:
        db=database(write=True)
        try:
            with db:
                db.execute('INSERT INTO pages VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,html=excluded.html,text=excluded.text,saved_at=excluded.saved_at',
                           (page_id,record['url'],record['title'],body,record['text'],time.time()))
                db.execute('DELETE FROM page_images WHERE page_id=?',(page_id,))
                for image_id,mime,data in assets:
                    db.execute('INSERT OR IGNORE INTO images VALUES(?,?,?)',(image_id,mime,data))
                    db.execute('INSERT OR IGNORE INTO page_images VALUES(?,?)',(page_id,image_id))
                db.execute('DELETE FROM images WHERE id NOT IN (SELECT image_id FROM page_images)')
                db.execute("UPDATE metadata SET value=value+1 WHERE key='revision'")
        finally:db.close()
    return {'id':page_id,'url':'/i3nternet/saved/'+page_id,'title':record['title'],'saved':True,'images':len(assets)}


def get(page_id):
    if not re.fullmatch(r'[a-f0-9]{24}',page_id):return None
    db=database()
    if db is None:return None
    try:
        row=db.execute('SELECT * FROM pages WHERE id=?',(page_id,)).fetchone()
        return dict(row) if row else None
    finally:db.close()


def find_url(value):
    """Look up saved metadata without fetching or returning page content."""
    url=normalize_url(value)
    db=database()
    if db is None:return None
    try:
        row=db.execute('SELECT id,url,title,saved_at FROM pages WHERE url=?',(url,)).fetchone()
        if not row:return None
        result=dict(row)
        result['originalUrl']=result.pop('url')
        result['url']='/i3nternet/saved/'+result['id']
        return result
    finally:db.close()


def image(image_id):
    if not re.fullmatch(r'[a-f0-9]{64}',image_id):return None
    db=database()
    if db is None:return None
    try:return db.execute('SELECT mime,data FROM images WHERE id=?',(image_id,)).fetchone()
    finally:db.close()


def search(query,start=0):
    empty={'items':[],'total':0,'start':start,'nextStart':start,'more':False}
    words=re.findall(r'\w+',query,flags=re.UNICODE)[:25]
    if not words:return empty
    expression=' AND '.join('"'+word+'"' for word in words)
    db=database()
    if db is None:return empty
    try:
        total=db.execute('SELECT count(*) FROM pages_fts WHERE pages_fts MATCH ?',(expression,)).fetchone()[0]
        rows=db.execute("SELECT p.id,p.url,p.title,snippet(pages_fts,1,'','',' … ',36) AS passage FROM pages_fts JOIN pages p ON p.rowid=pages_fts.rowid WHERE pages_fts MATCH ? ORDER BY bm25(pages_fts,5,1),p.id LIMIT 20 OFFSET ?",(expression,start)).fetchall()
        items=[{'title':r['title'],'url':'/i3nternet/saved/'+r['id'],'originalUrl':r['url'],'snippet':r['passage'],'source':'Saved pages','sourceId':'saved','category':'saved'} for r in rows]
        return {'items':items,'total':total,'start':start,'nextStart':start+len(items),'more':start+len(items)<total}
    finally:db.close()
