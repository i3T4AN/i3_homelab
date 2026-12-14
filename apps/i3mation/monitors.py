"""Fixed read-only lab probes with persistent, deduplicated transition alerts."""
import json
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
from datetime import date, datetime, timedelta

MOUNTS = {
    "Plex": "@@path.media@@",
    "i3nternet": "@@path.archives@@",
    "Backups": "@@path.backup@@",
}
RULES = {"backup": 1, "mounts": 2, "pihole": 2, "plex": 1, "offsite": 1, "warp": 2, "sentinal": 2, "command": 2, "thermal": 2}
DEVICE_NAMES = dict(router="Router", switch="Switch", jetkvm="JetKVM", mac="Mac",
    linux="Linux", workstation="Workstation", proxmox="Proxmox", pi="Pi", media="Media",
    gateway="Gateway", backup="Backup", sentinal="Sentinal", lapi="LAPI")
REPORTERS = tuple(k for k in DEVICE_NAMES if k not in ("router","switch","jetkvm"))
CC_ALIASES={"ct-@@container.media@@":"media","ct-@@container.gateway@@":"gateway","ct-@@container.backup@@":"backup","ct-@@container.sentinal@@":"sentinal","ct-@@container.lapi@@":"lapi"}
EXISTING_CHECKS={
    "pi":{"pihole-FTL"},
    "media":{"warp-svc","qbit-warp-network","qbit-warp-firewall"},
}
STATE = Path("/var/lib/i3mation")
LOCKS = {kind: threading.Lock() for kind in RULES}


def option_schema():
    from checks import number,select,text,toggle
    common={"samples":number("Consecutive fault samples",None,1,12),
            "max_gap_seconds":number("Maximum gap between samples (seconds)",1800,60,86400),
            "alert_recovery":toggle("Send recovery message",True),
            "alert_on_unknown":toggle("Treat missing probe data as an issue",False)}
    return {
        "thermal":{},
        "backup":{**common,"min_sources":number("Minimum published sources",11,1,30),
                  "verify_restore":toggle("Verify the scheduled Sunday Magnet catalog restore",False),
                  "restore_start":text("First tracked Sunday (YYYY-MM-DD; blank = current week)")},
        "mounts":{**common,"mount":select("Mount","all",["all",*MOUNTS]),
                  "max_age_seconds":number("Maximum telemetry age (seconds)",95,15,3600)},
        "pihole":{**common,"hostname":text("DNS name","pi.hole"),"expected":text("Expected A answer","@@address.pi@@")},
        "plex":{**common,"title_filter":text("Only titles containing (blank = all)"),
                "retry_import":toggle("Retry once in the exact library when file and mount are verified",False)},
        "offsite":{**common,"max_age_days":number("Maximum copy age (days)",7,1,90)},
        "warp":dict(common),
        "sentinal":{**common,"target":select("Reporter","all",["all",*REPORTERS]),
                    "max_age_seconds":number("Maximum reporter age (seconds)",210,30,3600)},
        "command":{**common,"target":select("Device","all",["all",*DEVICE_NAMES]),
                   "issue_filter":text("Only warnings containing (blank = all)")},
    }


def validate_options(kind,raw=None):
    from checks import validate_config
    result=validate_config(option_schema()[kind],raw)
    if kind=="thermal":return result
    if kind=="backup" and result["restore_start"]:
        first=date.fromisoformat(result["restore_start"])
        if first.weekday()!=6 or first.isoformat()!=result["restore_start"]:
            raise ValueError("Choose a Sunday for the first exact-generation restore")
    if result.get("samples") is None:result["samples"]=RULES[kind]
    if int(result["samples"])!=result["samples"]:raise ValueError("Sample count needs a whole number")
    if kind=="pihole":
        import ipaddress
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}",result["hostname"]):
            raise ValueError("Use a DNS name")
        ipaddress.IPv4Address(result["expected"])
    return result


