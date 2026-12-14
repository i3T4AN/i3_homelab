"""Parameterized lab checks. Reports never make lab changes."""
from datetime import datetime, timedelta
from pathlib import Path
import hashlib
import json
import math
import re
import socket
import ssl
import subprocess
import time
import urllib.request

from monitors import DEVICE_NAMES

SCHEDULES = {
    "Backup verification":"0 8 * * 1", "Storage watchdog":"7 */6 * * *",
    "Service recovery":"1-59/5 * * * *", "Device offline":"6-59/15 * * * *",
    "Temperature watchdog":"8-59/10 * * * *", "Weekly lab report":"0 9 * * 0",
    "Update inventory":"15 8 * * 6", "Deployment drift":"25 7 * * *",
    "Backup capacity forecast":"20 8 * * 1", "Offline library refresh":"10 9 1 * *",
    "Certificate expiration":"40 8 * * 1"
}
HOSTS="proxmox media gateway backup sentinal lapi".split()
APPS="i3mation tv command magnet i3 backup sentinal lapi".split()
TLS_TARGETS={"LAPI":("@@address.media@@",443,"server.crt"),"Backups":("@@address.backup@@",@@port.backup_agent@@,"backup.crt"),
             "Sentinal":("@@address.sentinal@@",@@port.sentinal@@,"sentinal.crt")}
ARCHIVE_GROUPS=("wikipedia","stack_exchange","wiktionary","devdocs")
BACKUP_SOURCES=("all","media","proxmox","mac","linux","workstation","pi","gateway","backup","sentinal","lapi","network")



THERMAL_ID=re.compile(r'(?:thermal/[a-z0-9_-]{1,32}|hwmon/[a-z0-9_-]{1,32}/[a-f0-9]{12}/temp[1-9][0-9]{0,2})')


def valid_sensor(value):
    return isinstance(value,str) and (value=="aggregate" or THERMAL_ID.fullmatch(value) is not None)


def thermal_sample(host,sensor="aggregate"):
    if sensor=="aggregate":
        label,value="Device aggregate",host.get("temperature")
    else:
        readings=host.get("thermal_sensors")
        row=readings.get(sensor,{}) if isinstance(readings,dict) else {}
        label,value=(row.get("label",sensor),row.get("celsius")) if isinstance(row,dict) else (sensor,None)
    return label,value if type(value) in (int,float) and -40<=value<150 and math.isfinite(value) else None


def text(label,default=""):
    return dict(label=label,type="text",default=default)


def number(label,default,lo,hi):
    return dict(label=label,type="number",default=default,min=lo,max=hi)


def select(label,default,choices):
    return dict(label=label,type="select",default=default,options=list(choices))


def toggle(label,default=False):
    return dict(label=label,type="boolean",default=default)


