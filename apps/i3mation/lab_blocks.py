"""i3mation lab operations with closed targets and bounded structured replies."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import http.client
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
import ssl
import subprocess
import sys
import time
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo


LIBRARIES = ("@@library.films@@", "@@library.series@@", "@@library.collection@@", "@@library.extra_films@@", "@@library.extra_series@@")
STATES = ("all", "downloading", "completed", "paused", "active", "stalled", "error")
RECORDS = ("A", "AAAA", "CNAME", "MX", "TXT", "NS", "PTR", "SRV")
SOURCES = ("media", "proxmox", "mac", "linux", "workstation", "pi", "gateway",
           "backup", "sentinal", "lapi", "network")
DEVICE = re.compile(r"(?:/dev/)?(?:sd[a-z]{1,3}|nvme[0-9]{1,3}n[1-9][0-9]{0,2})")
JOB = re.compile(r"[a-f0-9]{32}")
MAGNET_CATALOG="/var/lib/magnet-drop/magnet-catalog.sqlite3"
MAGNET_HASH=re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})",re.I|re.ASCII)
OPTIONAL_FIELDS = {"qbit_queue":{"filter","offset","limit"},"restic_find":{"magnet_hash"},
                   "plex_scan":{"expected_hash","verify_seconds"}}
HISTORY_STATES={
    "all":"(completed_at IS NOT NULL OR archived_at IS NOT NULL)",
    "completed":"completed_at IS NOT NULL",
    "archived":"archived_at IS NOT NULL",
    "awaiting_archive":"(completed_at IS NOT NULL AND archived_at IS NULL)",
    "pending":"(completed_at IS NULL AND archived_at IS NULL)",
}
PLEX_DB=Path("/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.db")
MEDIA_ROOT=Path("@@path.library@@")
LIB_DIRS={"@@library.films@@":"@@directory.films@@","@@library.series@@":"@@directory.series@@","@@library.extra_films@@":"@@directory.extra_films@@",
          "@@library.extra_series@@":"@@directory.extra_series@@","@@library.collection@@":"@@directory.collection@@"}
PLEX_EXTENSIONS=frozenset((".mkv",".mp4",".avi",".mov",".m4v",".ts",".mts",".webm",".wmv",".mpg",".mpeg"))
PLEX_VERIFY_DEFAULT=30
PLEX_VERIFY_MAX=120
SNAPSHOT = re.compile(r"(?:latest|previous|[a-f0-9]{8,64})")
LABEL = re.compile(r"[a-zA-Z0-9_](?:[a-zA-Z0-9_-]{0,61}[a-zA-Z0-9_])?")
TEMPLATE = re.compile(r"\{\{\s*[a-zA-Z][a-zA-Z0-9_]*(?:\.[a-zA-Z0-9_-]+)*\s*\}\}")
FIELDS = {"plex_scan": "library as", "qbit_queue": "category state as",
          "pihole_resolve": "hostname record as", "disk_smart": "drive as",
          "restic_find": "source snapshot path as", "backup_device": "target as"}
OPTIONS = {"plex_scan": {"library": list(LIBRARIES)},
           "qbit_queue": {"category": ["all", *LIBRARIES], "state": list(STATES)},
           "pihole_resolve": {"record": list(RECORDS)},
           "backup_device": {"target": list(SOURCES)}, "restic_find": {"source": list(SOURCES)}}
ZONE = ZoneInfo("@@site.timezone@@")


def options():
    return {"libraries":list(LIBRARIES),"sources":list(SOURCES),
            "queue_states":list(STATES),"dns_records":list(RECORDS)}


def accepted(kind, key, value):
    if (kind,key) in (("restic_find","magnet_hash"),("plex_scan","expected_hash")):
        return isinstance(value,str) and (not value.strip() or bool(MAGNET_HASH.fullmatch(value)))
    if (kind,key)==("plex_scan","verify_seconds"):
        return isinstance(value,str) and (not value.strip() or
             (re.fullmatch(r"[0-9]{1,3}",value) is not None and 5<=int(value)<=PLEX_VERIFY_MAX))
    if not isinstance(value, str) or not value or len(value) > 500:
        return False
    if key in OPTIONS.get(kind, {}):
        return value in OPTIONS[kind][key]
    if key == "hostname":
        return len(value.rstrip(".")) <= 253 and all(
            LABEL.fullmatch(p) for p in value.removesuffix(".").split("."))
    if key == "drive":
        return bool(DEVICE.fullmatch(value))
    if key == "snapshot":
        return bool(SNAPSHOT.fullmatch(value))
    if kind=="qbit_queue":
        if key=="filter":
            return 1<=len(value)<=100 and all(c.isprintable() for c in value)
        if key=="offset":
            return bool(re.fullmatch(r"[0-9]{1,4}",value)) and int(value)<=5000
        if key=="limit":
            return bool(re.fullmatch(r"[0-9]{1,2}",value)) and 1<=int(value)<=25
    if key == "path":
        return (value.startswith("/") and not value.startswith("//") and value != "/"
                and value == str(PurePosixPath(value)) and ".." not in PurePosixPath(value).parts
                and all(c.isprintable() for c in value))
    raise ValueError("Unknown lab block input")


def validate(step):
    kind = step["type"]
    keys=(set(FIELDS[kind].split())-{"as"}) | (OPTIONAL_FIELDS.get(kind,set()) & step.keys())
    for key in keys:
        value = step[key]
        if not accepted(kind, key, value) and not (
                isinstance(value, str) and TEMPLATE.search(value)
                and not re.search(r"[{}]", TEMPLATE.sub("", value))):
            raise ValueError("Invalid "+key+" in "+kind.replace("_", " "))
    if kind=="restic_find" and step.get("magnet_hash","").strip():
        for field,literal in (("source","media"),("path",MAGNET_CATALOG)):
            if step[field]!=literal and not TEMPLATE.search(step[field]):
                raise ValueError("Magnet hash lookup is limited to media’s Magnet catalog")


def https_json(host, port, cafile, tokenfile, path, data, timeout=22):
    token = Path(tokenfile).read_text().strip()
    conn = http.client.HTTPSConnection(host, port,
        context=ssl.create_default_context(cafile=cafile), timeout=timeout)
    try:
        conn.request("POST", path, json.dumps(data),
                     {"Authorization":"Bearer "+token, "Content-Type":"application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError("Lab operation unavailable (HTTP "+str(response.status)+")")
        body = response.read(262145)
        if len(body) > 262144:
            raise RuntimeError("Lab response too large")
        result = json.loads(body)
        if not isinstance(result, dict):
            raise RuntimeError("Invalid lab response")
        return result
    finally:
        conn.close()


def backup(op, params, *, timeout=22):
    return https_json("@@address.backup@@", @@port.backup_agent@@, "/etc/i3mation/backup.crt",
                      "/etc/i3mation/backup.key", "/automation/source", {"op":op, **params},
                      timeout=timeout)


def backup_status(job, *, timeout=8):
    if not isinstance(job,str) or not JOB.fullmatch(job):
        raise ValueError("Use an exact backup job ID")
    data=backup("status", {"job":job}, timeout=timeout)
    if (not isinstance(data,dict) or data.get("job")!=job or data.get("source") not in SOURCES
            or data.get("status") not in ("queued","running","success","partial","failed","cancelled","interrupted")
            or type(data.get("published")) is not bool
            or (data["published"] and (data["status"]!="success" or
                not isinstance(data.get("snapshot"),str) or
                not re.fullmatch(r"[a-f0-9]{64}",data["snapshot"]) or
                type(data.get("finished")) not in (int,float)))):
        raise RuntimeError("Backup coordinator returned no matching job result")
    return data


def lapi(kind, params, preview):
    return https_json("@@address.media@@", 443, "/etc/i3mation/server.crt",
                      "/etc/i3mation/token", "/lapi/v1/run",
                      {"op":"lab_block", "target":kind, "params":params,
                       "confirm":kind in ("plex_scan","service","plex_import_retry") and not preview})["result"]


def plex_wait_budget(step):
    if step.get("type")!="plex_scan" or not step.get("expected_hash","").strip():
        return 0
    seconds=step.get("verify_seconds","").strip()
    return int(seconds) if seconds.isascii() and seconds.isdecimal() else (
        PLEX_VERIFY_MAX if seconds else PLEX_VERIFY_DEFAULT)


def run(step, values, preview, expand, *, sleep=time.sleep):
    kind = step["type"]
    keys=(set(FIELDS[kind].split())-{"as"}) | (OPTIONAL_FIELDS.get(kind,set()) & step.keys())
    params = {k:expand(step[k], values) for k in keys}
    if not all(accepted(kind, k, v) for k, v in params.items()):
        raise ValueError("Expanded lab block values do not match the allowed inputs")
    if kind == "pihole_resolve":
        return resolve(params["hostname"], params["record"])
    if kind == "plex_scan":
        expected=params.get("expected_hash","").strip().lower()
        wait=int(params.get("verify_seconds","").strip() or PLEX_VERIFY_DEFAULT)
        submit={"library":params["library"]}
        if expected:submit["expected_hash"]=expected
        result=lapi(kind,submit,preview)
        proof=result.pop("_evidence",None)
        if (preview or not expected or not result.get("requested") or
                result.get("verification")!="awaiting_item"):
            return result
        if (not isinstance(proof,dict) or not isinstance(proof.get("fingerprint"),str)
                or as_epoch(proof.get("requested_at")) is None):
            return {**result,"state":"unverified","verification":"evidence_unavailable"}
        return wait_plex_item(result,proof,expected,wait,sleep)
    if kind == "restic_find":
        magnet_hash=params.pop("magnet_hash","")
        if not magnet_hash.strip():
            return backup("find",params)
        if (params["source"],params["path"])!=("media",MAGNET_CATALOG):
            raise ValueError("Magnet hash lookup is limited to media’s Magnet catalog")
        result=backup("find",{**params,"magnet_hash":magnet_hash.lower()})
        if set(result)!={"present"} or type(result["present"]) is not bool:
            raise RuntimeError("Backup coordinator did not confirm catalog membership")
        return result
    if kind == "backup_device":
        data = {"source":params["target"]}
        if preview:
            reply = backup("check", data)
            if reply.get("ready") is not True:
                raise RuntimeError("Backup source cannot queue right now")
            return {**reply, "job":None, "queued":False, "preview":True}
        return backup("start", {**data, "day":datetime.now(ZONE).date().isoformat()})
    return lapi(kind, params, preview)


def resolve(hostname, record):
    # A trailing dot prevents search-suffix fallbacks; resolver and server are fixed.
    if not accepted("pihole_resolve", "hostname", hostname) or record not in RECORDS:
        raise ValueError("Invalid DNS query")
    hostname = hostname.removesuffix(".") + "."
    call = subprocess.run(["/bin/dig", "@@@address.pi@@", "+tries=1", "+time=2",
                           "+noall", "+comments", "+answer", "+stats", hostname, record],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=5, check=True)
    return parse_dns(hostname, record, call.stdout)


def parse_dns(hostname, record, output):
    header = re.search(r"status: ([A-Z]+),", output)
    if header is None:
        raise RuntimeError("No Pi-hole DNS reply")
    latency = re.search(r"^;; Query time: (\d+) msec", output, re.M)
    answers = [" ".join(s.split())[:300] for s in output.splitlines()
               if s.strip() and not s.startswith(";")]
    # EDE explicitly reports blocking; a bare NULL/NXDOMAIN is not conclusive.
    blocked = True if re.search(r"^; EDE: (?:15|16|17)\b", output, re.M) else None
    sinkhole = any(a.rsplit(maxsplit=1)[-1] in ("0.0.0.0", "::") for a in answers)
    records=[]
    for line in answers[:20]:
        parts=line.split(maxsplit=4)
        if len(parts)==5 and parts[1].isdigit():
            name,ttl,cls,kind,value=parts
            records.append(dict(name=name,ttl=int(ttl),record_class=cls,type=kind,value=value))
    return dict(hostname=hostname, record=record, status=header[1],
                elapsed_ms=int(latency[1]) if latency else None, answers=answers[:20], records=records,
                blocked=blocked, possible_sinkhole=sinkhole, truncated=len(answers)>20)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise RuntimeError("Unexpected Plex redirection")


def plex_request(path):
    prefs = Path("/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Preferences.xml")
    headers = {"X-Plex-Product":"i3mation",
               "X-Plex-Client-Identifier":"homelab-i3mation"}
    if prefs.exists():
        token = ET.parse(prefs).getroot().get("PlexOnlineToken")
        if token:
            headers["X-Plex-Token"] = token
    with build_opener(NoRedirect()).open(
            Request("http://127.0.0.1:@@port.plex@@"+path, headers=headers), timeout=5) as response:
        data = response.read(1048577)
        if len(data) > 1048576:
            raise RuntimeError("Unexpected Plex response")
        return data


def plex_section(library,request):
    if library not in LIBRARIES:
        raise ValueError("Unknown Plex library")
    root=ET.fromstring(request("/library/sections"))
    ids=[n.get("key","") for n in root.findall("Directory") if n.get("title")==library]
    if len(ids)!=1 or not re.fullmatch(r"[0-9]{1,10}",ids[0]):
        raise RuntimeError("Plex library missing or ambiguous")
    return ids[0]


def catalog_read(path):
    db=sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=2)
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def history_args(argument):
    data={"category":"all" if argument=="-" else argument}
    if argument.startswith("{"):
        try:
            data=json.loads(argument)
        except ValueError:
            raise ValueError("Use JSON with category, state, offset and limit") from None
        if not isinstance(data,dict) or set(data)-{"category","state","offset","limit"}:
            raise ValueError("Use JSON with category, state, offset and limit")
    category,state,offset,limit=(data.get("category","all"),data.get("state","all"),
                                 data.get("offset",0),data.get("limit",25))
    if (category not in ("all",*LIBRARIES) or not isinstance(state,str) or state not in HISTORY_STATES or
            type(offset) is not int or not 0<=offset<=5000 or type(limit) is not int or not 1<=limit<=25):
        raise ValueError("Choose an eligible category/state and a page of 1–25 rows")
    return category,state,offset,limit


def clean_catalog_title(value):
    title=" ".join(str(value or "").split())[:180]
    if re.search(r"[\\/]|(?:magnet|https?|file):",title,re.I):
        return None
    return "".join(c for c in title if c.isprintable()) or None


def download_history(argument, catalog=MAGNET_CATALOG):
    category,state,offset,limit=history_args(argument)
    where=HISTORY_STATES[state]
    params=()
    if category!="all":
        where+=" AND category=?"
        params=(category,)
    with closing(catalog_read(catalog)) as db:
        db.execute("BEGIN")
        count=db.execute("SELECT count(*) FROM magnets WHERE "+where,params).fetchone()[0]
        rows=db.execute("SELECT hash,name,category,first_seen,completed_at,archived_at FROM magnets "
                        "WHERE "+where+" ORDER BY coalesce(archived_at,completed_at,first_seen) DESC,hash "
                        "LIMIT ? OFFSET ?",(*params,limit,offset)).fetchall()
    items=[{"hash":h,"name":clean_catalog_title(name),"category":c if c in LIBRARIES else None,
            "state":"archived" if a is not None else "completed" if d is not None else "pending",
            "first_seen":as_epoch(seen),"completed_at":as_epoch(d),"archived_at":as_epoch(a)}
           for h,name,c,seen,d,a in rows if isinstance(h,str) and MAGNET_HASH.fullmatch(h)]
    more=offset+limit<count
    return {"count":count,"items":items,"offset":offset,"limit":limit,"truncated":more,
            "next_offset":offset+limit if more and offset+limit<=5000 else None}


def as_epoch(value):
    if type(value) in (int,float) and math.isfinite(value) and 0<value<2**40:
        return value
    if isinstance(value,str) and len(value)<=40:
        try:
            d=datetime.fromisoformat(value)
            return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
        except (OSError,OverflowError,ValueError):
            pass
    return None


def media_fingerprint(path,info):
    return hashlib.sha256(repr((str(path),info.st_dev,info.st_ino,info.st_size,
                                 info.st_mtime_ns,info.st_ctime_ns)).encode()).hexdigest()


def plex_scan_evidence(library,section,expected_hash, *, catalog=MAGNET_CATALOG, plex=PLEX_DB, media=MEDIA_ROOT):
    if (library not in LIB_DIRS or not re.fullmatch(r"[0-9]{1,10}",section)
            or not MAGNET_HASH.fullmatch(expected_hash)):
        raise ValueError("Choose an exact expected Magnet hash and library")
    with closing(catalog_read(catalog)) as db:
        row=db.execute("SELECT content_path,completed_at FROM magnets WHERE hash=?",
                       (expected_hash.lower(),)).fetchone()
    if not row or type(row[1]) not in (int,float) or not row[1] or not row[0]:
        return {"state":"no_completed_catalog_item"}
    try:
        path=Path(row[0]).resolve(strict=True)
        root=(media/LIB_DIRS[library]).resolve(strict=True)
        if not root.is_relative_to(media.resolve()) or not path.is_relative_to(root):
            return {"state":"outside_intended_library"}
        info=path.stat()
        if stat.S_ISDIR(info.st_mode):
            # A bounded, flat single-video folder gives one exact media part.
            # Multi-file packs/subtrees cannot establish a particular item.
            candidate=None
            with os.scandir(path) as entries:
                for number,entry in enumerate(entries):
                    if number>=64 or entry.is_dir(follow_symlinks=False):
                        return {"state":"not_a_single_media_file"}
                    if Path(entry.name).suffix.lower() not in PLEX_EXTENSIONS:
                        continue
                    if candidate is not None or not entry.is_file(follow_symlinks=False):
                        return {"state":"not_a_single_media_file"}
                    candidate=Path(entry.path)
            if candidate is None:
                return {"state":"not_a_single_media_file"}
            path=candidate.resolve(strict=True)
            if not path.is_relative_to(root):
                return {"state":"outside_intended_library"}
            info=path.stat()
        if not stat.S_ISREG(info.st_mode):
            return {"state":"not_a_single_media_file"}
    except (OSError,RuntimeError,TypeError,ValueError):
        return {"state":"media_file_unavailable"}
    fingerprint=media_fingerprint(path,info)
    with closing(catalog_read(plex)) as db:
        if not db.execute("SELECT 1 FROM library_sections WHERE id=? AND name=?",
                          (int(section),library)).fetchone():
            return {"state":"library_does_not_match"}
        indexed=db.execute("""SELECT p.created_at,m.added_at,p.size
            FROM media_parts p JOIN media_items i ON p.media_item_id=i.id
            JOIN metadata_items m ON i.metadata_item_id=m.id
            WHERE p.file=? AND i.library_section_id=? AND m.library_section_id=?
              AND p.deleted_at IS NULL AND i.deleted_at IS NULL AND m.deleted_at IS NULL LIMIT 2""",
            (str(path),int(section),int(section))).fetchall()
    if not indexed:
        return {"state":"not_indexed","fingerprint":fingerprint}
    if len(indexed)!=1 or indexed[0][2]!=info.st_size:
        return {"state":"ambiguous_or_stale_index"}
    found,added,_=indexed[0]
    return {"state":"indexed","fingerprint":fingerprint,
            "indexed_at":max((x for x in (as_epoch(found),as_epoch(added)) if x is not None),default=None)}


def media_mount_matches(root,expected_dev):
    """Validate an actual bind mount and the device validated by Proxmox."""
    if not re.fullmatch(r"[0-9]{1,8}:[0-9]{1,8}",expected_dev):
        return False
    try:
        info=root.stat()
        if root.resolve(strict=True)!=root or f"{os.major(info.st_dev)}:{os.minor(info.st_dev)}"!=expected_dev:
            return False
        check=subprocess.run(["/usr/bin/findmnt","-rn","--mountpoint",str(root),"-o","MAJ:MIN"],
                             stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=2)
        return check.returncode==0 and check.stdout.strip()==expected_dev
    except (OSError,RuntimeError,subprocess.SubprocessError):
        return False


def plex_can_read(path):
    try:
        check=subprocess.run(["/usr/sbin/runuser","-u","plex","--","/usr/bin/test","-r",str(path)],
                             stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=2)
        return check.returncode==0
    except (OSError,subprocess.SubprocessError):
        return False


def plex_partial_version(request):
    root=ET.fromstring(request("/identity"))
    version=re.match(r"([0-9]+)\.([0-9]+)\.([0-9]+)\.([0-9]+)",root.get("version",""))
    return version is not None and tuple(map(int,version.groups()))>=(1,20,0,3125)


def isolated_media_folder(path,library_root,expected_dev):
    folder=path if path.is_dir() else path.parent
    if folder==library_root or not folder.is_relative_to(library_root):
        return None
    found=None
    with os.scandir(folder) as entries:
        for number,entry in enumerate(entries):
            if number>=64 or entry.is_symlink() or entry.is_dir(follow_symlinks=False):
                return None
            if Path(entry.name).suffix.casefold() not in PLEX_EXTENSIONS:
                continue
            if found is not None or not entry.is_file(follow_symlinks=False):
                return None
            found=Path(entry.path)
    if found is None or (not path.is_dir() and path!=found):
        return None
    info=found.stat(follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode) or info.st_size<=0 or
            f"{os.major(info.st_dev)}:{os.minor(info.st_dev)}"!=expected_dev):
        return None
    return folder,found,info


def plex_import_retry(expected_hash,mount_dev,preview,library=None,fingerprint=None, *,
                      request=plex_request,catalog=MAGNET_CATALOG,plex=PLEX_DB,
                      media=MEDIA_ROOT,mount_matches=media_mount_matches,readable=plex_can_read,
                      now=time.time):
    """Verify and optionally partial-scan only one isolated, exact catalog item."""
    def outcome(state,**fields):
        return {"state":state,"requested":False,**fields}

    if not MAGNET_HASH.fullmatch(expected_hash) or (library is not None and library not in LIB_DIRS):
        raise ValueError("Unknown exact Plex import input")
    if not preview and (not library or not isinstance(fingerprint,str) or not re.fullmatch(r"[a-f0-9]{64}",fingerprint)):
        raise ValueError("Missing exact retry preflight")
    if not mount_matches(media,mount_dev):
        return outcome("media_mount_missing_or_wrong")
    with closing(catalog_read(catalog)) as db:
        row=db.execute("SELECT content_path,completed_at FROM magnets WHERE hash=?",
                       (expected_hash.lower(),)).fetchone()
    completed=as_epoch(row[1]) if row else None
    if not row or not row[0] or completed is None or not 20*60<=now()-completed<=7*86400:
        return outcome("no_overdue_completed_item")
    try:
        path=Path(row[0]).resolve(strict=True)
        relative=path.relative_to(media)
        inferred={folder:name for name,folder in LIB_DIRS.items()}.get(relative.parts[0])
    except (OSError,ValueError,RuntimeError,IndexError,TypeError):
        return outcome("media_path_unavailable")
    if not inferred or (library is not None and library!=inferred):
        return outcome("outside_intended_library")
    library=inferred
    root=media/LIB_DIRS[library]
    try:
        if root.resolve(strict=True)!=root:
            return outcome("outside_intended_library")
        sections=ET.fromstring(request("/library/sections"))
        matches=[x for x in sections.findall("Directory") if x.get("title")==library]
        if len(matches)!=1 or not re.fullmatch(r"[0-9]{1,10}",matches[0].get("key","")):
            return outcome("library_does_not_match")
        section=matches[0].attrib["key"]
        if str(root) not in [str(Path(x.attrib["path"]).resolve(strict=True)) for x in
                             matches[0].findall("Location") if x.get("path")]:
            return outcome("library_does_not_match")
        stable=plex_scan_evidence(library,section,expected_hash,catalog=catalog,plex=plex,media=media)
        exact=stable.get("fingerprint")
        if stable["state"]=="indexed" and exact:
            if not mount_matches(media,mount_dev) or path.stat().st_dev!=media.stat().st_dev:
                return outcome("media_mount_missing_or_wrong")
            return outcome("indexed",library=library,fingerprint=exact,indexed_at=stable.get("indexed_at"))
        if stable["state"]!="not_indexed":
            return outcome(stable["state"])
        scoped=isolated_media_folder(path,root,mount_dev)
        if scoped is None:
            return outcome("no_isolated_subfolder")
        folder,item,info=scoped
        if not readable(item):
            return outcome("plex_cannot_read_file")
        if exact!=media_fingerprint(item,info) or (not preview and exact!=fingerprint):
            return outcome("media_file_changed")
        if not plex_partial_version(request):
            return outcome("partial_scan_not_supported")
        if not mount_matches(media,mount_dev):
            return outcome("media_mount_missing_or_wrong")
        if preview:
            return outcome("not_indexed",library=library,fingerprint=exact)
        # Refuse a broad library refresh. Plex's documented path parameter
        # always points to the isolated subdirectory already verified above.
        retry=isolated_media_folder(path,root,mount_dev)
        if not retry or media_fingerprint(retry[1],retry[2])!=exact or retry[0]!=folder:
            return outcome("media_file_changed")
    except (OSError,ValueError,TypeError,ET.ParseError,sqlite3.Error,RuntimeError):
        return outcome("plex_precheck_unavailable")
    try:
        request("/library/sections/"+section+"/refresh?"+urlencode({"path":str(folder)}))
    except (OSError,ValueError,RuntimeError,http.client.HTTPException):
        # This reply is ambiguous: never authorize another automatic attempt.
        return outcome("delivery_unknown",library=library,fingerprint=exact)
    return {"state":"requested","requested":True,"library":library,"fingerprint":exact}


def plex_scan(library,preview,request=plex_request,*,expected_hash=None,evidence=plex_scan_evidence,clock=time.time):
    section=plex_section(library,request)
    result={"library":library,"section_id":section,"preview":preview,"requested":False,
            "state":"preview" if preview else "unverified","item_verified":False,
            "scan_completion_verified":False,"verification":"not_configured"}
    if expected_hash:
        pre=evidence(library,section,expected_hash)
        result["verification"]=pre["state"]
        if pre["state"] not in ("not_indexed","indexed"):
            return result
    if preview:
        return result
    # Current Plex refresh endpoint queues work but provides no verified handle
    # in the supported response. A successful reply is not scan completion.
    requested_at=clock()
    request("/library/sections/"+section+"/refresh")
    result.update(requested=True,state="requested")
    if expected_hash and pre["state"]=="not_indexed":
        result.update(verification="awaiting_item",_evidence={
            "fingerprint":pre["fingerprint"],"requested_at":requested_at})
    elif expected_hash:
        result["verification"]="already_indexed"
    return result


def wait_plex_item(result,proof,expected_hash,seconds,sleep,clock=time.monotonic,query=None):
    lookup=query or lapi
    deadline=clock()+seconds
    remaining=seconds
    while remaining>0:
        pause=min(3,remaining,max(0,deadline-clock()))
        if not pause:break
        sleep(pause)
        remaining-=pause
        try:
            read=lookup("plex_scan_evidence",{"library":result["library"],
                "section":result["section_id"],"expected_hash":expected_hash},True)
        except (RuntimeError,OSError,ValueError,TypeError,KeyError,http.client.HTTPException):
            return {**result,"state":"unverified","verification":"evidence_unavailable"}
        if not isinstance(read,dict) or read.get("state") not in ("indexed","not_indexed"):
            return {**result,"state":"unverified","verification":"exact_item_unavailable"}
        if read.get("fingerprint")!=proof.get("fingerprint"):
            return {**result,"state":"unverified","verification":"media_file_changed"}
        if read["state"]=="indexed":
            stamp=read.get("indexed_at")
            start=as_epoch(proof["requested_at"])
            if start is not None and type(stamp) in (int,float) and math.ceil(start)<=stamp<=time.time()+1:
                return {**result,"state":"item_verified","verification":"exact_item_indexed_after_request",
                        "item_verified":True,"item_indexed_at":stamp}
            return {**result,"state":"unverified","verification":"index_timestamp_not_new"}
    return {**result,"state":"unverified","verification":"timed_out"}


def queue_result(rows, category, state, filter="-", offset="0", limit="25"):
    if not all(accepted("qbit_queue", k, v) for k,v in
            dict(category=category,state=state,filter=filter,offset=offset,limit=limit).items()):
        raise ValueError("Invalid qBittorrent queue filters or page")
    start,take=int(offset),int(limit)
    term=filter.casefold()
    exact=bool(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}",term))
    states = {
      "downloading":{"downloading","forcedDL","stalledDL","queuedDL","metaDL","forcedMetaDL"},
      "paused":{"pausedDL","stoppedDL","pausedUP","stoppedUP"},
      "active":{"downloading","uploading","forcedDL","forcedUP"},
      "stalled":{"stalledDL","stalledUP"},
      "error":{"error","missingFiles","unknown"},
    }
    def matches(row):
        if category != "all" and row.get("category") != category:
            return False
        if term!="-" and (str(row.get("hash","")).casefold()!=term if exact else
                          term not in str(row.get("name","")).casefold()):
            return False
        return (state == "all" or row.get("state") in states.get(state,set()) or
                (state == "completed" and row.get("progress")==1 and row.get("amount_left")==0))
    matches = [r for r in rows if matches(r)]
    matches.sort(key=lambda r:(int(r.get("added_on",0)),str(r.get("hash",""))),reverse=True)
    items = []
    for r in matches[start:start+take]:
        label = "".join(c for c in str(r.get("name","")) if c.isprintable())[:180]
        eta = r.get("eta")
        items.append(dict(name=label,hash=r.get("hash") if re.fullmatch("[a-f0-9]{40}|[a-f0-9]{64}",str(r.get("hash"))) else None, category=str(r.get("category",""))[:50],
                          state=str(r.get("state",""))[:30], progress=r.get("progress"),
                          down_bps=r.get("dlspeed"), up_bps=r.get("upspeed"),
                          eta_seconds=eta if isinstance(eta,int) and 0<=eta<8640000 else None))
    more=start+take<len(matches)
    return {"count":len(matches),"items":items,"truncated":more,"offset":start,"limit":take,
            "next_offset":start+take if more and start+take<=5000 else None}


def smart_result(path, data, returncode):
    flags = returncode & 0xff
    ata = {str(row.get("id")):row.get("raw",{}).get("value")
           for row in data.get("ata_smart_attributes",{}).get("table",[])}
    nvme = data.get("nvme_smart_health_information_log",{})
    status = data.get("smart_status",{}).get("passed")
    available=status is not None or bool(ata or nvme)
    messages=data.get("smartctl",{}).get("messages",[])
    standby=any(re.search(r"\b(?:standby|sleep)\s+mode\b",str(m.get("string","")),re.I)
                for m in messages if isinstance(m,dict))
    reason=None if available else ("standby" if standby else "device_access" if flags&2 else
                                   "command_failed" if flags&4 else "unreported")
    return {"drive":path,"available":available,"unavailable_reason":reason,
            "health":"passed" if status is True else "failed" if status is False else "unknown",
            "temperature_c":data.get("temperature",{}).get("current",nvme.get("temperature")),
            "power_on_hours":data.get("power_on_time",{}).get("hours",nvme.get("power_on_hours")),
            "reallocated_sectors":ata.get("5"), "pending_sectors":ata.get("197"),
            "uncorrectable_sectors":ata.get("198"), "crc_errors":ata.get("199"),
            "media_errors":nvme.get("media_errors"), "percentage_used":nvme.get("percentage_used"),
            "critical_warning":nvme.get("critical_warning"), "smartctl_flags":flags}


def disk_smart(drive):
    if not DEVICE.fullmatch(drive):
        raise ValueError("Choose a Proxmox disk by /dev name")
    path = "/dev/"+drive.split("/")[-1]
    inventory = subprocess.run(["/usr/bin/lsblk","-Jbdp","-o","PATH,TYPE,MODEL,TRAN,ROTA,SIZE"],
                               capture_output=True,text=True,timeout=3,check=True)
    devices=json.loads(inventory.stdout)["blockdevices"]
    disk=next((d for d in devices if d.get("path")==path and d.get("type")=="disk"),None)
    if disk is None:
        raise ValueError("Not a present Proxmox physical disk")
    run = subprocess.run(["/usr/sbin/smartctl","-j","-H","-A","-n","standby",path],
                         stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=9)
    return {**smart_result(path,json.loads(run.stdout or "{}"),run.returncode),
            "sample_epoch":time.time(),"model":str(disk.get("model") or "").strip()[:100],
            "transport":disk.get("tran"),"rotational":disk.get("rota"),"capacity_bytes":disk.get("size")}


def media_args(action,arg):
    if action=="TV now":
        if arg!="-" and (not 1<=len(arg)<=80 or not all(c.isprintable() for c in arg)):
            raise ValueError("Use a TV channel name or ID")
        return {"channel":None if arg=="-" else arg.casefold()}
    data={"library":None if arg=="-" else arg}
    if action=="Plex recently added" and arg.startswith("{"):
        try:
            data=json.loads(arg)
        except ValueError:
            raise ValueError("Use JSON with library and limit") from None
        if not isinstance(data,dict) or set(data)-{"library","limit"}:
            raise ValueError("Use JSON with library and limit")
    library,limit=data.get("library"),data.get("limit",20 if action=="Plex recently added" else 25)
    if library not in (None,"-",*LIBRARIES) or type(limit) is not int or not 1<=limit<=25:
        raise ValueError("Choose a Plex library and a limit from 1 to 25")
    return {"library":None if library=="-" else library,"limit":limit}


def plex_items(action,arg,request):
    p=media_args(action,arg)
    library,limit=p["library"],p["limit"]
    if action=="Plex recently added":
        path="/library"
        if library:
            path+="/sections/"+plex_section(library,request)
        path+="/recentlyAdded?X-Plex-Container-Size="+str(limit)+"&X-Plex-Container-Start=0"
    elif action=="Plex streams":
        path="/status/sessions"
    else:
        path="/library/sections"
    root=ET.fromstring(request(path))
    items=list(root)
    if library and action=="Plex libraries":
        items=[x for x in items if x.get("title")==library]
    elif library and action=="Plex streams":
        section=plex_section(library,request)
        items=[x for x in items if x.get("librarySectionID")==section or x.get("librarySectionTitle")==library]
    keys={"title","type","year","duration","viewOffset","addedAt","totalSize","librarySectionTitle"}
    results=[]
    for x in items[:limit]:
        item={k:v for k,v in x.attrib.items() if k in keys}
        if action=="Plex libraries" and re.fullmatch(r"[0-9]{1,10}",x.get("key","")):
            item["section_id"]=x.attrib["key"]
        results.append(item)
    return {"count":len(items),"items":results,"library":library,"limit":limit,
            "truncated":len(items)>limit}


def tv_items(guide,viewers,now,channel):
    result=[]
    for c in guide["channels"]:
        ident=str(c["id"])
        if channel is not None and channel not in (ident.casefold(),c["name"].casefold()):
            continue
        slot=next(({k:p[k] for k in ("title","start","end") if k in p}
                   for p in c["programs"] if p["start"]<=now<p["end"]),None)
        result.append(dict(id=c["id"],name=c["name"],
                           viewers=viewers.get(ident,0) if viewers is not None else None,now=slot))
    return {"viewers":sum(x["viewers"] for x in result) if viewers is not None else None,
            "channels":result}


def media_service(action,arg,preview):
    if action=="Recent downloads":
        return download_history(arg)
    if action in ("Plex streams","Plex recently added","Plex libraries"):
        return plex_items(action,arg,plex_request)
    if action=="TV now":
        import sqlite3
        channel=media_args(action,arg)["channel"]
        now=time.time()
        with sqlite3.connect("file:/var/lib/homelab-tv/tv.sqlite3?mode=ro",uri=True) as db:
            day=datetime.now(ZONE).date().isoformat()
            row=db.execute("SELECT data FROM days WHERE day=?",(day,)).fetchone()
        if not row:raise ValueError('Guide not ready')
        try:
            snapshot=json.loads(Path('/run/homelab-tv/viewer-counts.json').read_text())
            viewers=snapshot['counts'] if 0<=now-snapshot['stamp']<=30 else None
        except (OSError,ValueError,KeyError):viewers=None
        return tv_items(json.loads(row[0]),viewers,now,channel)
    if action=="Refresh saved page":
        if preview or not re.fullmatch('[0-9a-f]{24}',arg):raise ValueError()
        sys.path.insert(0,'/opt/i3nternet')
        import saved_pages
        page=saved_pages.get(arg)
        if not page:raise ValueError('Unknown saved page')
        snapshot=saved_pages.snapshot(page['url'])
        if snapshot['url']!=page['url']:raise ValueError('Saved URL changed')
        return saved_pages.save(snapshot['token'])
    if action not in ('Torrent transfers','Pause torrent','Resume torrent','Download limit','Upload limit'):
        raise ValueError('Unknown media action')
    sys.path.insert(0,'/opt/magnet-drop')
    from server import QB
    try:
        if action=='Torrent transfers':
            data=json.loads(QB.call('transfer/info'))
            return {k:data.get(k) for k in ('dl_info_speed','up_info_speed','dl_info_data','up_info_data','dl_rate_limit','up_rate_limit')}
        if preview:raise ValueError('Confirmation required')
        if action in ('Download limit','Upload limit'):
            if not arg.isdigit() or not 1<=int(arg)<=102400:raise ValueError()
            endpoint='transfer/setDownloadLimit' if action=='Download limit' else 'transfer/setUploadLimit'
            QB.call(endpoint,dict(limit=int(arg)*1024))
        else:
            if not re.fullmatch('[a-fA-F0-9]{40}|[a-fA-F0-9]{64}',arg):raise ValueError()
            modern=int(QB.call('app/version').strip().lstrip(b'v').split(b'.')[0])>=5
            op=('stop' if modern else 'pause') if action=='Pause torrent' else ('start' if modern else 'resume')
            QB.call('torrents/'+op,dict(hashes=arg))
        return dict(requested=action)
    finally:
        if QB.logged_in:QB.raw('auth/logout',{})


def probe(data):
    if not isinstance(data,dict) or set(data)!={"kind","params","preview"}:
        raise ValueError("Invalid probe")
    kind, params, preview = data["kind"],data["params"],data["preview"]
    if kind=="service" and type(preview) is bool and isinstance(params,dict) and set(params)=={"action","argument"}:
        return media_service(params["action"],params["argument"],preview)
    if kind=="plex_import_retry" and type(preview) is bool and isinstance(params,dict) and (
            {"expected_hash","mount_dev"}<=params.keys()<=
            {"expected_hash","mount_dev","library","fingerprint"}) and all(
            isinstance(v,str) for v in params.values()):
        return plex_import_retry(**params,preview=preview)
    if kind=="plex_scan_evidence" and preview is True and isinstance(params,dict) and all(
            isinstance(v,str) for v in params.values()) and set(params)=={"library","section","expected_hash"}:
        return plex_scan_evidence(**params)
    if kind not in ("disk_smart","qbit_queue","plex_scan") or type(preview) is not bool:
        raise ValueError("Unsupported probe")
    required=set(FIELDS[kind].split())-{"as"}
    if not isinstance(params,dict) or not required<=params.keys() or params.keys()-required-OPTIONAL_FIELDS.get(kind,set()) or not all(
            accepted(kind,k,v) for k,v in params.items()):
        raise ValueError("Invalid probe input")
    if kind == "disk_smart":
        return disk_smart(params["drive"])
    if kind == "plex_scan":
        return plex_scan(params["library"],preview,expected_hash=params.get("expected_hash") or None)
    sys.path.insert(0,"/opt/magnet-drop")
    from magnet_catalog import download_rows
    return queue_result(download_rows(),**params)


if __name__ == "__main__":
    if len(sys.argv)!=2 or not re.fullmatch(r"[0-9a-f]{2,1800}",sys.argv[1]):
        sys.exit(2)
    print(json.dumps(probe(json.loads(bytes.fromhex(sys.argv[1])))))
