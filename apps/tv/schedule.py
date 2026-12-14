"""Durable daily cable lineups, live catalog reconciliation and explicit regeneration."""
from contextlib import contextmanager
import copy
import datetime as dt
import random
import secrets
import sqlite3
import json
import threading
from zoneinfo import ZoneInfo
from programming import build_series,film_feature,mixed_lineup

TZ=ZoneInfo('@@site.timezone@@')


def bounds(day):
    date=dt.date.fromisoformat(day)
    return (int(dt.datetime.combine(date,dt.time(),TZ).timestamp()),int(dt.datetime.combine(date+dt.timedelta(days=1),dt.time(),TZ).timestamp()))


def lineup(items,start,end,rng,carry=None):
    output=[];cursor=start
    if carry and carry['start']<start<carry['end']:output.append(carry);cursor=carry['end']
    groups={}
    for item in items:groups.setdefault(item.get('show') or item['key'],[]).append(item)
    bags={};order=[];last=None
    while cursor<end and groups:
        if not order:
            order=list(groups);rng.shuffle(order)
            if len(order)>1 and order[-1]==last:order[0],order[-1]=order[-1],order[0]
        group=order.pop();last=group
        if not bags.get(group):bags[group]=list(groups[group]);rng.shuffle(bags[group])
        item=bags[group].pop();duration=max(1,int(item['duration']))
        output.append({**item,'start':cursor,'end':cursor+duration,'id':str(cursor)+'-'+item['key']});cursor+=duration
    return output


class Schedules:
    def __init__(self,path,catalog):
        self.path=path;self.catalog=catalog;self.lock=threading.RLock();self.cache={}
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS days(day TEXT PRIMARY KEY,data TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS programming_state(channel TEXT PRIMARY KEY,data TEXT NOT NULL)')
    @contextmanager
    def db(self):
        connection=sqlite3.connect(self.path,timeout=30)
        try:
            with connection:yield connection
        finally:connection.close()
    def day(self,now):return dt.datetime.fromtimestamp(now,TZ).date().isoformat()
    def state(self,db,channel):
        row=db.execute('SELECT data FROM programming_state WHERE channel=?',(channel,)).fetchone()
        return json.loads(row[0]) if row else {}
    def channel(self,library,number,start,end,rng,state,carry):
        if library['kind']=='show':programs,state=build_series(library['items'],start,end,rng,state,carry,library['name']=='@@library.extra_series@@')
        elif library['kind']=='mixed':programs=mixed_lineup(library['items'],start,end,rng,carry)
        else:
            programs=lineup(library['items'],start,end,rng,carry)
            programs,state=film_feature(library,programs,start,end,rng,state,lineup)
        return {'id':library['id'],'number':number,'name':library['name'],'kind':library['kind'],'programs':programs},state
    def generate(self,db,day,libraries,baseline=None,carry_previous=True):
        start,end=bounds(day);yesterday=(dt.date.fromisoformat(day)-dt.timedelta(days=1)).isoformat()
        old=db.execute('SELECT data FROM days WHERE day=?',(yesterday,)).fetchone();previous={c['id']:c for c in json.loads(old[0])['channels']} if old else {}
        data={'date':day,'start':start,'end':end,'timezone':'@@site.timezone@@','channels':[],'programming_before':{},'catalog_keys':{}}
        for number,library in enumerate(libraries,1):
            key=library['id'];state=copy.deepcopy(baseline.get(key,{}) if baseline is not None else self.state(db,key));data['programming_before'][key]=copy.deepcopy(state)
            old_items=previous.get(key,{}).get('programs',[])
            channel,state=self.channel(library,number,start,end,random.Random(secrets.randbits(128)),state,old_items[-1] if old_items and carry_previous else None)
            data['channels'].append(channel);data['catalog_keys'][key]=[p['key'] for p in library['items']]
            db.execute('INSERT OR REPLACE INTO programming_state VALUES(?,?)',(key,json.dumps(state)))
        db.execute('INSERT OR REPLACE INTO days VALUES(?,?)',(day,json.dumps(data)));return data
    def get(self,now):
        day=self.day(now)
        with self.lock:
            if day in self.cache:return self.cache[day]
            with self.db() as db:
                row=db.execute('SELECT data FROM days WHERE day=?',(day,)).fetchone()
                data=json.loads(row[0]) if row else self.generate(db,day,self.catalog())
            self.cache[day]=data
            if len(self.cache)>3:self.cache.pop(next(iter(self.cache)))
            return data
    def sync(self,libraries,now):
        """Discover channels immediately without shuffling existing published programs."""
        with self.lock:
            original=self.get(now);data=copy.deepcopy(original);existing={c['id']:c for c in data['channels']};channels=[]
            data.setdefault('programming_before',{});data.setdefault('catalog_keys',{})
            with self.db() as db:
                for number,library in enumerate(libraries,1):
                    key=library['id']
                    if key in existing:
                        channel=existing[key];channel.update(number=number,name=library['name'],kind=library['kind'])
                    else:
                        state=self.state(db,key);data['programming_before'][key]=copy.deepcopy(state)
                        channel,state=self.channel(library,number,data['start'],data['end'],random.Random(secrets.randbits(128)),state,None)
                        db.execute('INSERT OR REPLACE INTO programming_state VALUES(?,?)',(key,json.dumps(state)))
                    data['catalog_keys'].setdefault(key,[p['key'] for p in library['items']]);channels.append(channel)
                data['channels']=channels
                if data!=original:db.execute('INSERT OR REPLACE INTO days VALUES(?,?)',(data['date'],json.dumps(data)))
            self.cache[data['date']]=data;return data
    def regenerate(self,libraries,now):
        """Replace a day atomically, restarting from its original story-state baseline."""
        with self.lock:
            old=self.get(now)
            with self.db() as db:data=self.generate(db,self.day(now),libraries,old.get('programming_before',{}),carry_previous=False)
            self.cache[data['date']]=data;return data
    def pending(self,libraries,now):
        data=self.get(now);previous={k for keys in data.get('catalog_keys',{}).values() for k in keys}
        return len({p['key'] for c in libraries for p in c['items']}-previous)
    def current(self,channel,now):
        c=next((c for c in self.get(now)['channels'] if c['id']==channel),None)
        if c is None:raise ValueError('Unknown channel')
        p=next((p for p in c['programs'] if p['start']<=now<p['end']),None)
        if p is None:raise ValueError('No playable programs in this library')
        return c,p


def public_guide(data,now):
    return {**{k:v for k,v in data.items() if k not in ('programming_before','catalog_keys','channels')},'now':now,
            'channels':[{**c,'programs':[{k:v for k,v in p.items() if k!='file'} for p in c['programs']]} for c in data['channels']]}