def backup_sample(data, now, min_sources=11):
    monday = (now - timedelta(days=now.weekday())).replace(hour=9, minute=0, second=0, microsecond=0)
    if now < monday:
        monday -= timedelta(days=7)
    sunday = (monday - timedelta(days=1)).replace(hour=0)
    if not isinstance(data, dict) or not isinstance(data.get("published"), dict) or not isinstance(data.get("missing"), list):
        return {"Backup": (False, "Sunday backup: could not verify publication. Check Backups.")}
    count = len(data["published"])
    completed = data.get("completed")
    if isinstance(completed, (int, float)) and completed >= sunday.timestamp() and not data["missing"] and count >= min_sources and all(v=="success" for v in data["published"].values()):
        return {"Backup": (True, "Sunday backup published for all sources.")}
    brief = " Pending." if data.get("pending") else ""
    if isinstance(completed, (int, float)) and completed >= sunday.timestamp():
        missing = ", ".join(str(x) for x in data["missing"]) or "see Backups"
        brief = f" {count}/{int(min_sources)} published. Missing or incomplete: {missing}."
    return {"Backup": (False, "Sunday backup has not published a complete generation."+brief)}


def mount_sample(data, max_age=95, mount="all"):
    host = data.get("proxmox", {}) if isinstance(data, dict) else {}
    vols = host.get("volumes")
    age = host.get("age_s")
    fresh = host.get("state") == "online" and type(age) is int and 0 <= age <= max_age and isinstance(vols, dict) and "/" in vols
    return {name: (path in vols if fresh else None, name) for name, path in MOUNTS.items() if mount in ("all",name)}


