"""Ordered series blocks and infrequent featured programming; no media rewriting."""
import copy
import re
import datetime as dt
from zoneinfo import ZoneInfo

TZ=ZoneInfo('@@site.timezone@@')


def number(value):
    try:return int(value or 0)
    except (ValueError,TypeError):return 0


def episode_order(item):return (number(item.get('season')),number(item.get('episode')),item['key'])


def series(items):
    groups={}
    for item in items:
        key=item.get('show_key') or item.get('show') or item['key']
        groups.setdefault(key,[]).append(item)
    for key,episodes in groups.items():
        regular=[e for e in episodes if number(e.get('season'))>0]
        groups[key]=sorted(regular or episodes,key=episode_order)
    return groups


def elapsed(day,previous):
    return (dt.date.fromisoformat(day)-dt.date.fromisoformat(previous)).days if previous else 100000


def feature(groups,day,anime,state,rng):
    date=dt.date.fromisoformat(day)
    if (date.month,date.day)==(12,24):
        for key,items in groups.items():
            holiday=[e for e in items if 'christmas' in e['title'].casefold()]
            if len(holiday)>=2:
                return dict(title='Christmas Eve Special',show=key,items=holiday[:4],hour=18,kind='christmas')
    if date.weekday()==2 and 8<=date.day<=14:
        pilots=[e for items in groups.values() for e in items if number(e.get('season'))==1 and number(e.get('episode'))==1]
        if len(pilots)>=2:
            rng.shuffle(pilots)
            return {'title':'Pilot Night: First Episodes','show':'pilots','items':pilots[:6 if anime else 4],'hour':19,'kind':'pilots'}
    # A single feature window each weekend, rather than an all-day takeover.
    if date.weekday()!=(5 if anime else 6):return None
    history=state.get('features',[])
    candidates=[k for k,v in groups.items() if len(v)>=4 and not any(e['show']==k and e['kind']!='christmas' and elapsed(day,e['day'])<14 for e in history)]
    if not candidates:return None
    # Prefer less recently featured shows; randomize among equally old ones.
    ages={k:elapsed(day,next((e['day'] for e in reversed(history) if e['show']==k),None)) for k in candidates}
    oldest=max(ages.values());key=rng.choice([k for k in candidates if ages[k]==oldest])
    name=groups[key][0].get('show') or groups[key][0]['title']
    return {'title':name+'-a-thon','show':key,'hour':14 if anime else 12,'kind':'marathon'}


def build_series(items,start,end,rng,state=None,carry=None,anime=False):
    state=copy.deepcopy(state or {});positions=state.setdefault('positions',{});state.setdefault('features',[]);state.setdefault('specials',{})
    groups=series(items);day=dt.datetime.fromtimestamp(start,TZ).date().isoformat();featured=feature(groups,day,anime,state,rng)
    event_at=int(dt.datetime.combine(dt.date.fromisoformat(day),dt.time(featured['hour']),TZ).timestamp()) if featured else end
    output=[];cursor=start;order=[];last=None;event_done=False
    if carry and carry['start']<start<carry['end']:output.append(carry);cursor=carry['end'];last=carry.get('show_key') or carry.get('show')
    def append(item,event=None):
        nonlocal cursor
        row={**item,'start':cursor,'end':cursor+max(1,int(item['duration'])),'id':str(cursor)+'-'+item['key']}
        if event:row['event']=event
        output.append(row);cursor=row['end']
    def position(key):
        record=positions.get(key,{})
        return next((i for i,e in enumerate(groups[key]) if e['key']==record.get('next')),number(record.get('index'))%len(groups[key]))
    def ordered(key,count,event=None):
        index=position(key);stop=min(len(groups[key]),index+count)
        if stop>index:stop=multipart_end(groups[key],stop-1)
        available=groups[key][index:stop];used=0;block_start=cursor
        for item in available:
            if cursor>=end:break
            if not event and not event_done and cursor>=event_at and (used==0 or multipart_end(groups[key],index+used-1)<=index+used):break
            append(item,event);used+=1;next_index=(index+used)%len(groups[key]);positions[key]={'next':groups[key][next_index]['key'],'index':next_index}
            if event and cursor-block_start>=4*3600 and multipart_end(groups[key],index+used-1)<=index+used:break
    while cursor<end and groups:
        if featured and not event_done and cursor>=event_at:
            event_done=True;key=featured['show'];event_start=cursor
            if featured.get('items'):
                # Curated later-season specials must not skip the regular story cursor.
                for item in featured['items']:
                    if cursor>=end:break
                    append(item,featured['title'])
            else:
                ordered(key,14 if anime else 8,featured['title'])
            if cursor>event_start:
                state['features'].append({'day':day,'show':key,'kind':featured['kind'],'title':featured['title']})
                state['features']=state['features'][-40:]
                if featured['kind'] =='christmas':state['specials'][featured['kind']]=day
            last=key;continue
        if not order:
            order=list(groups);rng.shuffle(order)
            if len(order)>1 and order[-1]==last:order[0],order[-1]=order[-1],order[0]
        key=order.pop()
        if key==last and len(groups)>1:
            alternative=next((i for i,k in enumerate(order) if k!=last),None)
            if alternative is not None:order[alternative],key=key,order[alternative]
        ordered(key,rng.choice([2,3]));last=key
    return output,state