COMMON={
    "target":select("Device","all",["all",*DEVICE_NAMES]),
    "max_age_seconds":number("Maximum sample age (seconds)",180,15,3600),
    "duration_seconds":number("Sustained condition (seconds)",0,0,86400),
}
OPTION_SCHEMA={
    "Temperature watchdog":{**COMMON,"sensor":text("Sensor (aggregate or named sensor ID)","aggregate"),
                            "threshold":number("Alert at °C",85,-20,125),
                            "recovery_threshold":number("Clear below °C",None,-30,125)},
    "Storage watchdog":{**COMMON,"mount":text("Exact mount path (blank = all)"),
                        "threshold":number("Alert at % used",85,1,100),
                        "min_free_gb":number("Or below free GB (0 = off)",0,0,100000),
                        "recovery_threshold":number("Clear below % used",None,0,100)},
    "Device offline":{**COMMON,"include_unknown":toggle("Alert on unknown rather than just offline",False)},
    "Backup verification":{"source":select("Backup source","all",BACKUP_SOURCES),
                           "max_age_hours":number("Maximum snapshot age (hours)",168,1,720),
                           "allow_pending":toggle("Do not flag a pending generation",False),
                           "require_this_week":toggle("Require a generation since Sunday midnight",False)},
    "Service recovery":{"target":select("Service","all",["all","tv","magnet","i3","sentinal"])},
    "Update inventory":{"target":select("APT host","all",["all",*HOSTS]),
                        "limit":number("Packages per host",4,1,50),
                        "only_changes":toggle("Only flag if updates exist",True)},
    "Deployment drift":{"target":select("App","all",["all",*APPS])},
    "Certificate expiration":{"target":select("HTTPS service","all",["all",*TLS_TARGETS]),
                              "min_days":number("Warn at days remaining",30,1,365)},
    "Backup capacity forecast":{"target":select("Storage host","backup",list(DEVICE_NAMES)),
                                "mount":text("Exact mount path","@@path.store@@"),
                                "max_age_seconds":COMMON["max_age_seconds"],
                                "sample_days":number("Daily samples in forecast",12,2,30),
                                "min_days":number("Flag when predicted days reach",30,1,365),
                                "only_low":toggle("Only report when capacity is low",True)},
    "Offline library refresh":{"group":select("Archive group","all",["all",*ARCHIVE_GROUPS]),
                               "allow_network":toggle("Compare with Kiwix online on real runs",False)},
    "Weekly lab report":{"target":COMMON["target"],"show_uptime":toggle("Include uptime",True),
                         "show_backup":toggle("Include backup coverage",True),
                         "only_issues":toggle("Only flag problems",False)},
}


def validate_config(schema,raw):
    if raw in ("",None):
        raw={}
    if isinstance(raw,str):
        raw=json.loads(raw)
    if not isinstance(raw,dict) or raw.keys()-schema.keys():
        raise ValueError("Unknown check option")
    result={}
    for key,rule in schema.items():
        value=raw.get(key,rule["default"])
        if value is None and rule["default"] is None:
            result[key]=None
            continue
        valid=True
        if rule["type"]=="number":
            valid=type(value) in (int,float) and math.isfinite(value) and rule["min"]<=value<=rule["max"]
        elif rule["type"]=="boolean":
            valid=type(value) is bool
        elif rule["type"]=="select":
            valid=isinstance(value,str) and value in rule["options"]
        else:
            valid=isinstance(value,str) and len(value)<=160 and all(c.isprintable() for c in value)
        if not valid:raise ValueError("Invalid "+rule["label"].lower())
        result[key]=value
    return result


def validate_options(name,raw=None):
    if name not in OPTION_SCHEMA:raise ValueError("Choose a lab check")
    result=validate_config(OPTION_SCHEMA[name],raw)
    if "sensor" in result and not valid_sensor(result["sensor"]):
        raise ValueError("Choose the device aggregate or a named thermal sensor ID")
    if isinstance(result.get("mount"),str) and result["mount"] and not result["mount"].startswith("/"):
        raise ValueError("Use an absolute mount path")
    if result.get("recovery_threshold") is not None and result["recovery_threshold"]>result["threshold"]:
        raise ValueError("Recovery threshold must be at or below the alert threshold")
    return result


def archive_inventory(group):
    files=json.loads(Path('/opt/i3nternet/archives.json').read_text())
    if not isinstance(files,list):raise ValueError("Archive inventory unavailable")
    if group!="all":
        files=[x for x in files if "/zim/"+group+"/" in str(x.get("metalink","")) or str(x.get("filename","")).startswith(group)]
    return files


def archives(files=None, groups=ARCHIVE_GROUPS):
    files=archive_inventory("all") if files is None else files
    latest, unavailable = {}, []
    from actions import Direct
    opener=urllib.request.build_opener(Direct)
    for folder in groups:
        try:
            with opener.open('https://download.kiwix.org/zim/'+folder+'/', timeout=7) as r:
                if r.geturl() != 'https://download.kiwix.org/zim/'+folder+'/':raise ValueError()
                html = r.read(5000000).decode(errors='replace')
            entries = re.findall(r'href="([^"/]+)_(\d{4}-\d\d)\.zim"',html)
            if not entries:
                raise ValueError()
            for name, edition in entries:
                latest[name] = max(latest.get(name,''),edition)
        except (OSError, ValueError):
            unavailable.append(folder)
    changes = [x['id'] for x in files if latest.get(x['filename'].rsplit('_',1)[0],'') > x['edition']]
    matched = sum(x['filename'].rsplit('_',1)[0] in latest for x in files)
    return dict(matched=matched,newer=changes,unavailable=unavailable)