def dns_probe(hostname="pi.hole", expected="@@address.pi@@"):
    try:
        p = subprocess.run(
            ["/bin/dig", "+short", "+time=2", "+tries=1", "@@@address.pi@@", hostname.rstrip(".")+".", "A"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=4,
            env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"},
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        if isinstance(error, FileNotFoundError):
            return None
        return False
    return p.returncode == 0 and expected in p.stdout.splitlines()


def health_summary(data,target="all",structured=False):
    groups = {"Online": [], "Offline": [], "Unknown": [], "Issues": []}
    keys=dict.fromkeys((*DEVICE_NAMES,*data)) if target=="all" else [target]
    for key in keys:
        row = data.get(key,{})
        label = DEVICE_NAMES.get(key,key)
        state = row.get("state")
        group = ("Issues" if row.get("failed") or row.get("incomplete") else "Online") if state=="online" else (
                "Offline" if state=="offline" else "Unknown")
        groups[group].append(label)
    if structured:
        return dict(groups=groups,counts={k:len(v) for k,v in groups.items()})
    return "\n".join(group+": "+", ".join(names) for group,names in groups.items() if names)


def sentinal_sample(data, max_age=210, target="all"):
    rows={"source|sentinal":(True,"Sentinal reports available")}
    for dev in REPORTERS:
        if target not in ("all",dev):continue
        node=data.get(dev,{})
        name=DEVICE_NAMES[dev]
        age=node.get("age_s")
        fresh=type(age) is int and 0<=age<=max_age
        rows[dev+"|report"]=(fresh,name+" report stale")
        if not fresh:
            continue
        for label,state in node.get("checks",{}).items():
            label=re.sub(r"[^A-Za-z0-9 ._-]","",label)[:48]
            if label and type(state) is bool:
                rows[dev+"|check|"+label]=(state,name+" "+label+" inactive")
        for issue in node.get("issues",[])[:12]:
            issue=re.sub(r"[^A-Za-z0-9 ._-]","",issue)[:48]
            if issue:
                rows[dev+"|issue|"+issue]=(False,name+" "+issue)
        if dev in ("gateway","pi"):
            rows[dev+"|tail"]=(node.get("tail") in (None,"Running"),name+" Tailscale disconnected")
    return rows


def sentinal_resolutions(readings,records):
    for key in records.keys()-readings.keys():
        dev=key.split("|",1)[0]
        if dev+"|report" in readings and readings[dev+"|report"][0] is True:
            if "|issue|" in key:
                readings[key]=(True,DEVICE_NAMES[dev]+" issue cleared")
            else:
                readings[key]=(None,"")


def command_sample(data, target="all", issue_filter=""):
    rows={}
    devices=data["devices"]
    reports=data["reports"]
    for ident, device in devices.items():
        dev=CC_ALIASES.get(ident,ident)
        if target not in ("all",dev):continue
        label=DEVICE_NAMES.get(dev,dev)
        health=device.get("health")
        fresh=health in ("healthy","attention")
        rows[dev+"|sample"]=(True if fresh else None,"")
        report=reports.get(dev,{})
        age=report.get("age_s")
        agent_fresh=type(age) is int and 0<=age<=210
        # Appliances have no Sentinal agents. For the other nodes, notify only
        # when CC's own monitoring path fails while Sentinal still checks in.
        if dev in ("router","switch","jetkvm"):
            rows[dev+"|reach"]=(fresh,label+(" unreachable" if health=="offline" else " telemetry stale"))
        elif agent_fresh:
            rows[dev+"|reach"]=(fresh,label+" monitoring unavailable; Sentinal still reporting")
        else:
            rows[dev+"|reach"]=(True if fresh else None,label)
        if not fresh:
            continue
        checks={k.removesuffix(".service"):v for k,v in report.get("checks",{}).items()}
        for issue in device.get("issues",[]):
            if issue_filter.lower() not in issue.get("detail","").lower():continue
            unit=(issue.get("unit") or "").removesuffix(".service")
            covered = (issue["kind"]=="unit" and
                       (unit in checks or unit in EXISTING_CHECKS.get(dev,set()) or
                        (dev in REPORTERS and not reports)))
            if issue["kind"]=="firewall":
                covered = (bool(unit) and checks.get(unit) is False) or (
                    dev=="mac" and checks.get("Application firewall") is False)
            rows[dev+"|warning|"+issue["key"]]=(None if covered else False,label+": "+issue["detail"])
    return rows or {"source|command":(None,"")}


def command_resolutions(readings, records):
    for key in records.keys()-readings.keys():
        dev,_,_ = key.partition("|")
        if "|warning|" in key and readings.get(dev+"|sample",(None,""))[0] is True:
            readings[key]=(True,DEVICE_NAMES.get(dev,dev)+" warning cleared")


def probe(kind, call, now, options=None):
    o=options or validate_options(kind)
    if kind == "pihole":
        reading=dns_probe() if not options else dns_probe(o["hostname"],o["expected"])
        return {"DNS": (reading, "Pi-hole DNS")}
    try:
        if kind == "command":
            return command_sample(call("command","alert_probe"),o["target"],o["issue_filter"])
        if kind == "sentinal":
            return sentinal_sample(call("sentinal","alert_probe"),o["max_age_seconds"],o["target"])
        if kind == "plex":
            data = call("plex", "alert_probe")
            return {key:(ok,title) for key,(ok,title) in data.items() if o["title_filter"].lower() in title.lower()} or {"Imports":(True,"")}
        if kind == "offsite":
            finished = call("offsite", "alert_probe")["finished"]
            ok = isinstance(finished, (int,float)) and 0 <= now.timestamp()-finished <= o["max_age_days"]*86400
            return {"Off-site copy":(ok,"")}
        if kind == "warp":
            warp = call("warp", "alert_probe")
            return {"WARP":(warp["connected"] and warp["guard"],
                ("tunnel connected" if warp["connected"] else "tunnel not connected")+
                ("; kill-switch rules present" if warp["guard"] else "; kill switch not verified"))}
        if kind == "backup":
            return backup_sample(call("backup", "verify"), now,o["min_sources"])
        return mount_sample(call("lab", "metrics"),o["max_age_seconds"],o["mount"])
    except Exception:
        if kind == "command":
            return {"source|command":(None,"")}
        if kind == "sentinal":
            return {"source|sentinal":(False,"Sentinal reports unavailable")}
        if kind == "backup":
            return backup_sample(None, now,o["min_sources"])
        if kind in ("plex","offsite","warp"):
            return {{"plex":"Imports","offsite":"Off-site copy","warp":"WARP"}[kind]:(None,"")}
        return mount_sample(None,o["max_age_seconds"],o["mount"])


def transitions(kind, readings, records, now, options=None):
    o=options or validate_options(kind)
    down, back = [], []
    stamp = now.timestamp()
    for name, (healthy, detail) in readings.items():
        entry = records.setdefault(name, {"bad": 0, "active": False})
        last = entry.get("seen")
        pending_plex=(kind=="plex" and o.get("retry_import") and any(detail.endswith(s) for s in
                       ("partial scan awaiting exact Plex verification","exact Plex verification queued")))
        if healthy is None and o["alert_on_unknown"] and not pending_plex:
            healthy=False
            detail=detail or name+" probe data unavailable"
        if healthy is None:
            entry.update(bad=0, seen=stamp)
        elif healthy:
            entry.update(bad=0, seen=stamp)
            if entry["active"]:
                back.append((name, detail))
        else:
            if kind != "backup" and (last is None or not 0 <= stamp-last <= o["max_gap_seconds"]):
                entry["bad"] = 0
            entry.update(bad=min(o["samples"], entry["bad"]+1), seen=stamp)
            refined=(kind=="plex" and o.get("retry_import") and " · " in detail
                     and not entry.get("retry_outcome"))
            if (not entry["active"] or refined) and entry["bad"] >= o["samples"]:
                down.append((name, detail))
    return down, back


def message(kind, down, back, options=None):
    if kind == "command":
        if down and back:
            return f"Command Center: {len(down)} new, {len(back)} cleared. {down[0][1]}."
        if down:
            return "Command Center: "+down[0][1]+(f" (+{len(down)-1} more)" if len(down)>1 else ".")
        return f"Command Center: {len(back)} warning"+("s" if len(back)>1 else "")+" cleared."
    if kind == "sentinal":
        if down and back:
            return f"Sentinal: {len(down)} new, {len(back)} cleared. {down[0][1]}."
        if down:
            return "Sentinal: "+down[0][1]+(f" (+{len(down)-1} more)" if len(down)>1 else ".")
        return f"Sentinal: {len(back)} issue"+("s" if len(back)>1 else "")+" cleared."
    if kind == "plex":
        if down and back:
            return f"Plex: {len(down)} overdue ({down[0][1][:58]}); {len(back)} imported."
        rows=down or back
        prefix="Plex import overdue: " if down else "Plex import found: "
        return prefix+rows[0][1]+(f" (+{len(rows)-1} more)" if len(rows)>1 else "")
    if kind == "offsite":
        return f"Off-site backup copy is overdue (no completed copy in {(options or {}).get('max_age_days',7):g} days)." if down else "Off-site backup copy is current again."
    if kind == "warp":
        return "qBittorrent WARP: "+down[0][1]+" (no traffic test)." if down else "qBittorrent WARP reconnected; kill-switch rules present."
    if kind == "mounts":
        return " ".join(
            text for prefix, rows in (("Missing mounts: ", down), ("Mounts back: ", back))
            if rows for text in (prefix+", ".join(name for name, _ in rows)+".",)
        )
    if kind == "pihole":
        return "Pi-hole DNS is not answering from the media container." if down else "Pi-hole DNS is answering again."
    return (down or back)[0][1]


def save(path, records):
    fd, tmp = tempfile.mkstemp(prefix=path.name+".", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(records, f, separators=(",", ":"))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def weekly_sunday(now):
    return now.date()-timedelta(days=(now.weekday()+1)%7)


def restore_watch(now, options, preview, notify, *, sample=None, reference=Path("/etc/i3mation/sunday-restore-sample")):
    from sunday_restore import sample as verify
    check=sample or verify
    sunday=weekly_sunday(now)
    day=sunday.isoformat()
    if options["restore_start"] and day<options["restore_start"]:
        return None
    overdue=now.date()>sunday and (now.date()>sunday+timedelta(days=1) or now.hour>=9)
    # Fixed private reference, never render it in workflow definitions, logs or Telegram.
    try:
        anchor=reference.read_text().strip()
    except FileNotFoundError:
        anchor=""
    valid_anchor=bool(re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})",anchor))
    def proof():
        if not valid_anchor:return False,"Private catalog reference is unavailable; no restore was marked verified"
        return check(day,magnet_hash=anchor)
    if preview:
        ready,detail=proof()
        return "Sunday "+day+" · "+detail+" · preview only"
    file=STATE/"monitor-sunday-restore.json"
    with LOCKS["backup"]:
        try:
            record=json.loads(file.read_text())
        except FileNotFoundError:
            record={}
        if record.get("day")!=day:record={"day":day,"failures":0}
        if record.get("notified")=="verified":
            return "Sunday "+day+" · exact restore already verified"
        ready,detail=proof()
        if ready is True:
            prior=record.get("notified")
            notify("Sunday "+day+" backup · "+detail,"recovery" if prior else "status")
            record.update(notified="verified",failures=0)
        elif ready is False:
            record["failures"]=int(record.get("failures",0))+1
            if record["failures"]>=2 and record.get("notified")!="failed":
                notify("Sunday "+day+" backup · Restore verification failed. "+detail,"alert")
                record["notified"]="failed"
        elif overdue and record.get("notified") not in ("overdue","failed"):
            notify("Sunday "+day+" backup · The scheduled generation has not published; no older snapshot was used.","alert")
            record["notified"]="overdue"
        save(file,record)
        return "Sunday "+day+" · "+detail


def run(kind, preview, call, now, notify, options=None):
    o=validate_options(kind,options)
    if kind=="thermal":
        import thermal_alerts
        return thermal_alerts.run(preview,call,now,notify,state_dir=STATE)
    if kind=="backup" and o["verify_restore"]:
        outcome=restore_watch(now,o,preview,notify)
        if outcome is not None:return outcome
    readings=probe(kind,call,now) if options is None else probe(kind,call,now,o)
    if kind=="plex" and o["retry_import"]:
        import plex_retry
        readings=plex_retry.evaluate(readings,now,preview=preview,title_filter=o["title_filter"],
                                    state=STATE/"plex-import-retry.sqlite3")
    if kind in ("sentinal","command"):
        bad=sum(ok is False for ok,_ in readings.values())
        title="Sentinal" if kind=="sentinal" else "Command Center"
        unknown=not any(ok is not None for ok,_ in readings.values())
        state=title+": "+("unknown" if unknown else f"{bad} flagged" if bad else "OK")
    elif kind == "plex":
        missing = sum(ok is False for ok,_ in readings.values())
        unknown = any(ok is None for ok,_ in readings.values())
        state = "Plex imports: "+("unknown" if unknown else f"{missing} overdue" if missing else "OK")
    else:
        state = ", ".join(name+": "+{True:"OK", False:"problem", None:"unknown"}[ok]
                          for name, (ok, _) in readings.items())
    if preview:
        return state+"; no notification sent"
    with LOCKS[kind]:
        default=validate_options(kind)
        # Preserve the original baseline for unchanged presets. A deliberate override
        # gets an independent state file and can't clear a different monitor's alerts.
        scope={k:v for k,v in o.items() if k not in ("retry_import","verify_restore","restore_start")}
        prior_scope={k:v for k,v in default.items() if k not in ("retry_import","verify_restore","restore_start")}
        variant="" if scope==prior_scope else "-"+hashlib.sha256(json.dumps(scope,sort_keys=True).encode()).hexdigest()[:16]
        path = STATE / ("monitor-"+kind+variant+".json")
        try:
            records = json.loads(path.read_text())
        except FileNotFoundError:
            records = {}
        if kind == "plex":
            records = {k:v for k,v in records.items() if now.timestamp()-v.get("seen",0) <= 8*86400}
        if kind == "sentinal":
            sentinal_resolutions(readings,records)
        elif kind == "command":
            command_resolutions(readings,records)
        down, back = transitions(kind, readings, records, now,o)
        save(path, records)
        if not down and not back:
            return state
        recoveries=back if o["alert_recovery"] else []
        if down or recoveries:
            notify(message(kind,down,recoveries,o),"alert" if down else "recovery")
        for name, detail in down:
            records[name]["active"] = True
            if kind=="plex" and o.get("retry_import") and " · " in detail:
                records[name]["retry_outcome"] = True
        for name, _ in back:
            records[name]["active"] = False
            records[name].pop("retry_outcome",None)
        save(path, records)
        return state
