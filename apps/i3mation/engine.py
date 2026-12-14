"""Bounded automation language. Nothing from the editor is passed to a shell."""
import http.client
import json
import math
import operator
import os
import signal
import telegram_bot
import stat
import subprocess
import tempfile
from pathlib import Path
import re
import shlex
import ssl
import time
from datetime import datetime
from zoneinfo import ZoneInfo
import monitors
import checks
import actions
import services

ZONE = ZoneInfo("@@site.timezone@@")
OPS = {
    "lab": ["health", "registry"], "proxmox": ["guests"], "backup": ["jobs", "verify"],
    "sentinal": ["reports"], "repo": ["revision"]
}
for target in "mac linux workstation pi proxmox gateway media backup sentinal lapi router switch jetkvm".split():
    OPS.setdefault(target, []).extend(["status", "uptime", "services", "storage"])
for target in "plex tv magnet command i3 qbit nginx i3mation".split():
    OPS[target] = ["status"]
OPS["lab"].append("metrics")
for host in checks.HOSTS:
    OPS[host].append("updates")
for app in checks.APPS:
    OPS[app].append("release")
RESTART = ["tv", "magnet", "i3", "sentinal"]
COMPARE = {"=": operator.eq, "!=": operator.ne, ">": operator.gt, "<": operator.lt,
           ">=": operator.ge, "<=": operator.le, "contains": lambda x, y: y in x}
UNARY_COMPARE = {"exists", "missing", "is null", "is not null"}
COMPARE.update(dict.fromkeys(sorted(UNARY_COMPARE)))
VALUE_TYPES = {"auto", "text", "json"}
MISSING = object()
TEMPLATE = re.compile(r"\{\{([^{}]+)\}\}")
OPTIONAL_FIELDS = {
    "check":{"config"}, "report":{"config"}, "monitor":{"config"},
    "if":{"value_type","on_false"}, "if_else":{"value_type"}, "until":{"value_type"},
    "wait_until":{"value_type","interval"}, "search":{"start"},
    "set":{"value_type"}, "remember":{"value_type"}, "return":{"value_type"},
    "recall":{"expand_fallback"}, "notify":{"severity","heading"}, "counter":{"amount"},
    "health_summary":{"target","format"}, "changed":{"as","when_same"},
    "cooldown":{"as","when_blocked","start_on"},
    "launch":{"as"}, "restart":{"as","verify"}, "send":{"format"},
    "connection":{"timeout","overwrite","response_format"}, "retry":{"backoff"},
}
DEVICES = "proxmox mac linux workstation pi media gateway sentinal lapi".split()
DIAGNOSTICS = {"hostname":"hostname", "uptime":"uptime", "disk":"df -h /",
               "kernel":"uname -sr", "clock":"date -u"}
FIELDS = {"backup": "", "send": "target command as", "changed": "field", "query": "target op as", "if": "field compare value", "wait": "seconds",
          "command": "text as", "note": "text", "notify": "text", "health_summary": "field as", "search": "query source as", "monitor": "check", "restart": "target", "set": "as text"}
LAB_BLOCKS = {"backup_device": "target as", "plex_scan": "library as",
              "qbit_queue": "category state as", "pihole_resolve": "hostname record as",
              "disk_smart": "drive as", "restic_find": "source snapshot path as"}
FIELDS.update(LAB_BLOCKS)
FIELDS.update({"if_else":"field compare value", "else":"", "end_if":"",
               "for_each":"field as", "end_for":"", "wait_until":"field compare value seconds as",
               "cooldown":"key seconds"})
FIELDS.update({"check":"name", "retry":"attempts", "remember":"key text", "recall":"key fallback as",
               "launch":"target", "repeat":"count as"})
FIELDS.update(actions.FIELDS)
FIELDS["service"]="action argument as"
MAX_ITEMS = 20
MAX_EXECUTED = 120
REPEAT_UNSAFE = {"service","launch","check","remember","retry","wait", "wait_until", "cooldown", "notify", "restart", "backup",
                 "backup_device", "plex_scan", "send", "command", "monitor", "changed"}
REPEAT_UNSAFE.update(set(actions.FIELDS)-actions.SAFE-{"until"})
LIMITS = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def cron(spec):
    """Parse numeric Vixie-style ranges, lists and steps. Both 0 and 7 mean Sunday."""
    parts = spec.split()
    require(len(parts) == 5, "Use five cron fields: minute hour day month weekday")
    result = []
    for part, (lo, hi) in zip(parts, LIMITS):
        values = set()
        for piece in part.split(","):
            require(re.fullmatch(r"(?:\*|\d{1,2}(?:-\d{1,2})?)(?:/[1-9]\d?)?", piece),
                    "Invalid cron field " + part)
            span, _, step = piece.partition("/")
            if span == "*":
                start, end = lo, hi
            else:
                first, _, last = span.partition("-")
                start, end = int(first), int(last or first)
                require(not step or last, "Steps need a range or *")
            require(lo <= start <= end <= hi, f"Expected {lo} through {hi} in {part}")
            values.update(range(start, end+1, int(step or 1)))
        result.append(values)
    if 7 in result[-1]:
        result[-1].add(0)
    return result


