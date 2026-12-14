"""Authenticated dashboard controls. Caller holds the store lock."""
import json
from datetime import datetime
import planning
from engine import require, cron, due, ZONE, telegram_steps

SCHEMA="""
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE IF NOT EXISTS versions(flow TEXT,rev INTEGER,body TEXT,PRIMARY KEY(flow,rev));
DROP TABLE IF EXISTS approvals;
DROP TABLE IF EXISTS alerts;
DROP TABLE IF EXISTS snoozes;
"""
OPS={'settings','overview','versions','inspect','step','draft','validate'}


def manage(store,data,source):
    from engine import validate
    db=store.db
    op=data['op']
    ident=data.get('id','')
    require(isinstance(ident,str),'Invalid workflow')
    if op=='validate':
        validate(data.get('flow'))
        return True
    if op=='inspect':
        return store.outputs.get(data.get('run'),{})
    if op=='versions':
        return [dict(rev=r[0],flow=telegram_steps(json.loads(r[1]))) for r in db.execute(
            'SELECT rev,body FROM versions WHERE flow=? ORDER BY rev DESC LIMIT 20',(ident,))]
    if op=='draft' and 'flow' not in data:
        return telegram_steps(json.loads(store.setting('draft') or 'null'))
    if op=='overview':
        date=datetime.now(ZONE)
        output={}
        for f in store.all():
            rows=db.execute("SELECT status,finished-started FROM runs WHERE flow=? AND finished IS NOT NULL ORDER BY id DESC LIMIT 40",(f['id'],)).fetchall()
            streak=0
            for r in rows:
                if r[0]!='failed':break
                streak+=1
            output[f['id']]=dict(count=len(rows),failures=streak,duration=rows[0][1] if rows else None,
                success=round(sum(r[0]=='success' for r in rows)*100/len(rows)) if rows else None,
                dates=planning.calendar(f,date,cron,due) if f['enabled'] else [],error=store.setting('error.'+f['id']))
        return dict(flows=output,pause=store.setting('pause'),maintenance=store.setting('maintenance'),
                    retention=store.setting('retention') or '300')
    require(source=='browser' and data.get('confirm') is True,'Use the authenticated i3mation dashboard')
    if op=='draft':
        db.execute("INSERT OR REPLACE INTO settings VALUES('draft',?)",
                   (json.dumps(telegram_steps(data['flow'])),))
    elif op=='settings':
        key=data.get('key')
        value=data.get('value')
        require((key in ('pause','maintenance') and value in ('yes','no')) or
                (key=='retention' and value in ('100','300','500','1000')),'Invalid setting')
        db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(key,value))
    elif op=='step':
        job=store.jobs.get(data.get('run'))
        require(job and job.debug,'No preview waiting')
        job.advance=True
        job.wake.notify_all()
    return True
