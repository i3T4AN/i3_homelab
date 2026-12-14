"""Plex discovery and a genuinely rated, balanced best-of pool."""
import math
from pathlib import Path


def score(node):
    for field in ['audienceRating','rating']:
        try:
            value=float(node.get(field,''))
            if 0<value<=10:return value,'audience' if field=='audienceRating' else 'critic'
        except (TypeError,ValueError):pass
    return None,None


def page(plex,key,kind):
    start=0
    while True:
        tree=plex('/library/sections/'+key+'/all?type='+kind+'&X-Plex-Container-Start='+str(start)+'&X-Plex-Container-Size=500')
        records=list(tree);records=[r for r in records if r.tag in ('Video','Directory')]
        yield from records;start+=len(records)
        if not records or start>=int(tree.get('totalSize',tree.get('size','0'))):break


def top_pool(items):
    chosen=[]
    for kind,limit in [('movie',24),('episode',100)]:
        rated=[i for i in items if i.get('media_kind')==kind and i.get('rating') is not None]
        rated.sort(key=lambda i:(-i['rating'],i.get('show',''),i['title']))
        count=min(limit,max(1,math.ceil(len(rated)*.2)))
        chosen.extend([i for i in rated if i['rating']>=8.0][:count])
    return chosen


def discover(plex,media_root):
    order={'@@library.films@@':0,'@@library.collection@@':1,'@@library.extra_films@@':2,'@@library.extra_series@@':3,'@@library.series@@':4}
    libraries=sorted(plex('/library/sections').findall('Directory'),key=lambda s:(order.get(s.get('title'),5),s.get('title','')))
    output=[];all_items=[];seen=set();media_root=Path(media_root).resolve()
    for library in libraries:
        kind=library.get('type')
        if kind not in ('movie','show'):continue
        key=library.get('key');show_ratings={}
        if kind=='show':
            for show in page(plex,key,'2'):show_ratings[show.get('ratingKey')]=score(show)
        entries=[]
        for v in page(plex,key,'1' if kind=='movie' else '4'):
            if v.tag!='Video':continue
            part=v.find('Media/Part');duration=int(v.get('duration','0'))//1000
            if part is None or duration<=0:continue
            file=Path(part.get('file','')).resolve()
            if not file.is_relative_to(media_root) or not file.is_file():continue
            rating,source=score(v)
            if rating is None and kind=='show':
                rating,source=show_ratings.get(v.get('grandparentRatingKey'),(None,None))
                if source:source='series '+source
            item={'key':v.get('ratingKey'),'title':v.get('title','Untitled'),'show':v.get('grandparentTitle',''),'show_key':v.get('grandparentRatingKey'),
                  'season':v.get('parentIndex'),'episode':v.get('index'),'year':v.get('year'),'released':v.get('originallyAvailableAt',''),'duration':duration,'file':str(file),
                  'rating':rating,'rating_source':source,'media_kind':'episode' if kind=='show' else 'movie'}
            entries.append(item)
            if item['key'] not in seen:all_items.append(item);seen.add(item['key'])
        output.append({'id':key,'name':library.get('title'),'kind':kind,'items':entries})
    output.append({'id':'misc','name':'Misc','kind':'mixed','items':top_pool(all_items)})
    return output
