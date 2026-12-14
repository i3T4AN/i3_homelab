"""Durable whole-lab generations; capture is checkpointed, publication is atomic."""
import json
import secrets
import time

KEY='lab_generations'
def load(db):
    row=db.execute('SELECT value FROM settings WHERE key=?',(KEY,)).fetchone()
    return json.loads(row[0]) if row else {'latest':None,'previous':None,'pending':None,'cleanup':False}
def save(db,state):
    state['revision']=state.get('revision',0)+1
    db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(KEY,json.dumps(state)))
def begin(db,jobs,automation_day=None):
    s=load(db)
    if s['pending']:raise ValueError('A full-lab generation is already in progress')
    s['pending']={'id':secrets.token_hex(12),'created':time.time(),'jobs':jobs,'sources':{}}
    if automation_day is not None:s['pending']['automation_day']=automation_day
    save(db,s)
def accept(db,row,result,devices):
    s=load(db);pending=s['pending'];ident=row['device']
    entry={k:result.get(k) for k in ['snapshot','inventory_path','inventory_sha256','warnings']}
    entry.update(job=row['id'],status=result['status'])
    usable=result['status']=='success' or (result['status']=='partial' and result.get('data_complete') is True)
    in_batch=pending and pending['jobs'].get(ident)==row['id']
    if in_batch:
        if not usable:
            pending['blocked']=True
            pending.setdefault('failed',{})[ident]=entry
            s['cleanup']=False;save(db,s);return
        else:
            pending['sources'][ident]=entry
            pending.get('failed',{}).pop(ident,None)
            if set(pending['sources'])==set(devices):
                pending['completed']=time.time()
                if pending.get('automation_day'):
                    # Individual refreshes replace sources[*], not this publication evidence.
                    pending['weekly_status']={key:value['status'] for key,value in pending['sources'].items()}
                    pending['weekly_media']=pending['sources'].get('media')
                s['previous']=s['latest'];s['latest']=pending;s['pending']=None;s.pop('bootstrap',None)
    elif usable:
        if s['latest'] is None:
            seed=s.setdefault('bootstrap',{'id':secrets.token_hex(12),'created':time.time(),'sources':{}})
            seed['sources'][ident]=entry
            if set(seed['sources'])==set(devices):s['latest']=s.pop('bootstrap')
        else:s['latest']['sources'][ident]=entry
    s['cleanup']=True;save(db,s)
def retained(state,ident):
    normal={g['sources'][ident]['snapshot'] for g in [state['latest'],state['previous'],state['pending'],state.get('bootstrap')]
            if g and ident in g['sources']}
    if ident=='media':
        normal.update(g['weekly_media']['snapshot'] for g in (state['latest'],state['previous'])
                      if g and g.get('weekly_media'))
    return normal

def completed_at(db,state):
    """Full-batch completion stays fixed when individual sources are updated."""
    latest=state.get('latest')
    if not latest:return None
    if latest.get('completed'):return latest['completed']
    jobs=list(latest.get('jobs',{}).values())
    if not jobs:return None
    times=[db.execute('SELECT finished FROM jobs WHERE id=?',(job,)).fetchone() for job in jobs]
    return max(row[0] for row in times) if all(row and row[0] for row in times) else None
