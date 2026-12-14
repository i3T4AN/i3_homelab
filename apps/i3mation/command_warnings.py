"""Read the same warning decisions as Command Center with no web session or writes."""
import hashlib
import json
import re
import sqlite3
import sys
import time
from types import SimpleNamespace

ACTIVE_MOUNTS = {"plex","i3","backups"}
SERVICE = re.compile(r"([A-Za-z0-9._@-]{1,72}) has failed\.")
SAFE = re.compile(r"[^A-Za-z0-9 .:@()_+/-]")


def short(value):
    return " ".join(SAFE.sub(" ",str(value)).split())[:54]


def project(device, now=None):
    now=time.time() if now is None else now
    health=device.get("health")
    age=now-device.get("checked_at",0)
    if age>95 or age<0:
        health="unknown"
    flags=set(device.get("warnings",[]))
    issues=[]
    def add(key,kind,detail,unit=None):
        issues.append({"key":key,"kind":kind,"detail":detail,"unit":unit})
    if health in ("healthy","attention"):
        for drive in device.get("drives",[]):
            if drive.get("offsite"):
                continue
            label=drive["label"]
            key=hashlib.sha256(str(drive.get("id",label)).encode()).hexdigest()[:12]
            if label+" has less than 10% free space." in flags:
                add("space:"+key,"space",short(label)+" <10% free")
            elif label+" is disconnected." in flags and drive.get("category") not in ACTIVE_MOUNTS:
                add("drive:"+key,"drive",short(label)+" disconnected")
        if "Memory usage exceeds 95%." in flags:
            add("memory","memory","RAM above 95%")
        if "Temperature exceeds 85°C." in flags:
            add("temperature","temperature",f"{device['temperature']:g} C (above 85 C)")
        if "The local firewall reports inactive." in flags:
            fw=device.get("firewall",{})
            manager=fw.get("manager","").lower()
            unit=next((x for x in ("ufw","nftables") if x in manager),None)
            add("firewall","firewall","local firewall inactive",unit)
        for entry in flags:
            hit=SERVICE.fullmatch(entry)
            if hit:
                add("unit:"+hit[1],"unit",hit[1]+" failed",hit[1])
        if device.get("error") and device["error"] in flags:
            add("collection","collection","incomplete monitoring sample")
    issues.sort(key=lambda issue: issue["key"])
    return {"health":health,"issues":issues}


def main():
    sys.path.insert(0,"/opt/command-center")
    from server import App
    with open("/etc/command-center.json") as f:
        config=json.load(f)
    ctx=SimpleNamespace(config={"drive_roles":config.get("drive_roles",{})},
                         terminals=SimpleNamespace(available=lambda _:False))
    with sqlite3.connect("file:/var/lib/command-center/state.sqlite3?mode=ro",uri=True,timeout=2) as db:
        result={ident:project(App.public_device(ctx,json.loads(row)))
                for ident,row in db.execute("SELECT id,data FROM devices")}
    print(json.dumps(result,separators=(",",":")))


if __name__=="__main__":
    main()