def due(spec, when):
    minute, hour, day, month, weekday = cron(spec)
    dom, dow = when.day in day, when.isoweekday() % 7 in weekday
    both = all(not p.startswith("*") for p in spec.split()[2::2])
    return (when.minute in minute and when.hour in hour and when.month in month
            and ((dom or dow) if both else (dom and dow)))


COMMANDS = Path("/etc/i3mation/commands.d")
BUILTINS = {"disk": ["/bin/df", "-h", "/"], "clock": ["/bin/date", "+%Y-%m-%dT%H:%M:%S%z"]}


def approved(path):
    info = path.lstat()
    return info.st_uid == 0 and not info.st_mode & 0o022 and not stat.S_ISLNK(info.st_mode)


def local_commands():
    result = dict(BUILTINS)
    if COMMANDS.is_dir() and approved(COMMANDS):
        for p in COMMANDS.iterdir():
            if (re.fullmatch(r"[a-z][a-z0-9-]{0,31}", p.name) and approved(p)
                    and p.is_file() and os.access(p, os.X_OK)):
                result.setdefault(p.name, [str(p)])
    return result


def run_local(name):
    # Executable and arguments are fixed by installation. No user data in argv or stdin.
    args = local_commands()[name]
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(args, cwd="/", start_new_session=True, stdin=subprocess.DEVNULL,
                                stdout=out, stderr=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin"})
        try:
            code = proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            raise RuntimeError("Command timed out")
        require(code == 0, "Command exited with status "+str(code))
        out.seek(0)
        return out.read(4096).decode(errors="replace").strip()


def command(text):
    source, *filters = text.split("|")
    require(len(filters) <= 6, "Use up to six filters")
    for part in filters:
        require(re.fullmatch(r"(?:get [A-Za-z0-9_.-]+|count|first|keys)", part.strip()),
                "Filters: get path, first, keys or count")
    args = shlex.split(source)
    if len(args) == 2 and args[0] == "local":
        require(not filters and source.strip() == "local "+args[1] and args[1] in local_commands(), "Choose an installed local command")
        return args
    require(len(args) == 3 and args[0] == "lapi" and args[2] in OPS.get(args[1], []),
            "Use a lab command such as lapi pi status or lapi backup jobs")
    return args[1:]


def pipeline(value, text):
    for part in text.split("|")[1:]:
        step = part.strip()
        if step == "keys":
            require(isinstance(value, dict), "Expected an object")
            value = list(value)
        elif step == "count":
            require(isinstance(value, (list, dict, str)), "Expected a collection")
            value = len(value)
        else:
            value = field(value, "0" if step == "first" else step[4:])
    return value


def control_map(steps):
    stack, pairs = [], {}
    for i, step in enumerate(steps):
        kind = step["type"]
        if step.get("on_false")=="skip_item":
            require(kind=="if" and any(k=="for_each" for k,_,_ in stack),"Skip item only works inside a loop")
        if kind in ("repeat","until"):kind="for_each"
        if kind in ("if_else", "for_each"):
            require(len(stack)<4, "Nest at most four control blocks")
            require(kind!="for_each" or not any(k=="for_each" for k,_,_ in stack),
                    "For Each cannot be nested within For Each")
            if kind=="for_each":
                var=step["as"]
                require(var!="now" and len(var)<=22, "Use an item name up to 22 characters, other than now")
                reserved={var,var+"_results",var+"_iterations",var+"_matched"}
                require(not any(r.get("as") in reserved for r in steps[:i]),
                        "Give For Each an unused item name")
            stack.append((kind,i,None))
        elif kind=="else":
            require(stack and stack[-1][0]=="if_else" and stack[-1][2] is None,
                    "Else needs an open If / Else block")
            k,start,_=stack.pop()
            stack.append((k,start,i))
        elif kind in ("end_if","end_for"):
            want="if_else" if kind=="end_if" else "for_each"
            require(stack and stack[-1][0]==want, "Unmatched "+kind.replace("_"," "))
            _,start,otherwise=stack.pop()
            pairs[start]=(otherwise,i)
            if otherwise is not None:
                pairs[otherwise]=(None,i)
        elif any(k=="for_each" for k,_,_ in stack):
            require(kind not in REPEAT_UNSAFE, "For Each only repeats bounded read and transform blocks")
            for k,j,_ in stack:
                if k=="for_each":
                    var=steps[j]["as"]
                    require(step.get("as") not in (var,var+"_results",var+"_iterations",var+"_matched"),
                            "Do not overwrite the loop item or its results")
    require(not stack,"Close each If / Else and For Each block")
    return pairs


def telegram_steps(flow):
    """Read legacy saved/i3mation client definitions without retaining delivery choices."""
    if not isinstance(flow,dict) or not isinstance(flow.get("steps"),list):
        return flow
    steps=[]
    for raw in flow["steps"]:
        if not isinstance(raw,dict):
            steps.append(raw)
            continue
        step=dict(raw)
        if step.get("type")=="approve":step.pop("ttl_seconds",None)
        if step.get("type")=="inbox":
            step["type"]="notify"
        if step.get("type")=="notify":
            step.pop("channel",None)
        steps.append(step)
    return {**flow,"steps":steps}


def validate(flow):
    flow=telegram_steps(flow)
    require(isinstance(flow, dict) and set(flow)-{"options"} == {"name", "enabled", "cron", "steps"},
            "Expected name, enabled, cron and steps")
    require(isinstance(flow["name"], str) and 0 < len(flow["name"].strip()) <= 72, "Name your automation")
    require(type(flow["enabled"]) is bool, "Invalid switch")
    spec = flow["cron"]
    require(isinstance(spec, str) and len(spec) <= 100, "Invalid time")
    from planning import validate_options
    validate_options(flow,cron)
    if spec.startswith("telegram:"):
        telegram_bot.trigger_name(spec)
    elif spec and spec!="webhook" and not re.fullmatch(r"event:(success|failed):[a-f0-9]{32}",spec):
        cron(spec)
    require(not flow["enabled"] or spec or flow.get("options",{}).get("watch") or flow.get("options",{}).get("extra"), "Choose a schedule before enabling")
    steps = flow["steps"]
    require(isinstance(steps, list) and 1 <= len(steps) <= 24, "Add 1 to 24 blocks")
    require(len(json.dumps(flow)) <= 16000, "Automation too large")
    for n, raw in enumerate(steps, 1):
        require(isinstance(raw,dict) and all(isinstance(v,str) for v in raw.values()),"Expected a text block")
        step={k:v for k,v in raw.items() if k not in ("disabled","catch","global")}
        if "disabled" in raw:
            require(raw["disabled"]=="yes" and step.get("type") not in ("approve","else","end_if","end_for"),"Invalid disabled block")
        if "catch" in raw:
            require(step.get("type") in actions.SAFE|{"query","search","report","connection"} and
                    re.fullmatch("[A-Za-z][A-Za-z0-9_]{0,29}",str(raw["catch"])),"Catch is for read and data blocks")
        if "global" in raw:require(step.get("type") in ("remember","recall","counter") and raw["global"]=="yes","Invalid scope")
        kind = step.get("type")
        require(kind in FIELDS, f"Unknown block {n}")
        fields=set(step)-{"type"}
        needed=set(FIELDS[kind].split())
        optional=set(OPTIONAL_FIELDS.get(kind,())) | set(getattr(services,"OPTIONAL_FIELDS",{}).get(kind,()))
        if kind in LAB_BLOCKS:
            import lab_blocks
            optional.update(getattr(lab_blocks,"OPTIONAL_FIELDS",{}).get(kind,()))
        if step.get("compare") in UNARY_COMPARE:
            needed.discard("value")
            optional.add("value")
        if kind=="counter" and step.get("operation")=="reset":
            needed.discard("amount")
        require(needed<=fields<=needed|optional, f"Invalid block {n}")
        require(all(isinstance(v,str) and len(v)<=500 and (v.strip() or k not in needed)
                    for k,v in step.items()), f"Fill in block {n}")
        if "value_type" in step:
            require(step["value_type"] in VALUE_TYPES, "Use Auto, Text or JSON value type")
        if "interval" in step:
            require(step["interval"].isdigit() and 1<=int(step["interval"])<=60,"Poll every 1–60 seconds")
        if "start" in step:
            require(TEMPLATE.fullmatch(step["start"]) or (step["start"].isdigit() and 0<=int(step["start"])<=5000),
                    "Start must be 0–5000 or a variable")
        if "severity" in step:
            require(step["severity"] in ("auto","status","alert","recovery","plain"),"Invalid message severity")
        if "expand_fallback" in step:
            require(step["expand_fallback"]=="yes","Invalid fallback mode")
        if "verify" in step:
            require(step["verify"]=="yes","Invalid restart verification mode")
        if "format" in step:
            require(step["format"] in (("text","structured") if kind=="health_summary" else ("text","details")),
                    "Invalid output format")
        for k in ("when_same","when_blocked"):
            if k in step:require(step[k] in ("stop","continue"),"Choose Stop or Continue")
        if "start_on" in step:
            require(step["start_on"] in ("entry","success"),"Choose block entry or workflow success")
        if "on_false" in step:
            require(step["on_false"] in ("stop","skip_item"),"Choose Stop or Skip item")
        if "backoff" in step:
            require(step["backoff"].isdigit() and 1<=int(step["backoff"])<=10,"Backoff: 1–10 seconds")
        if "timeout" in step:
            require(step["timeout"].isdigit() and 1<=int(step["timeout"])<=30,"Connection timeout: 1–30 seconds")
        if "overwrite" in step:
            require(step["overwrite"] in ("yes","no"),"Invalid overwrite option")
        if "response_format" in step:
            require(step["response_format"] in ("json","text"),"Invalid response format")
        if "heading" in step:
            require(len(step["heading"])<=80,"Telegram heading is limited to 80 characters")
        if kind=="health_summary" and "target" in step:
            require(re.fullmatch("[a-z0-9-]{1,40}",step["target"]),"Choose a health-summary device")
        if "config" in step:
            (monitors.validate_options if kind=="monitor" else checks.validate_options)(
                step["check" if kind=="monitor" else "name"],step["config"])
        if "as" in step:
            require(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,29}", step["as"]), "Use a simple variable name")
        if kind=="service":
            require(step["action"] in services.READS+services.WRITES,"Unknown service action")
            if hasattr(services,"validate_step"):
                services.validate_step(step)
            elif "{{" not in step["argument"]:
                services.validate(step["action"],step["argument"])
            if step["action"] in services.WRITES:
                require(any(s.get('type')=='approve' for s in steps[:n-1]),"Add Request approval before a service change")
        elif kind=="report":
            require(step["name"] in checks.SCHEDULES and step["name"]!="Service recovery","Choose a read-only lab report")
        elif kind=="counter":
            require(re.fullmatch("[A-Za-z][A-Za-z0-9_]{0,29}",step["key"]) and step["operation"] in ("increment","decrement","reset") and (step["operation"]=="reset" or (step["amount"].isdigit() and int(step["amount"])<=1000000)),"Invalid counter")
        elif kind=="logic":require(step["operator"] in ("AND","OR","NOT"),"Unknown logical operator")
        elif kind=="switch":
            require(isinstance(json.loads(step["cases"]),dict),"Switch cases must be a JSON object")
        elif kind=="parallel":
            actions.parallel_pairs(step["queries"],OPS)
        elif kind=="transform":require(step["operation"] in actions.TRANSFORMS,"Unknown transform")
        elif kind=="connection":
            require(step["operation"] in ("Read","Write","Ping","GET","POST","Download","Check website"),"Invalid connection")
        elif kind=="workflow":
            require(re.fullmatch("[a-f0-9]{32}",step["target"]) and step["operation"] in ("enable","disable","latest"),"Choose a workflow")
        elif kind=="check":
            require(len(steps)==1 and step["name"] in checks.SCHEDULES and not spec.startswith("event:"),"Choose a standalone lab check")
        elif kind in ("launch","call"):
            require(re.fullmatch(r"[a-f0-9]{32}:[1-9][0-9]*",step["target"]) and not spec.startswith("event:"),"Choose a saved workflow outside event handlers")
        elif kind in ("repeat","until"):
            if kind=="until":require(step["compare"] in COMPARE,"Invalid comparison")
            require(step["count"].isdigit() and 1<=int(step["count"])<=MAX_ITEMS,"Repeat 1–20 times")
        elif kind=="retry":
            require(step["attempts"] in ("2","3") and n<len(steps) and isinstance(steps[n],dict)
                    and steps[n].get("type")=="query" and not steps[n].get("disabled"),"Place Retry immediately before Ask LAPI")
        elif kind in ("remember","recall"):
            require(re.fullmatch("[a-zA-Z][a-zA-Z0-9_]{0,29}",step["key"]),"Use a simple persistent key")
        elif kind == "backup":
            require(not spec.startswith("event:"),"Backups need a time trigger")
            require(len(steps)==1, "Use Full lab backup in its own automation")
            require(not spec or all(len(v)==1 for v in cron(spec)[:2]), "Choose one backup time per day")
        elif kind == "monitor":
            require(len(steps)==1 and step["check"] in monitors.RULES, "Use one supported monitor by itself")
        elif kind == "search":
            require(len(step["query"])<=200 and (TEMPLATE.fullmatch(step["source"]) or re.fullmatch(r"[A-Za-z0-9_.-]{1,100}",step["source"])),
                    "Use up to 200 characters and a valid archive source")
        elif kind == "query":
            require(step["op"] in OPS.get(step["target"], []), "Unsupported query")
        elif kind == "send":
            require(step["target"] in DEVICES and step["command"] in DIAGNOSTICS, "Unsupported device command")
        elif kind == "command":
            command(step["text"])
        elif kind == "wait":
            require(step["seconds"].isdigit() and 1 <= int(step["seconds"]) <= 300, "Wait 1–300 seconds")
        elif kind in ("if", "if_else", "wait_until"):
            require(step["compare"] in COMPARE, "Unknown comparison")
            if kind=="wait_until":
                require(step["seconds"].isdigit() and 1<=int(step["seconds"])<=300, "Wait Until timeout: 1–300 seconds")
        elif kind=="cooldown":
            require(step["seconds"].isdigit() and 1<=int(step["seconds"])<=604800, "Cooldown: 1–604800 seconds")
        elif kind in LAB_BLOCKS:
            import lab_blocks
            lab_blocks.validate(step)
        elif kind == "restart":
            require(step["target"] in RESTART, "Service cannot be restarted")
            require(any(s.get("type")=="approve" for s in steps[:n-1]),
                    "Add Request approval before Restart service")
    from lab_blocks import plex_wait_budget
    require(sum((services.wait_budget(s['argument']) if hasattr(services,"wait_budget") else 300)
                if s.get("action")=="Wait for backup" else int(s["seconds"])
                if s["type"] in ("wait","wait_until") else plex_wait_budget(s) if s["type"]=="plex_scan" else 0 for s in steps)<=300,
            "Total wait exceeds 5 minutes")
    require(sum(s["type"]=="approve" for s in steps)<=1,"Use one approval per workflow")
    require(sum(s["type"] == "notify" for s in steps) <= 4, "Up to four Telegram messages per workflow")
    require(sum(s["type"] == "restart" for s in steps) <= 1, "One restart per workflow")
    require(sum(s["type"] in ("backup_device","plex_scan") for s in steps) <= 2, "Include at most two new actions")
    for kind in ("backup_device","plex_scan"):
        require(sum(s["type"] == kind for s in steps) <= 1, "Only one "+kind.replace("_"," ")+" per workflow")
    require(sum(s["type"] in ("launch","call") for s in steps)<=1,"One child per workflow")
    control_map(steps)


def notification_format(message, signal=None):
    body = message.strip()
    if len(body)>1900:body=body[:1899].rstrip()+"…"
    subject = {
        "alert": "⚠️ Lab alert",
        "recovery": "✅ Service recovered",
        "status": "📋 Lab status",
        "approval": "🟠 Approval requested",
    }.get(signal, "Homelab")
    return subject, body


def notify(message, signal=None, approval=None, *, heading=None):
    subject, body = notification_format(message, signal)
    if heading is not None:
        heading=" ".join(heading.split())
        require(len(heading)<=80,"Telegram heading is limited to 80 characters")
        subject=heading or subject
    require(bool(body), "Notification text is empty")
    mid = telegram_bot.send(subject+"\n\n"+body, approval)
    return mid if approval else "Telegram accepted the message."


def full_backup(preview):
    token = Path("/etc/i3mation/backup.key").read_text().strip()
    ctx = ssl.create_default_context(cafile="/etc/i3mation/backup.crt")
    conn = http.client.HTTPSConnection("@@address.backup@@", @@port.backup_agent@@, context=ctx, timeout=15)
    data = {"op":"check"} if preview else {"op":"start", "day":datetime.now(ZONE).date().isoformat()}
    try:
        conn.request("POST", "/automation/full", json.dumps(data),
                     {"Authorization":"Bearer "+token, "Content-Type":"application/json"})
        response = conn.getresponse()
        if response.status == 409:
            raise RuntimeError(json.load(response)["error"])
        if response.status != 200:
            raise RuntimeError(f"Backup coordinator returned {response.status}")
        result = json.load(response)
        if preview:
            require(result["ready"], "Backup dispatch paused or storage unavailable")
            return "Coordinator reachable and storage ready. No jobs queued."
        if not result["queued"]:
            return "Full backup already requested today. Check Backups for progress."
        return f"Requested {result['queued']} sources. Check Backups for completion."
    finally:
        conn.close()


def lapi(target, op, command=None, *, archive=None):
    token = Path("/etc/i3mation/token").read_text().strip()
    ctx = ssl.create_default_context(cafile="/etc/i3mation/server.crt")
    conn = http.client.HTTPSConnection("@@address.media@@", context=ctx, timeout=32)
    try:
        data = dict(target=target, op=op, confirm=op in ("restart", "diagnostic"))
        if archive is not None:
            require(target=="i3" and op=="search","Invalid archive operation")
            data.pop("confirm")
            data.update(query=archive[0],source=archive[1])
            if len(archive)>2:data["start"]=archive[2]
        if command is not None:
            data["command"] = command
        body = json.dumps(data)
        conn.request("POST", "/lapi/v1/run", body, {"Authorization": "Bearer "+token,
                                                   "Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"LAPI returned {response.status} for {target} {op}")
        return json.load(response)["result"]
    finally:
        conn.close()


def field(values, path):
    item = values
    for key in path.split("."):
        if isinstance(item, list) and key.isdigit() and int(key) < len(item):
            item = item[int(key)]
        elif isinstance(item, dict) and key in item:
            item = item[key]
        else:
            raise ValueError("No value for "+path)
    return item


def display(value):
    return (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))[:1200]


def expand(text, values, limit=1200):
    return TEMPLATE.sub(lambda m: display(field(values,m[1].strip())),text)[:limit]


def resolved(text, values, mode="text"):
    """Legacy text remains text; JSON and exact references can preserve types."""
    ref=TEMPLATE.fullmatch(text.strip())
    if ref and mode in ("auto","json"):
        return field(values,ref[1].strip())
    rendered=expand(text,values)
    if mode=="json":
        def bad_constant(value):
            raise ValueError("Use finite JSON")
        return json.loads(rendered,parse_constant=bad_constant)
    return rendered


def matches(step, values):
    compare=step["compare"]
    try:
        left=field(values,step["field"])
    except ValueError:
        if compare not in UNARY_COMPARE:raise
        left=MISSING
    if compare in UNARY_COMPARE:
        ok={"exists":left is not MISSING,"missing":left is MISSING,
            "is null":left is None,"is not null":left is not None and left is not MISSING}[compare]
        return ok,"missing" if left is MISSING else left
    mode=step.get("value_type","auto")
    right=resolved(step["value"],values,mode)
    if mode=="text":
        left=display(left)
    elif mode=="auto" and isinstance(right,str):
        if type(left) in (int,float):
            right=float(right)
            require(math.isfinite(right),"Compare with a finite number")
        elif isinstance(left,bool):
            if right.lower() in ("true","false"):
                right=right.lower()=="true"
            else:
                left=display(left)
        elif left is None and right=="null":
            right=None
    try:
        return COMPARE[compare](left,right),left
    except TypeError:
        raise ValueError("Cannot compare those value types") from None


def search_result(step, values, call):
    terms=expand(step["query"],values).strip()
    source=expand(step["source"],values).strip()
    require(1<=len(terms)<=200,"Search query must be 1–200 characters after expansion")
    require(re.fullmatch(r"[A-Za-z0-9_.-]{1,100}",source),"Invalid archive source")
    params=(terms,source)
    if "start" in step:
        raw=expand(step["start"],values)
        require(raw.isdigit() and int(raw)<=5000,"Start must be 0–5000")
        params+=(int(raw),)
    return call("i3","search",archive=params)


def execute(flow, log, preview=False, call=lapi, sleep=time.sleep, observe=None, checkpoint=None,
            cooldown=None, clock=time.monotonic, runtime=None):
    flow=telegram_steps(flow)
    validate(flow)
    values = {"now": datetime.now(ZONE).isoformat(timespec="minutes")}
    memory={}
    if runtime:values["input"]=getattr(runtime,"input","")
    if runtime:values["event"]=getattr(runtime,"event",{})
    # Store read block indexes so a parked job can resume without serializing closures.
    def reread(block):
        kind=block["type"]
        if kind=="connection":
            return actions.connection(block["operation"],block["target"],expand(block["body"],values),True,call,
                timeout=int(block.get("timeout","10")),response_format=block.get("response_format","json"))
        if kind=="query":return call(block["target"],block["op"])
        if kind=="command":return pipeline(call(*command(block["text"])),block["text"])
        if kind in LAB_BLOCKS:return lab_blocks.run(block,values,True,expand)
        if kind=="search":return search_result(block,values,call)
        if kind=="parallel":return actions.calculate(block,values,expand,field,call,OPS)
        if kind=="report":
            opts=checks.validate_options(block["name"],block.get("config","{}"))
            return checks.measure(block["name"],call,runtime.state,preview,ZONE,RESTART,options=opts)
        if kind=="service" and services.refreshable(block["action"]):
            return services.run(block,values,expand,call,True,sleep,runtime)
        raise ValueError("Invalid read block")
    refresh = {}
    steps=flow["steps"]
    pairs=control_map(steps)
    iterations=[]
    pc=executed=0
    if runtime and getattr(runtime,"resume",None):
        pc,executed,values,memory,refresh=runtime.resume
        runtime.resume=None
        runtime.approved=True
        log.append("Approved via Telegram")
    while pc<len(steps):
        executed+=1
        require(executed<=MAX_EXECUTED, "Workflow reached the execution limit")
        i=pc
        pc+=1
        n=i+1
        step=steps[i]
        kind = step["type"]
        if step.get("disabled"):
            if i in pairs:pc=pairs[i][1]+1
            continue
        if checkpoint:
            checkpoint(n, kind)
        prefix = f"{n} · {kind}  "
        if step.get("catch"):values[step["catch"]]=""
        try:
            if kind=="comment":continue
            if kind in actions.SAFE:
                result=actions.calculate(step,values,expand,field,call,OPS)
            elif kind in ("stop","return"):
                result=resolved(step["text"],values,step.get("value_type","text"))
                log.append(prefix+display(result))
                if runtime:runtime.returned=result
                return "success" if kind=="return" else "stopped"
            elif kind=="approve":
                if preview:
                    log.append(prefix+"Would request approval in Telegram. Test stops here.")
                    return "skipped"
                require(runtime is not None,"Request approval requires the scheduler")
                runtime.resume=(pc,executed,values,memory,refresh)
                runtime.prompt=expand(step["text"],values)
                log.append(prefix+"Waiting for a decision in Telegram")
                return "waiting"
            elif kind=="connection":
                result=actions.connection(step["operation"],step["target"],expand(step["body"],values),preview,call,
                                          timeout=int(step.get("timeout","10")),overwrite=step.get("overwrite","yes")=="yes",
                                          response_format=step.get("response_format","json"))
            elif kind=="service":
                if step['action'] in services.WRITES:
                    require(preview or getattr(runtime,"approved",False),"Service change requires approval")
                result=services.run(step,values,expand,call,preview,sleep,runtime)
            elif kind=="report":
                options=checks.validate_options(step["name"],step.get("config","{}"))
                result=checks.measure(step["name"],call,runtime.state,preview,ZONE,RESTART,options=options)
            elif kind=="counter":
                result=runtime.counter(step,preview)
            elif kind=="workflow":
                result=runtime.workflow(step,preview)
            elif kind=="call":
                require(runtime is not None,"Call function requires the scheduler")
                result=runtime.invoke(step["target"],expand(step["text"],values),sleep,checkpoint,preview=preview)
            elif kind in ("query", "command"):
                target, op = command(step["text"]) if kind == "command" else (step["target"], step["op"])
                if target == "local":
                    if preview:
                        log.append(prefix + "Would run local "+op+" · preview ends before local commands")
                        return "skipped"
                    result = run_local(op)
                else:
                    attempts=int(steps[i-1]["attempts"]) if i and not steps[i-1].get("disabled") and steps[i-1]["type"]=="retry" and not preview else 1
                    for attempt in range(attempts):
                        try:
                            result = call(target, op)
                            break
                        except (OSError,RuntimeError,http.client.HTTPException):
                            if attempt+1==attempts:raise
                            sleep(int(steps[i-1].get("backoff","1"))*2**attempt)
                            if checkpoint:checkpoint(n,kind)
                if kind == "command":
                    result = pipeline(result, step["text"])
            elif kind=="check":
                if "config" in step:
                    options=checks.validate_options(step["name"],step["config"])
                    reading=checks.measure(step["name"],call,runtime.state,preview,ZONE,RESTART,options=options)
                    result,flag=reading["summary"],reading["flag"]
                else:
                    result,flag=checks.check(step["name"],call,runtime.state,preview,ZONE,RESTART)
                if flag and not preview:notify(result,"status" if step["name"]=="Weekly lab report" else "alert")
            elif kind=="retry":
                result=step["attempts"]+" attempts on read failure"
            elif kind=="launch":
                require(runtime is not None,"Run automation requires the scheduler")
                result=runtime.launch(step["target"],preview=preview)
            elif kind=="remember":
                result=memory[(step.get("global"),step["key"])]=resolved(step["text"],values,step.get("value_type","text"))
                if not preview:runtime.variable(step,result)
            elif kind=="recall":
                result=memory.get((step.get("global"),step["key"]),MISSING)
                if result is MISSING and runtime:result=runtime.variable(step,fallback=MISSING)
                if result is MISSING:
                    result=expand(step["fallback"],values) if step.get("expand_fallback") else step["fallback"]
            elif kind == "send":
                target, action = step["target"], step["command"]
                prefix += target+" · "+DIAGNOSTICS[action]+"  "
                if preview:
                    log.append(prefix+"Preview stops before sending")
                    return "skipped"
                reply=call(target, "diagnostic", action)
                result=reply if step.get("format")=="details" else reply["stdout"]
            elif kind == "set":
                result = resolved(step["text"],values,step.get("value_type","text"))
            elif kind == "note":
                result = expand(step["text"], values)
            elif kind == "search":
                result=search_result(step,values,call)
            elif kind == "health_summary":
                reading=field(values,step["field"])
                if "target" in step or "format" in step:
                    result=monitors.health_summary(reading,target=step.get("target","all"),
                                                   structured=step.get("format")=="structured")
                else:
                    result=monitors.health_summary(reading)
            elif kind == "monitor":
                kwargs={"options":monitors.validate_options(step["check"],step["config"])} if "config" in step else {}
                result = monitors.run(step["check"], preview, call, datetime.now(ZONE), notify, **kwargs)
            elif kind == "notify":
                message = expand(step["text"],values,1900)
                if not preview:
                    summary=any(s["type"]=="health_summary" and step["text"]=="{{"+s["as"]+"}}" for s in steps[:i])
                    severity=step.get("severity","auto")
                    if severity=="auto":
                        severity="status" if summary else "plain"
                    opts={"heading":expand(step["heading"],values,81)} if step.get("heading") else {}
                    if severity=="plain":
                        notify(message,**opts)
                    else:
                        notify(message,severity,**opts)
                # Neither the body nor a delivery receipt belongs in Jobs.
                continue
            elif kind == "wait":
                if not preview:
                    sleep(int(step["seconds"]))
                result = ("Would wait " if preview else "Waited ") + step["seconds"] + "s"
            elif kind == "backup":
                result = full_backup(preview)
            elif kind == "restart":
                target=step["target"]
                require(preview or getattr(runtime,"approved",False) is True,
                        "Restart service requires Telegram approval on this path")
                if preview:result={"preview":True,"requested":False,"target":target} if "as" in step else "Would restart "+target
                else:
                    restart=call(target, "restart")
                    result={"target":target,"requested":True,"restart":restart} if ("as" in step or step.get("verify")) else restart
                    if step.get("verify"):
                        result["status"]=call(target,"status")
            elif kind == "changed":
                value=field(values,step["field"])
                detail="as" in step or step.get("when_same")=="continue"
                if detail:
                    state="preview" if preview else observe(n,value,detail=True)
                    if not preview and state!="changed" and step.get("when_same","stop")=="stop":
                        log.append(prefix+("Baseline recorded" if state=="baseline" else "Unchanged"))
                        return "skipped"
                    result={"state":state,"changed":None if preview else state=="changed","value":value}
                elif preview:
                    result="Would compare "+display(value)
                elif not observe(n,value):
                    log.append(prefix+"Baseline recorded or unchanged")
                    return "skipped"
                else:
                    result="Changed to "+display(value)
            elif kind in ("if", "if_else"):
                ok,left=matches(step,values)
                if kind=="if" and not ok:
                    if step.get("on_false")=="skip_item":
                        loop=iterations[-1]
                        loop["last"]=None
                        loop["skip"]=True
                        pc=pairs[loop["start"]][1]
                        log.append(prefix+display(left)+" · item skipped")
                        continue
                    log.append(prefix + display(left) + " · stopped here")
                    return "skipped"
                if kind=="if_else" and not ok:
                    alt,end=pairs[i]
                    pc=(alt if alt is not None else end)+1
                result=("Then · " if ok else "Else · ") + display(left)
            elif kind=="else":
                pc=pairs[i][1]+1
                continue
            elif kind=="end_if":
                continue
            elif kind in ("for_each","repeat","until"):
                items=list(range(1,int(step["count"])+1)) if kind in ("repeat","until") else field(values,step["field"])
                require(isinstance(items,list),"For Each needs a list")
                require(len(items)<=MAX_ITEMS,"For Each accepts up to 20 items; narrow the input list")
                name=step["as"]
                require(not any(name+s in values for s in ("","_results","_iterations","_matched")),
                        "Use an unused For Each item name")
                values[name+"_results"]=[]
                if not items:
                    values[name+"_iterations"]=0
                    if runtime and hasattr(runtime,"capture"):
                        runtime.capture(name+"_results",[])
                        runtime.capture(name+"_iterations",0)
                    pc=pairs[i][1]+1
                    log.append(prefix+"No items")
                    continue
                iterations.append(dict(start=i,name=name,items=items,pos=0,last=None,previous=dict(values), refresh=dict(refresh)))
                values[name]=items[0]
                log.append(prefix+f"{len(items)} items")
                continue
            elif kind=="end_for":
                loop=iterations[-1]
                name=loop["name"]
                values[name+"_results"].append(loop["last"])
                opener=steps[loop["start"]]
                skipped=loop.pop("skip",False)
                matched=opener["type"]=="until" and not skipped and matches(opener,values)[0]
                values.clear()
                values.update(loop["previous"])
                refresh.clear()
                refresh.update(loop["refresh"])
                loop["pos"]+=1
                loop["last"]=None
                if not matched and loop["pos"]<len(loop["items"]):
                    values[name]=loop["items"][loop["pos"]]
                    pc=loop["start"]+1
                else:
                    iterations.pop()
                    values[name+"_iterations"]=loop["pos"]
                    if opener["type"]=="until":
                        values[name+"_matched"]=matched
                    if runtime and hasattr(runtime,"capture"):
                        for suffix in ("_results","_iterations","_matched"):
                            if name+suffix in values:runtime.capture(name+suffix,values[name+suffix])
                    log.append(prefix+f"Completed {loop['pos']} iteration(s)")
                continue
            elif kind=="cooldown":
                key=expand(step["key"],values).strip()
                require(1<=len(key)<=160,"Cooldown key must be 1–160 characters after expansion")
                late=step.get("start_on")=="success"
                seconds=int(step["seconds"])
                if preview:
                    allowed=None
                elif not cooldown:
                    raise RuntimeError("Cooldown requires the scheduler")
                elif late:
                    require(runtime is not None,"Deferred cooldown requires the scheduler")
                    allowed=cooldown(n,key,seconds,check_only=True)
                    if allowed:
                        if not hasattr(runtime,"pending_cooldowns"):runtime.pending_cooldowns=[]
                        runtime.pending_cooldowns.append((n,key,seconds))
                else:
                    allowed=cooldown(n,key,seconds)
                if allowed is False and step.get("when_blocked","stop")=="stop":
                    log.append(prefix+"Still in cooldown")
                    return "skipped"
                result=({"allowed":allowed,"pending":bool(allowed and late),"preview":preview}
                        if "as" in step else "Would check cooldown without changing its timestamp" if preview
                        else "On cooldown" if not allowed else "Cooldown starts on success" if late else "Cooldown started")
            elif kind=="wait_until":
                root=step["field"].split(".")[0]
                update=refresh.get(root)
                require(update is not None,"Wait Until needs a named live read block above it")
                ok,current=matches(step,values)
                attempts=1
                if not ok and not preview:
                    remaining=int(step["seconds"])
                    interval=int(step.get("interval","5"))
                    deadline=clock()+remaining
                    while not ok and remaining>0 and clock()<deadline:
                        delay=min(interval,remaining,max(0,deadline-clock()))
                        if delay<=0:break
                        sleep(delay)
                        remaining-=delay
                        if checkpoint:checkpoint(n,kind)
                        if clock()>=deadline:break
                        values[root]=reread(steps[update])
                        attempts+=1
                        ok,current=matches(step,values)
                        if clock()>=deadline:ok=False
                        if runtime and hasattr(runtime,"capture"):runtime.capture(root,values[root])
                result={"matched":ok,"timed_out":not ok and not preview,"checks":attempts,"preview":preview,
                        "refreshable":True,"value":current}
            elif kind in LAB_BLOCKS:
                import lab_blocks
                result=lab_blocks.run(step,values,preview,expand,sleep=sleep)
            if "as" in step:
                alias=step["as"]
                require(len(json.dumps(result,allow_nan=False))<=100000,"Result too large")
                values[alias]=result
                if runtime and hasattr(runtime,"capture"):runtime.capture(alias,result)
                refresh.pop(alias,None)
                if (kind in ("query","search","parallel","report") or
                        kind=="connection" and step["operation"] in ("Read","Ping","GET","Check website") or
                        kind=="command" and target!="local" or
                        kind in LAB_BLOCKS and kind not in ("backup_device","plex_scan") or
                        kind=="service" and services.refreshable(step["action"])):
                    refresh[alias]=i
            if iterations:
                iterations[-1]["last"]=result
            log.append(prefix + display(result))
        except Exception as exc:
            if step.get("catch") and isinstance(exc,(OSError,RuntimeError,ValueError,ArithmeticError,LookupError,TypeError)):
                values[step["catch"]]=type(exc).__name__
                log.append(prefix+"Caught "+type(exc).__name__)
                continue
            log.append(prefix + "failed")
            raise
    return "success"