def recover(call,state,preview,now,targets):
    """Legacy preset remains advisory; require a separate explicitly approved change."""
    issues=[]
    for target in targets:
        unit=call(target,"status")
        unit=unit.get("unit",unit)
        active=unit.get("ActiveState")
        if active=="failed" and unit.get("UnitFileState")=="enabled":
            issues.append(target+" failed")
        elif not active:
            issues.append(target+" status unknown")
    return (", ".join(issues) or "No enabled units failed",bool(issues))


def certificate(label,now):
    host,port,trust=TLS_TARGETS[label]
    ca=Path('/etc/i3mation')/trust
    # Read the actual local peer certificate. If its trust anchor is absent,
    # expose it as unverified observation, never as a working trusted link.
    trusted=ca.is_file()
    if trusted:
        context=ssl.create_default_context(cafile=str(ca))
    else:
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname=False
        context.verify_mode=ssl.CERT_NONE
    with socket.create_connection((host,port),timeout=4) as stream:
        with context.wrap_socket(stream,server_hostname=host) as peer:
            der=peer.getpeercert(binary_form=True)
    date=subprocess.run(['/usr/bin/openssl','x509','-inform','DER','-noout','-enddate'],
                        input=der,capture_output=True,timeout=4,check=True).stdout.decode().strip().split('=',1)[1]
    return {"days":int((ssl.cert_time_to_seconds(date)-now)//86400),"trusted":trusted}


def _chosen(mapping,wanted):
    return mapping if wanted=="all" else {wanted:mapping.get(wanted) or {}}


def _valid_age(row, seconds):
    age=row.get("age_s")
    return age is None or type(age) in (int,float) and 0<=age<=seconds


def _signature(name,options):
    return hashlib.sha256(json.dumps([name,options],sort_keys=True).encode()).hexdigest()[:20]


def _conditions(name,values,options,state,preview,now):
    """Track sustained readings and hysteresis without treating missing data as safe."""
    key="threshold."+_signature(name,options)
    old=state(key) or {}
    new, pending, issues, unknown={},[],[],[]
    for ident,row in values.items():
        warning=row.get("warning")
        previous=old.get(ident,{})
        if warning is None:
            unknown.append(ident)
            continue
        since=previous.get("since")
        if previous.get("active") and row.get("cleared") is False:
            active=True
        elif not warning:
            active=False
            since=None
        else:
            stale_after=max(3600,options.get("duration_seconds",0)*2)
            since=since if isinstance(since,(float,int)) and 0<=now-previous.get("at",0)<=stale_after else now
            active=now-since>=options.get("duration_seconds",0)
            if not active:pending.append(ident)
        new[ident]=dict(since=since,active=active,at=now)
        if active:issues.append(ident)
    if not preview:state(key,new)
    return issues,pending,unknown


def measure(name,call,state,preview,zone,targets,options=None):
    o=validate_options(name,options)
    now=time.time()
    def result(summary,flag,**data):
        return dict(summary=summary,flag=bool(flag),**data)
    if name=="Service recovery":
        summary,flag=recover(call,state,preview,now,targets if o["target"]=="all" else [o["target"]])
        return result(summary,flag,advisory=True)
    if name=="Offline library refresh":
        files=archive_inventory(o["group"])
        if preview or not o["allow_network"]:
            return result(f"{len(files)} configured archives · online comparison not run",False,
                          count=len(files),compared=False)
        inventory=archives(files, ARCHIVE_GROUPS if o["group"]=="all" else [o["group"]])
        return result(f"{inventory['matched']}/{len(files)} matched · {len(inventory['newer'])} newer",
                      inventory["newer"] or inventory["unavailable"] or not inventory["matched"],
                      **inventory,compared=True)
    if name=="Update inventory":
        rows={}
        for host in HOSTS if o["target"]=="all" else [o["target"]]:
            data=call(host,"updates")
            rows[host]={"count":data["count"],"packages":data["packages"][:int(o["limit"])]}
        return result("Cached APT candidates · "+" | ".join(f"{k} {v['count']}" for k,v in rows.items()),
                      not o["only_changes"] or any(v["count"] for v in rows.values()),hosts=rows)
    if name=="Deployment drift":
        rows={app:call(app,"release") for app in APPS if o["target"]=="all" or app==o["target"]}
        diff=[app for app,v in rows.items() if not v.get("matches_origin")]
        return result("Deployment differs · "+", ".join(diff) if diff else "Checked files match private main",
                      diff,apps=rows,scope="files covered by the release probe")
    if name=="Certificate expiration":
        rows={}
        for label in TLS_TARGETS:
            if o["target"] not in ("all",label):continue
            try:rows[label]=certificate(label,now)
            except (OSError,ValueError,subprocess.SubprocessError):rows[label]={"days":None,"trusted":False}
        summary=", ".join(f"{k}: "+(str(v["days"])+" days" if v["days"] is not None else "unavailable")+
                          ("" if v["trusted"] else " (unverified)") for k,v in rows.items())
        return result(summary,any(v["days"] is None or v["days"]<=o["min_days"] or not v["trusted"] for v in rows.values()),certificates=rows)
    if name=="Backup verification":
        data=call("backup","verify")
        published=data.get("published") or {}
        missing=data.get("missing") or []
        source=o["source"]
        if source=="all":
            issues=list(missing)+[k for k,v in published.items() if v!="success"]
        else:
            issues=[source] if source in missing or published.get(source)!="success" else []
        completed=data.get("completed")
        mode="publication"
        if source!="all":
            stamp=(data.get("source_finished") or {}).get(source)
            completed=stamp
            mode="source"
        age=(now-completed)/3600 if type(completed) in (float,int) else None
        if age is None or not 0<=age<=o["max_age_hours"]:issues.append("snapshot time unavailable or too old")
        if o["require_this_week"] and source=="all":
            today=datetime.now(zone)
            sunday=(today-timedelta(days=(today.weekday()+1)%7)).replace(hour=0,minute=0,second=0,microsecond=0)
            if not isinstance(completed,(int,float)) or completed<sunday.timestamp():issues.append("no new published generation this week")
        if data.get("pending") and not o["allow_pending"]:issues.append("pending")
        return result("Review backup · "+", ".join(issues) if issues else "Backup metadata verified",
                      issues,issues=issues,pending=bool(data.get("pending")),age_hours=age,scope=mode)
    if name=="Device offline":
        rows=_chosen(call("lab","health"),o["target"])
        readings={}
        for host,row in rows.items():
            online=row.get("state") if _valid_age(row,o["max_age_seconds"]) else None
            healthy=online=="online" if online in ("online","offline") else False if o["include_unknown"] else None
            readings[host]={"state":online,"age_s":row.get("age_s"),"warning":None if healthy is None else not healthy}
        issues,pending,unknown=_conditions(name,readings,o,state,preview,now)
        return result(", ".join(issues) or ("Unknown: "+", ".join(unknown) if unknown else "No confirmed devices offline"),
                      issues,issues=issues,pending=pending,unknown=unknown,devices=readings)
    metrics=call("lab","metrics")
    if name=="Backup capacity forecast":
        host=metrics.get(o["target"],{})
        drive=(host.get("volumes") or {}).get(o["mount"],{})
        free=drive.get("free")
        if host.get("state")!="online" or not _valid_age(host,o["max_age_seconds"]) or type(free) not in (int,float):
            return result("Capacity sample unavailable",False,available=False,target=o["target"],mount=o["mount"])
        key="capacity."+_signature(name,{"target":o["target"],"mount":o["mount"]})
        points=state(key) or []
        if not points or now-points[-1][0]>=86400:
            points=(points+[[now,free]])[-int(o["sample_days"]):]
            if not preview:state(key,points)
        else:points=points[-int(o["sample_days"]):]
        growth=points[0][1]-free
        eta=round(free*(now-points[0][0])/growth/86400,1) if growth>0 and len(points)>1 else None
        summary=f"{free/1e9:.1f} GB free · "+(f"{eta} days at recent growth" if eta is not None else "Collecting samples" if len(points)<2 else "No net growth")
        return result(summary,not o["only_low"] or eta is not None and eta<=o["min_days"],available=True,eta_days=eta,free_bytes=free,samples=len(points))
    if name in ("Temperature watchdog","Storage watchdog"):
        readings={}
        for dev,host in _chosen(metrics,o["target"]).items():
            fresh=host.get("state")=="online" and _valid_age(host,o["max_age_seconds"])
            clear=o["recovery_threshold"]
            clear=max(0 if name=="Storage watchdog" else -30,o["threshold"]-3) if clear is None else clear
            if name=="Temperature watchdog":
                label,temp=thermal_sample(host,o["sensor"])
                known=fresh and temp is not None
                readings[dev]={"celsius":temp if known else None,"age_s":host.get("age_s"),
                               "sensor":o["sensor"],"sensor_label":label,
                               "warning":temp>=o["threshold"] if known else None,"cleared":temp<clear if known else None}
                continue
            volumes=host.get("volumes") or {}
            if o["mount"]:volumes={o["mount"]:volumes.get(o["mount"],{})}
            if not volumes:readings[dev]={"warning":None}
            for mount,v in volumes.items():
                used, total, free=(v.get(k) for k in ("used","total","free"))
                valid=fresh and type(used) in (float,int) and type(total) in (float,int) and total>0
                pct=100*used/total if valid else None
                free_gb=free/1e9 if valid and type(free) in (float,int) else None
                low=free_gb is not None and o["min_free_gb"]>0 and free_gb<o["min_free_gb"]
                readings[dev+":"+mount]={"device":dev,"mount":mount,"used_pct":pct,"free_gb":free_gb,
                                         "warning":pct>=o["threshold"] or low if valid else None,
                                         "cleared":pct<clear and not low if valid else None}
        issues,pending,unknown=_conditions(name,readings,o,state,preview,now)
        if name=="Temperature watchdog":
            alerts=[f"{k} {readings[k]['celsius']:.1f}°C" +
                    (f" · {readings[k]['sensor_label']}" if o["sensor"]!="aggregate" else "") for k in issues]
        else:
            alerts=[f"{k} {readings[k]['used_pct']:.0f}% used" for k in issues]
        summary=", ".join(alerts) if alerts else ("No confirmed high readings" if pending or unknown else "Readings within limits")
        return result(summary,issues,threshold=o["threshold"],issues=issues,pending=pending,unknown=unknown,readings=readings,
                      status="problem" if issues else "unknown" if unknown and not any(x.get("warning") is not None for x in readings.values()) else "pending" if pending else "ok")
    rows=_chosen(metrics,o["target"])
    online={k:v for k,v in rows.items() if v.get("state")=="online"}
    abnormal=[k for k in rows if k not in online]
    data=call("backup","verify") if o["show_backup"] else {}
    summary=f"{len(online)}/{len(rows)} online"
    if o["show_backup"]:summary+=f" · {len(data.get('published',{}))} published · pending {bool(data.get('pending'))}"
    if o["show_uptime"]:
        summary+=" · uptime "+", ".join(f"{k} {v['uptime']/86400:.1f}d" for k,v in online.items() if v.get("uptime"))
    return result(summary,not o["only_issues"] or abnormal or data.get("missing") or data.get("pending"),
                  online=list(online),unavailable=abnormal,backup=data)


def check(name,call,state,preview,zone,targets,options=None):
    value=measure(name,call,state,preview,zone,targets,options=options)
    return value["summary"],value["flag"]