def multipart_end(items,index):
    """Keep explicitly numbered multipart episodes together inside ordered blocks."""
    title=items[index]['title']
    match=re.match(r'^(.*?)(?:\s*\((\d+)\)|\s*[-:]?\s*part\s+(\d+))\s*$',title,re.I)
    if not match:return index+1
    prefix=match[1].strip().casefold();part=int(match[2] or match[3]);end=index+1
    while end<len(items):
        other=re.match(r'^(.*?)(?:\s*\((\d+)\)|\s*[-:]?\s*part\s+(\d+))\s*$',items[end]['title'],re.I)
        if not other or other[1].strip().casefold()!=prefix or int(other[2] or other[3])!=part+1:break
        part+=1;end+=1
    return end


def franchise_key(title):
    title=re.sub(r'^the\s+','',title.strip(),flags=re.I)
    title=re.split(r':|\s+and(?:\s+the)?\s+',title,maxsplit=1,flags=re.I)[0]
    title=re.sub(r'\s+(?:(?:vol(?:ume)?\.?|part|chapter)\s*)?(?:\d+|ii|iii|iv|v)\s*$','',title,flags=re.I)
    return title.strip().casefold()


def film_feature(library,rows,start,end,rng,state,fill):
    """Data-driven release-order franchise features, without a hard-coded movie list."""
    day=dt.datetime.fromtimestamp(start,TZ).date();weekday=4 if library['name'] in ('@@library.extra_series@@','@@library.extra_films@@') else 5
    if day.weekday()!=weekday:return rows,state
    families={}
    for item in library['items']:
        if number(item.get('year')):families.setdefault(franchise_key(item['title']),[]).append(item)
    state=copy.deepcopy(state or {});history=state.setdefault('film_features',{})
    choices=[k for k,v in families.items() if len(v)>=2 and elapsed(day.isoformat(),history.get(k))>=21]
    if not choices:return rows,state
    family=rng.choice(choices);movies=sorted(families[family],key=lambda p:(p.get('released') or str(number(p.get('year')))+'-01-01',p['title']))[:3]
    desired=int(dt.datetime.combine(day,dt.time(18),TZ).timestamp());prefix=[p for p in rows if p['start']<desired]
    cursor=prefix[-1]['end'] if prefix else start
    if cursor>=end:return rows,state
    event=movies[0]['title'].split(':',1)[0]+' · Franchise Night'
    for movie in movies:
        if cursor>=end:break
        prefix.append({**movie,'start':cursor,'end':cursor+movie['duration'],'id':str(cursor)+'-'+movie['key'],'event':event});cursor=prefix[-1]['end']
    if cursor<end:prefix.extend(fill(library['items'],cursor,end,rng))
    history[family]=day.isoformat();return prefix,state


def mixed_lineup(items,start,end,rng,carry=None):
    pools={k:[p for p in items if p.get('media_kind')==k] for k in ['movie','episode']};bags={};rows=[];cursor=start;last=None
    if carry and carry['start']<start<carry['end']:rows.append(carry);cursor=carry['end'];last=carry['key']
    while cursor<end and any(pools.values()):
        kinds=['episode']*rng.choice([2,3])+['movie'] if all(pools.values()) else [next(k for k,v in pools.items() if v)]
        for kind in kinds:
            if cursor>=end:break
            if not bags.get(kind):
                bags[kind]=list(pools[kind]);rng.shuffle(bags[kind])
                if len(bags[kind])>1 and bags[kind][-1]['key']==last:bags[kind][0],bags[kind][-1]=bags[kind][-1],bags[kind][0]
            item=bags[kind].pop();rows.append({**item,'start':cursor,'end':cursor+item['duration'],'id':str(cursor)+'-'+item['key']});cursor=rows[-1]['end'];last=item['key']
    return rows
