"""Persistent definitions and durable per-minute claims for a single scheduler."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import hashlib
import hmac
import logging
import re
import secrets
import sqlite3
import threading
import time
import uuid
import planning, management, actions, engine, telegram_bot
from engine import lapi

from engine import cron, DEVICES, DIAGNOSTICS, FIELDS, COMPARE, OPS, RESTART, ZONE, due, local_commands, execute, require, validate


HISTORY_CLEANUP = 'telegram-only-history-v1'


def job_log(lines):
    """Drop legacy delivery receipts while preserving workflow state and errors."""
    kept=[]
    for line in lines:
        if not isinstance(line,str):
            continue
        match=re.match(r'^\d+ · (notify|inbox|monitor)  (.*)$',line,re.S)
        if match and match[1] in ('notify','inbox'):
            if match[2] not in ('failed',) and not match[2].startswith('Caught '):
                continue
        elif match and match[1]=='monitor':
            line=re.sub(r'; (?:no alert due|no notification sent|Telegram accepted the message\.|'
                        r'Email relay accepted the alert; SMS delivery is not confirmed)$','',line)
        kept.append(line)
    return kept


class Stopped(Exception):
    pass


class Job:
    """Coordinate block boundaries and interruptible waits with the scheduler lock."""
    def __init__(self, lock):
        self.wake = threading.Condition(lock)
        self.state = "queued"
        self.step = ""
        self.log = []
        self.future = None
        self.debug=self.advance=False
        self.approval=None

    def checkpoint(self, n, kind):
        with self.wake:
            self.step = f"{n} · {kind}"
            self.wait(0)
            if self.debug:
                self.state='stepping'
                while not self.advance and self.state=='stepping':self.wake.wait()
                self.wait(0)
                self.advance=False
                self.state='running'

    def wait(self, seconds):
        with self.wake:
            while True:
                if self.state == "stopping":
                    raise Stopped()
                if self.state == "paused":
                    self.wake.wait()
                elif seconds <= 0:
                    return
                else:
                    start = time.monotonic()
                    self.wake.wait(seconds)
                    seconds -= time.monotonic()-start


class Runtime:
    def __init__(self,store,ident,name):
        self.store,self.ident,self.name=store,ident,name

    def state(self,key,value=None):
        with self.store.lock,self.store.db as db:
            if value is None:
                row=db.execute("SELECT value FROM variables WHERE flow=? AND key=?",(self.ident,key)).fetchone()
                return json.loads(row[0]) if row else None
            db.execute("INSERT OR REPLACE INTO variables VALUES(?,?,?)",(self.ident,key,json.dumps(value)))

    def capture(self,key,value):
        if hasattr(self,'outputs') and len(json.dumps(value))<32000:self.outputs[key]=value

    def acknowledge(self,key):
        with self.store.lock,self.store.db as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)",("ack."+key,str(int(time.time()))))
        return dict(acknowledged=key,scope="i3mation")

    def variable(self,step,value=engine.MISSING,*,fallback=None):
        scope='shared' if step.get('global') else self.ident
        key='var.'+step['key']
        with self.store.lock,self.store.db as db:
            if value is engine.MISSING:
                row=db.execute("SELECT value FROM variables WHERE flow=? AND key=?",(scope,key)).fetchone()
                return json.loads(row[0]) if row else fallback
            data=json.dumps(value,allow_nan=False)
            require(len(data)<=12000,"Persistent value is too large")
            db.execute("INSERT OR REPLACE INTO variables VALUES(?,?,?)",(scope,key,data))
            return value

    def counter(self,step,preview):
        with self.store.lock:
            mode=step['operation']
            if mode=='reset':
                value=0
            else:
                old=self.variable(step,fallback=0)
                require(type(old) is int or (isinstance(old,str) and re.fullmatch(r"-?\d+",old)),
                        "Counter key holds a non-integer value; reset it or use a different key")
                amount=int(step['amount'])
                value=int(old)+(amount if mode=='increment' else -amount)
                require(abs(value)<10**18,"Counter out of range")
            if not preview:self.variable(step,value)
            return value

    def workflow(self,step,preview):
        target=step["target"]
        if step["operation"]=="latest":
            rows=self.store.request(dict(op="history",id=target),"child")
            return rows[0] if rows else {}
        require(target!=self.ident,"Cannot toggle this workflow")
        with self.store.lock:
            row=self.store.db.execute("SELECT rev FROM flows WHERE id=?",(target,)).fetchone()
            require(row,"Workflow missing")
            if preview:return "Would "+step["operation"]
            return self.store.request(dict(op="toggle",id=target,rev=row[0],enabled=step["operation"]=="enable",confirm=True),"child")

    def child(self,target,kind):
        ident,rev=target.split(":")
        with self.store.lock:
            row=self.store.db.execute("SELECT body FROM flows WHERE id=? AND rev=?",(ident,int(rev))).fetchone()
            require(row and ident!=self.ident,"Child changed or missing. Select it again.")
            child=json.loads(row[0])
            opt=child.get("options",{})
            require(not child["cron"] and not child["enabled"] and not opt.get("watch") and not opt.get("extra"),
                    "Choose a disabled manual workflow")
            if kind=="call":
                allowed=actions.SAFE|{"query","if","if_else","else","end_if","for_each","repeat","until",
                                      "end_for","set","note","return","recall","report","search"}
                require(any(s["type"]=="return" and not s.get("disabled") for s in child["steps"])
                        and all(s["type"] in allowed for s in child["steps"]),
                        "Use a manual read-only function with Return")
            else:
                require(all(s["type"]!="launch" for s in child["steps"]),"Choose a manual workflow without child actions")
        return ident,child

    def invoke(self,target,text,sleep,checkpoint,preview=False):
        ident,child=self.child(target,"call")
        rt=Runtime(self.store,ident,child['name'])
        rt.input=text
        execute(child,[],preview=preview,runtime=rt,sleep=sleep,checkpoint=checkpoint)
        require(hasattr(rt,'returned'),"Function did not return a result on this path")
        return rt.returned

    def launch(self,target,preview=False):
        with self.store.lock,self.store.db:
            ident,child=self.child(target,"launch")
            if preview:return {"preview":True,"workflow":child["name"],"queued":False}
            return self.store.start(ident,child,"child")



class Store:
    def __init__(self, path, run=execute):
        self.jobs = {}
        self.run = run
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.pool = ThreadPoolExecutor(4)
        self.probes=ThreadPoolExecutor(2)
        self.outputs={}
        self.watching=set()
        self.starting=True
        self.pending={}
        self.db.executescript(management.SCHEMA)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS variables(flow TEXT,key TEXT,value TEXT,PRIMARY KEY(flow,key));
            CREATE TABLE IF NOT EXISTS flows(id TEXT PRIMARY KEY,rev INTEGER,body TEXT,slot TEXT);
            CREATE TABLE IF NOT EXISTS observations(flow TEXT,n INTEGER,digest TEXT,PRIMARY KEY(flow,n));
            CREATE TABLE IF NOT EXISTS cooldowns(flow TEXT,n INTEGER,key TEXT,stamp REAL,PRIMARY KEY(flow,n,key));
            CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY,flow TEXT,name TEXT,
              source TEXT,started INTEGER,finished INTEGER,status TEXT,log TEXT);
            CREATE TABLE IF NOT EXISTS parked(run INTEGER PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS bot_updates(id INTEGER PRIMARY KEY, seen INTEGER);
            UPDATE runs SET status='interrupted',finished=strftime('%s','now')
                WHERE status='running' AND id NOT IN (SELECT run FROM parked);
        """)

        self.migrate_telegram()
        self.migrate_watchdog_defaults()
        self.restore_waiting()

    def park(self,job,receipt,nonce,message):
        run,ident,flow,_=job.args
        pc,count,values,memory,reads=job.rt.resume
        state=dict(flow=flow,log=job.log,step=job.step,receipt=vars(receipt) if receipt else None,nonce=nonce,
                   message=message,pc=pc,count=count,values=values,reads=reads,
                   memory=[[list(k),v] for k,v in memory.items()],
                   cooldowns=getattr(job.rt,'pending_cooldowns',[]))
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO parked VALUES(?,?)',
                            (run,json.dumps(state,allow_nan=False)))
        job.approval=(receipt,nonce) if receipt else None
        job.message=message

    def restore_waiting(self):
        rows=self.db.execute("SELECT run,flow,data FROM parked JOIN runs ON id=run WHERE status='running'")
        for run,ident,data in rows.fetchall():
            try:
                s=json.loads(data)
                flow=s['flow']
                validate(flow)
                job=Job(self.lock)
                job.state='waiting'
                job.args=(run,ident,flow,False)
                job.step,job.log,job.message=s['step'],s['log'],s['message']
                if s['receipt']:job.approval=(telegram_bot.ApprovalMessage(**s['receipt']),s['nonce'])
                job.rt=Runtime(self,ident,flow['name'])
                job.rt.event=s['values'].get('event',{})
                job.rt.outputs={}
                job.rt.pending_cooldowns=s['cooldowns']
                job.rt.resume=(s['pc'],s['count'],s['values'],{tuple(k):v for k,v in s['memory']},s['reads'])
                self.jobs[run]=job
            except (ValueError,TypeError,IndexError,KeyError):
                logging.error("Cannot restore Telegram request %s",run)
                with self.db:
                    self.db.execute("DELETE FROM parked WHERE run=?",(run,))
                    self.db.execute("UPDATE runs SET status='interrupted',finished=? WHERE id=?",(int(time.time()),run))

    def telegram_trigger(self, command, args, revision=None):
        with self.lock,self.db:
            matches=[f for f in self.all() if f['enabled'] and f['cron']=='telegram:'+command]
            if len(matches)!=1:return 'No enabled match. Open /automations.'
            flow=matches[0]
            ident,rev=flow.pop('id'),flow.pop('rev')
            if revision and revision!=(ident,rev):return 'Automation changed. Open /automations.'
            if self.setting('maintenance')=='yes' or self.setting('pause')=='yes':return 'Automation starts are paused.'
            if self.busy(ident):return 'Already running. See /jobs.'
            result=self.dispatch(ident,flow,'telegram',dict(command=command,args=args))
            return 'Started '+flow['name']+' · #'+str(result['run']) if result else 'Outside the allowed time window.'

    def unique_command(self,flow,ident):
        if flow['enabled'] and flow['cron'].startswith('telegram:'):
            require(not any(f['id']!=ident and f['enabled'] and f['cron']==flow['cron'] for f in self.all()),
                    'Telegram command already enabled on another automation')

    def migrate_watchdog_defaults(self):
        """Keep existing schedules and intent; expose former fixed settings."""
        identity="configurable-check-defaults-v1"
        with self.db:
            if self.setting(identity):return
            variants={
                "Backup verification":{"require_this_week":True},
                "Storage watchdog":{"target":"all","threshold":85},
                "Service recovery":{"target":"all"},
                "Device offline":{"include_unknown":True},
                "Temperature watchdog":{"target":"all","threshold":85},
                "Update inventory":{"only_changes":False},
                "Backup capacity forecast":{"only_low":False},
                "Offline library refresh":{"allow_network":True},
            }
            for row in self.db.execute("SELECT id,rev,body FROM flows").fetchall():
                f=json.loads(row["body"])
                if len(f.get("steps",[]))!=1:continue
                step=f["steps"][0]
                name=step.get("name")
                if step.get("type")!="check" or name not in variants or "config" in step:continue
                # Only update the existing named presets; don't guess at custom workflows.
                if f.get("name")!=name:continue
                old=row["body"]
                step["config"]=json.dumps(variants[name],separators=(",",":"))
                if name=="Service recovery":f["name"]="Service recovery advisory"
                validate(f)
                self.db.execute("INSERT OR IGNORE INTO versions VALUES(?,?,?)",(row["id"],row["rev"],old))
                self.db.execute("UPDATE flows SET body=?,rev=rev+1 WHERE id=?",(json.dumps(f),row["id"]))
            self.db.execute("INSERT INTO settings VALUES(?,?)",(identity,"yes"))

    def migrate_telegram(self):
        with self.db:
            for table in ("flows","versions"):
                for row_id,body in self.db.execute("SELECT rowid,body FROM "+table).fetchall():
                    flow=json.loads(body)
                    normalized=engine.telegram_steps(flow)
                    if normalized!=flow:
                        self.db.execute("UPDATE "+table+" SET body=? WHERE rowid=?",
                                        (json.dumps(normalized),row_id))
            draft=self.setting('draft')
            if draft:
                flow=json.loads(draft)
                normalized=engine.telegram_steps(flow)
                if normalized!=flow:
                    self.db.execute("UPDATE settings SET value=? WHERE key='draft'",(json.dumps(normalized),))
            if not self.setting(HISTORY_CLEANUP):
                for run,body in self.db.execute("SELECT id,log FROM runs").fetchall():
                    lines=json.loads(body)
                    cleaned=job_log(lines)
                    if cleaned!=lines:
                        self.db.execute("UPDATE runs SET log=? WHERE id=?",(json.dumps(cleaned),run))
                self.db.execute("INSERT INTO settings VALUES(?,?)",(HISTORY_CLEANUP,"yes"))

    def setting(self,key):
        row=self.db.execute("SELECT value FROM settings WHERE key=?",(key,)).fetchone()
        return row[0] if row else ""

    def shared(self,key):
        return Runtime(self,'shared','').state('var.'+key)

    def dispatch(self,ident,flow,source,event=None):
        if self.setting('pause')=='yes' or (source!='schedule' and not planning.allowed(flow,datetime.now(ZONE))):return
        if self.setting('maintenance')=='yes' and any(s['type'] in ('monitor','notify','approve','restart','launch','workflow')
                or s.get('name')=='Service recovery' for s in flow['steps']):return
        if self.busy(ident) and flow.get('options',{}).get('overlap')=='queue':
            self.pending[ident]=(flow,source,event)
            return
        return self.start(ident,flow,source,event=event)

    def all(self):
        return [dict(json.loads(r["body"]), id=r["id"], rev=r["rev"])
                for r in self.db.execute("SELECT * FROM flows ORDER BY rowid DESC")]

    def request(self, data, source):
        with self.lock, self.db:
            op = data.get("op")
            if op in management.OPS:return management.manage(self,data,source)
            if op=="webhook":
                require(source=="LAPI" and data.get("confirm") is True,"Use an authenticated webhook")
                row=self.db.execute("SELECT body FROM flows WHERE id=?",(data.get("id"),)).fetchone()
                require(row,"Unknown webhook")
                f=json.loads(row[0])
                require(f["enabled"] and f["cron"]=="webhook","Webhook disabled")
                return self.dispatch(data["id"],f,"webhook",data.get("event",{})) or {"queued_or_suppressed":True}
            if op == "catalog":
                import lab_blocks, checks
                return dict(services=engine.services.READS+engine.services.WRITES,
                            check_options=checks.OPTION_SCHEMA, monitor_options=engine.monitors.option_schema(),
                            thermal_sensors=planning.thermal_catalog(),
                            service_options=getattr(engine.services,"options",lambda:{})(),
                            connection_options=getattr(engine.services,"connection_options",lambda:{})(),
                            optional_fields={k:sorted(v) for k,v in engine.OPTIONAL_FIELDS.items()},
                            watches=planning.WATCHES,transforms=actions.TRANSFORMS,checks=list(checks.SCHEDULES),lab_options=lab_blocks.options(), devices=DEVICES, diagnostics=DIAGNOSTICS, local=sorted(local_commands()), queries=OPS, restart=RESTART, zone=ZONE.key, blocks=FIELDS,
                            comparisons=list(COMPARE), command="lapi lab health | get pi.state",
                            example={"name":"Pi check","cron":"0 8 * * *","enabled":False,
                                     "steps":[{"type":"query","target":"pi","op":"status","as":"pi"},
                                              {"type":"note","text":"Pi is {{pi.state}}"}]})
            if op == "list":
                return self.all()
            if op == "results":
                rows = self.db.execute("""SELECT * FROM runs WHERE id IN
                    (SELECT max(runs.id) FROM runs JOIN flows ON runs.flow=flows.id GROUP BY flow)""")
                output = {}
                for row in rows:
                    job = self.jobs.get(row["id"])
                    log = job.log if job else json.loads(row["log"])
                    output[row["flow"]] = dict(id=row["id"], started=row["started"],
                        status=job.state if job else row["status"], output=log[-1][:800] if log else "")
                return output
            if op in ("history", "jobs"):
                ident = data.get("id", "")
                require(isinstance(ident, str), "Invalid ID")
                rows = self.db.execute("""SELECT * FROM runs WHERE (?='' OR flow=?)
                    AND (?='history' OR status='running')
                    ORDER BY (status='running') DESC, id DESC LIMIT 40 + (SELECT count(*) FROM parked)""", (ident, ident, op))
                result = []
                for row in rows:
                    item = dict(row)
                    job = self.jobs.get(row["id"])
                    if job:
                        item.update(status=job.state, step=job.step, log=job.log.copy())
                    else:
                        item["log"] = json.loads(row["log"])
                    result.append(item)
                return result
            if op in ("pause", "resume", "stop", "send"):
                require(data.get("confirm") is True, "Confirm the action")
                if op == "send":
                    step = {"type":"send", "target":data.get("target"), "command":data.get("command"), "as":"output"}
                    flow = {"name":"Device command", "steps":[step], "enabled":False, "cron":""}
                    validate(flow)
                    flow["name"] = step["target"]+" · "+step["command"]
                    return self.start("send-"+step["target"], flow, source)
                return self.control(data.get("run"), op)
            require(op in ("save", "delete", "run", "preview", "toggle"), "Unknown operation")
            ident = data.get("id")
            require(isinstance(ident, str) or ident is None, "Invalid ID")
            if op == "preview":
                flow=engine.telegram_steps(data.get("flow"))
                validate(flow)
                return self.start("preview", flow, source+" test", True,debug=data.get("debug") is True)
            require(data.get("confirm") is True, "Confirm the change")
            if ident is not None:
                row = self.db.execute("SELECT * FROM flows WHERE id=?", (ident,)).fetchone()
                require(row and row["rev"] == data.get("rev"), "Automation changed. Reload before continuing.")
                if op in ("toggle","save"):
                    self.db.execute("INSERT OR IGNORE INTO versions VALUES(?,?,?)",(ident,row["rev"],row["body"]))
                    self.db.execute("DELETE FROM versions WHERE flow=? AND rev<?",(ident,row["rev"]-19))
                if op == "toggle":
                    flow = json.loads(row["body"])
                    enabled = data.get("enabled")
                    require(type(enabled) is bool and (flow["cron"] or flow.get("options",{}).get("watch") or flow.get("options",{}).get("extra")), "Choose a schedule in Builder first")
                    flow["enabled"] = enabled
                    if enabled:
                        validate(flow)
                        self.unique_command(flow,ident)
                    self.db.execute("UPDATE flows SET rev=rev+1,body=? WHERE id=?", (json.dumps(flow), ident))
                    return dict(id=ident, rev=row["rev"]+1, enabled=enabled)
                require(not self.busy(ident), "This automation is running")
            if op == "save":
                flow = engine.telegram_steps(data.get("flow"))
                validate(flow)
                self.unique_command(flow,ident)
                body = json.dumps(flow)
                if ident is None:
                    require(len(self.all()) < 100, "Limit of 100 automations")
                    ident, rev = uuid.uuid4().hex, 1
                    self.db.execute("INSERT INTO flows VALUES(?,?,?,NULL)", (ident, rev, body))
                else:
                    if flow["steps"] != json.loads(row["body"])["steps"]:
                        self.db.execute("DELETE FROM observations WHERE flow=?", (ident,))
                        self.db.execute("DELETE FROM cooldowns WHERE flow=?", (ident,))
                    rev = row["rev"] + 1
                    self.db.execute("UPDATE flows SET rev=?,body=? WHERE id=?", (rev, body, ident))
                return dict(id=ident, rev=rev)
            require(ident, "Choose an automation")
            if op == "delete":
                self.db.execute("DELETE FROM cooldowns WHERE flow=?", (ident,))
                self.db.execute("DELETE FROM observations WHERE flow=?", (ident,))
                self.db.execute("DELETE FROM variables WHERE flow=?",(ident,))
                self.db.execute("DELETE FROM versions WHERE flow=?",(ident,))
                self.db.execute("DELETE FROM flows WHERE id=?", (ident,))
                return {"deleted": ident}
            return self.start(ident, json.loads(row["body"]), source)

    def telegram_decide(self, run_id, nonce, decision, owner, bot, message_id):
        """Private callback entry point; not reachable through request()/HTTP."""
        with self.lock,self.db:
            job=self.jobs.get(run_id) if type(run_id) is int else None
            if not job or job.state!="waiting":
                return "inactive"
            if not job.approval:
                return "sending"
            receipt, expected=job.approval
            if (any(type(x) is not int or x<=0 for x in (owner,bot,message_id)) or
                    receipt!=telegram_bot.ApprovalMessage(owner,bot,message_id) or
                    not isinstance(nonce,str) or not telegram_bot.NONCE.fullmatch(nonce) or
                    not hmac.compare_digest(nonce,expected) or
                    decision not in ("approved","denied")):
                return "inactive"
            if decision=="approved" and (self.setting('maintenance')=='yes' or self.setting('pause')=='yes'):
                return "paused"
            # Consume the durable request before queuing any effects.
            self.db.execute('DELETE FROM parked WHERE run=?',(run_id,))
            self.db.commit()
            job.approval=None
            if decision=="denied":
                self.finish(run_id,"stopped",job.log+["Denied via Telegram"])
                return decision
            job.state="queued"
            try:
                job.future=self.pool.submit(self.worker,*job.args)
            except RuntimeError:
                self.finish(run_id,"stopped",job.log+["Unable to resume approved workflow. Run stopped."])
                return "inactive"
            return decision

    def control(self, run_id, op):
        require(type(run_id) is int and run_id in self.jobs, "Job already finished or missing")
        job = self.jobs[run_id]
        if job.state=="waiting":
            require(op=="stop","Use Telegram to decide")
            self.finish(run_id,"stopped",job.log+["Cancelled"])
            return dict(run=run_id,status="stopped")
        if op == "pause":
            require(job.state == "running", "Job is not running")
            job.state = "paused"
        elif op == "resume":
            require(job.state == "paused", "Job is not paused")
            job.state = "running"
        elif job.future.cancel():
            self.finish(run_id, "stopped", ["Stopped before starting"])
            return {"run":run_id, "status":"stopped"}
        else:
            job.state = "stopping"
        job.wake.notify_all()
        return {"run":run_id, "status":job.state}

    def busy(self, ident):
        return self.db.execute("SELECT 1 FROM runs WHERE flow=? AND status='running'", (ident,)).fetchone()

    def start(self, ident, flow, source, preview=False,event=None,debug=False):
        require(not self.busy(ident), "Already running")
        require(self.db.execute("SELECT count(*) FROM runs WHERE status='running' AND id NOT IN (SELECT run FROM parked)").fetchone()[0] < 12,
                "Queue full")
        cur = self.db.execute("INSERT INTO runs(flow,name,source,started,status,log) VALUES(?,?,?,?,?,?)",
                              (ident, flow["name"], source, int(time.time()), "running", "[]"))
        self.db.commit()
        job = self.jobs[cur.lastrowid] = Job(self.lock)
        job.args=(cur.lastrowid,ident,flow,preview)
        job.debug=debug
        job.rt=Runtime(self,ident,flow["name"])
        job.rt.event=event or {}
        job.rt.outputs=self.outputs[cur.lastrowid]={}
        while len(self.outputs)>20:self.outputs.pop(next(iter(self.outputs)))
        job.future = self.pool.submit(self.worker,*job.args)
        return {"run": cur.lastrowid}

    def worker(self, run_id, ident, flow, preview):
        def observe(n, value, *, detail=False):
            digest = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
            with self.lock, self.db:
                old = self.db.execute("SELECT digest FROM observations WHERE flow=? AND n=?", (ident, n)).fetchone()
                self.db.execute("INSERT OR REPLACE INTO observations VALUES(?,?,?)", (ident, n, digest))
                changed=old is not None and old[0]!=digest
                if detail:return "changed" if changed else "baseline" if old is None else "unchanged"
                return changed

        def claim_cooldown(n, key, seconds, *, check_only=False):
            digest = hashlib.sha256(key.encode()).hexdigest()
            now = time.time()
            with self.lock, self.db:
                self.db.execute("DELETE FROM cooldowns WHERE stamp<?", (now-604800,))
                old=self.db.execute("SELECT stamp FROM cooldowns WHERE flow=? AND n=? AND key=?", (ident,n,digest)).fetchone()
                if old and now-old[0]<seconds:
                    return False
                require(old or self.db.execute("SELECT count(*) FROM cooldowns WHERE flow=?",(ident,)).fetchone()[0]<200,
                        "Too many active cooldown keys")
                if not check_only:
                    self.db.execute("INSERT OR REPLACE INTO cooldowns VALUES(?,?,?,?)",(ident,n,digest,now))
                return True

        with self.lock:
            job = self.jobs[run_id]
            if job.state == "queued":
                job.state = "running"
            log = job.log
        try:
            extras = {"cooldown": claim_cooldown} if any(s["type"]=="cooldown" for s in flow["steps"]) else {}
            extras["runtime"]=getattr(job,"rt",None)
            status = self.run(flow, log, preview, sleep=job.wait, observe=observe, checkpoint=job.checkpoint, **extras)
            if status=="success" and not preview:
                for n,key,seconds in getattr(getattr(job,"rt",None),"pending_cooldowns",[]):
                    claim_cooldown(n,key,seconds)
            if status=="waiting":
                with self.lock:
                    if job.state=="stopping":raise Stopped()
                    job.state="waiting"
                    job.debug=False
                    remaining=flow["steps"][job.rt.resume[0]:]
                try:
                    nonce=secrets.token_urlsafe(16)
                    lines=[]
                    for step in remaining:
                        if step.get('disabled'):continue
                        title=step.get('action') or step['type'].replace('_',' ')
                        details=' · '.join(step[k] for k in ('target','argument','command','name','library') if step.get(k))
                        lines.append('• '+title+(' — '+details if details else ''))
                    message=(f"{flow['name']} · Run #{run_id}\n\n{job.rt.prompt}\n\n"
                             f"Remaining steps\n"+('\n'.join(lines) or 'End run'))
                    require(len(message)<=1900,'Approval details too long')
                    with self.lock:
                        if self.jobs.get(run_id) is not job:return
                        self.park(job,None,nonce,message)
                    receipt=engine.notify(message,"approval",approval=(run_id,nonce))
                    require(isinstance(receipt,telegram_bot.ApprovalMessage),'Unconfirmed Telegram message')
                    with self.lock:
                        if self.jobs.get(run_id) is job and not job.approval:self.park(job,receipt,nonce,message)
                except Exception:
                    with self.lock,self.db:
                        if self.jobs.get(run_id) is job and job.state=="waiting":
                            if not hasattr(job,"message"):
                                self.finish(run_id,"stopped",log+["Unable to save approval. Run stopped."])
                            elif not job.approval:
                                job.step="Delivery failed · use /approvals in Telegram"
                                self.park(job,None,nonce,message)
                    return
                return
        except Stopped:
            log.append("Stopped before the next action")
            status = "stopped"
        except Exception as exc:
            status = "failed"
            log.append(str(exc)[:240] if isinstance(exc, (ValueError, RuntimeError)) else type(exc).__name__)
        with self.lock, self.db:
            self.finish(run_id, status, log)
            if not preview and status in ("success","failed"):
                source=self.db.execute("SELECT source FROM runs WHERE id=?",(run_id,)).fetchone()
                if source and source[0] not in ("event","child"):
                    trigger=f"event:{status}:{ident}"
                    for child in self.all():
                        if child["enabled"] and child["cron"]==trigger and child["id"]!=ident:
                            try:
                                child_id=child.pop("id")
                                child.pop("rev")
                                self.dispatch(child_id,child,"event",dict(status=status,run=run_id))
                            except ValueError:
                                logging.info("Dependent workflow did not start")

    def finish(self, run_id, status, log):
        self.db.execute('DELETE FROM parked WHERE run=?',(run_id,))
        finished_job=self.jobs.pop(run_id)
        self.db.execute("UPDATE runs SET status=?,finished=?,log=? WHERE id=?",
                            (status, int(time.time()), json.dumps(job_log(log)), run_id))
        # High-frequency monitor runs must not crowd out other workflow history.
        if status == "success" and any(" · monitor  " in line for line in log):
            row = self.db.execute("SELECT flow,source FROM runs WHERE id=?", (run_id,)).fetchone()
            if row and row["source"] == "schedule":
                self.db.execute("""DELETE FROM runs WHERE id IN (
                    SELECT id FROM runs WHERE flow=? AND source='schedule' AND status='success'
                    AND log LIKE '%monitor  %' ORDER BY id DESC LIMIT -1 OFFSET 12)""", (row["flow"],))
        self.db.execute("""DELETE FROM runs WHERE status!='running'
            AND id NOT IN (SELECT max(id) FROM runs WHERE flow IN (SELECT id FROM flows) GROUP BY flow)
            AND id NOT IN (SELECT id FROM runs ORDER BY id DESC LIMIT ?)""",(int(self.setting('retention') or 300),))
        if not self.pending:return
        ident=finished_job.args[1]
        pending=self.pending.pop(ident,None)
        if pending and status!="stopped":
            row=self.db.execute("SELECT body FROM flows WHERE id=?",(ident,)).fetchone()
            if row and json.loads(row[0])==pending[0]:self.dispatch(ident,*pending)

    def tick(self, now):
        with self.lock, self.db:
            if self.setting("pause")=="yes":return
            starting,self.starting=self.starting,False
            for row in self.db.execute("SELECT * FROM flows").fetchall():
                flow = json.loads(row["body"])
                if not flow["enabled"]:continue
                ident=row["id"]
                opt=flow.get("options",{})
                watch=opt.get("watch")
                fire=watch=="Startup" and starting
                if watch in ("Sunrise","Sunset"):
                    try:fire=planning.sun(now,opt.get("target"),watch=="Sunrise")==now.hour*60+now.minute
                    except ValueError:continue
                elif watch and watch!="Startup" and ident not in self.watching:
                    minute=now.strftime("%Y-%m-%d %H:%M")
                    if self.setting("probe."+ident)!=minute:
                        self.db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)",("probe."+ident,minute))
                        self.watching.add(ident)
                        self.probes.submit(planning.watch,self,ident,row["rev"],flow,now,lapi)
                if not planning.allowed(flow,now):continue
                scheduled = now
                backup = flow["steps"][0]["type"] == "backup"
                if backup:
                    # Only the idempotent full-backup action can catch up later that day.
                    minutes, hours = cron(flow["cron"])[:2]
                    scheduled = now.replace(hour=next(iter(hours)), minute=next(iter(minutes)))
                slot = scheduled.strftime("%Y-%m-%d %H:%M")
                if scheduled > now or not (fire or any(due(spec,scheduled) for spec in planning.times(flow))):
                    continue
                if row["slot"] == slot:
                    if not backup:
                        continue
                    last = self.db.execute("""SELECT status,finished FROM runs
                        WHERE flow=? AND source='schedule' ORDER BY id DESC LIMIT 1""", (row["id"],)).fetchone()
                    if not last or last["status"] not in ("failed","interrupted","skipped") or time.time()-last["finished"]<300:
                        continue
                self.db.execute("UPDATE flows SET slot=? WHERE id=?", (slot, row["id"]))
                try:
                    self.dispatch(row["id"], flow, "schedule")
                except ValueError as exc:
                    self.db.execute("INSERT INTO runs(flow,name,source,started,finished,status,log) VALUES(?,?,?,?,?,?,?)",
                                    (row["id"], flow["name"], "schedule", int(time.time()), int(time.time()),
                                     "skipped", json.dumps([str(exc)])))

    def schedule(self):
        while True:
            try:
                self.tick(datetime.now(ZONE))
            except Exception:
                logging.exception("Scheduler tick failed")
            time.sleep(5)
