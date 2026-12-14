"""One unattended scoped scan per Magnet file generation; transport is never retried."""
from contextlib import closing
import math
from pathlib import Path
import re
import sqlite3

import lab_blocks

STATE=Path("/var/lib/i3mation/state.sqlite3")
RETENTION=30*86400
PROBE_LIMIT=4
ATTEMPT_LIMIT=2000
FINGERPRINT=re.compile(r"[a-f0-9]{64}")
TABLE="plex_retry_attempts"
SCHEMA=f"""CREATE TABLE IF NOT EXISTS {TABLE}(
    magnet_hash TEXT NOT NULL,library TEXT NOT NULL,fingerprint TEXT NOT NULL,
    stamp REAL NOT NULL,stage TEXT NOT NULL,title TEXT NOT NULL,
    PRIMARY KEY(magnet_hash,library,fingerprint)
)"""


REASONS={
    "media_mount_missing_or_wrong":"Plex media drive is absent or not the enrolled volume",
    "media_path_unavailable":"the completed media path is unavailable",
    "no_overdue_completed_item":"no matching overdue completed Magnet item",
    "outside_intended_library":"media is not under the intended Plex library",
    "library_does_not_match":"the configured Plex library location could not be verified",
    "no_isolated_subfolder":"no isolated single-video subfolder to scan",
    "not_a_single_media_file":"the catalog item is not an unambiguous media file",
    "media_file_unavailable":"the media file is missing or unavailable",
    "plex_cannot_read_file":"Plex cannot read the expected media file",
    "media_file_changed":"the media file changed during preflight",
    "partial_scan_not_supported":"the Plex server cannot confirm partial-scan support",
    "ambiguous_or_stale_index":"the Plex index has ambiguous or stale file metadata",
    "plex_precheck_unavailable":"Plex or its index could not be checked",
    "not_indexed":"the exact file is not indexed",
    "delivery_unknown":"delivery of the partial scan request was not confirmed",
    "state_unavailable":"the retry ledger is unavailable; no scan was requested",
    "cooldown":"a different file generation is still within the retry cooldown",
    "indexed":"the exact file is currently indexed",
}


def title_safe(title):
    return lab_blocks.clean_catalog_title(title) or "Magnet item"


def reason(title,result):
    return title+" · "+REASONS.get(result.get("state"),"verification unavailable")


def read_ledger(path,stamp):
    if not path.is_file():
        return {}
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        db.row_factory=sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(TABLE,)).fetchone():
            return {}
        rows=db.execute(f"SELECT * FROM {TABLE} WHERE stamp>=? ORDER BY stamp DESC LIMIT ?",
                        (stamp-RETENTION,ATTEMPT_LIMIT)).fetchall()
    result={}
    for row in rows:
        result.setdefault(row["magnet_hash"],dict(row))
    return result


def claim(path,key,library,fingerprint,stamp,title,cooldown):
    with closing(sqlite3.connect(path,timeout=3)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(SCHEMA)
        db.execute(f"DELETE FROM {TABLE} WHERE stamp<?",(stamp-RETENTION,))
        # Preserve every attempted generation, even if a newer file appears
        # temporarily and subsequently reverts to the original fingerprint.
        if db.execute(f"SELECT 1 FROM {TABLE} WHERE magnet_hash=? AND library=? AND fingerprint=?",
                      (key,library,fingerprint)).fetchone():
            return "already_attempted"
        if db.execute(f"SELECT 1 FROM {TABLE} WHERE magnet_hash=? AND library=? AND stamp>?",
                      (key,library,stamp-cooldown)).fetchone():
            return "cooldown"
        if db.execute(f"SELECT count(*) FROM {TABLE}").fetchone()[0]>=ATTEMPT_LIMIT:
            return "state_unavailable"
        db.execute(f"INSERT INTO {TABLE} VALUES(?,?,?,?,'reserved',?)",
                   (key,library,fingerprint,stamp,title))
    # Committed before submission: an ambiguous timeout or process restart
    # must not open a window to dispatch the same scan twice.
    return "reserved"


def mark(path,key,library,fingerprint,stage):
    with closing(sqlite3.connect(path,timeout=3)) as db,db:
        db.execute(f"UPDATE {TABLE} SET stage=? WHERE magnet_hash=? AND library=? AND fingerprint=?",
                   (stage,key,library,fingerprint))


def observe(lookup,key,library=None,proof=None):
    params={"expected_hash":key}
    if library is not None:params["library"]=library
    if proof is not None:params["fingerprint"]=proof
    try:
        reply=lookup("plex_import_retry",params,proof is None)
        if not isinstance(reply,dict) or not isinstance(reply.get("state"),str) or type(reply.get("requested")) is not bool:
            raise ValueError()
        if proof is None and reply["requested"]:
            raise RuntimeError()
        return reply
    except Exception:
        # The HTTP request may have been accepted even if the reply was lost.
        # Persist uncertainty and verify later, never retry transport.
        return {"state":"delivery_unknown" if proof is not None else "plex_precheck_unavailable","requested":False}


def evaluate(readings,now,*,preview=False,enabled=True,cooldown_seconds=21600,recheck_seconds=180,
             title_filter="",lookup=None,state=None):
    """Return bounded monitor samples; queued scans are rechecked on later ticks."""
    if not enabled:return readings
    lookup=lookup or lab_blocks.lapi
    path=Path(state or STATE)
    stamp=now.timestamp()
    cooldown_seconds=max(60,min(86400,int(cooldown_seconds)))
    recheck_seconds=max(30,min(3600,int(recheck_seconds)))
    out=dict(readings)
    try:
        ledger=read_ledger(path,stamp)
    except (OSError,ValueError,sqlite3.Error):
        return {k:(ok,reason(title_safe(title),{"state":"state_unavailable"})) if ok is False else (ok,title)
                for k,(ok,title) in out.items()}
    # A prior exact attempt must not be counted as recovered just because the
    # coarse monitor stopped listing it (media gone, truncated or aged out).
    overdue=set()
    for key,prior in ledger.items():
        age=stamp-prior["stamp"]
        if (prior["stage"] not in ("indexed","verified") and age<7*86400 and
                title_filter.casefold() in prior["title"].casefold()):
            if key not in out:
                out[key]=(None,prior["title"])
            overdue.add(key)
    real=[k for k,(ok,_) in out.items() if lab_blocks.MAGNET_HASH.fullmatch(k)
          and (ok is False or k in overdue)]
    if not real:return out
    if "Imports" in out and out["Imports"]==(True,""):
        out.pop("Imports")
    # Rotate budgeted checks at each minute, without scanning more than once
    # per invocation. Pending verifications leave the alert sample unknown.
    delay_checked=set()
    for key in real:
        prior=ledger.get(key)
        if prior and prior["stage"] in ("reserved","requested","delivery_unknown") and stamp-prior["stamp"]<recheck_seconds:
            out[key]=(None,title_safe(out[key][1])+" · partial scan awaiting exact Plex verification")
            delay_checked.add(key)
    candidates=sorted(set(real)-delay_checked)
    offset=(int(stamp)//60)%len(candidates) if candidates else 0
    selected=(candidates[offset:]+candidates[:offset])[:PROBE_LIMIT]
    for key in set(candidates)-set(selected):
        out[key]=(None,title_safe(out[key][1])+" · exact Plex verification queued")
    attempted=False
    for key in selected:
        prior=ledger.get(key)
        title=title_safe(out[key][1])
        data=observe(lookup,key,prior["library"] if prior else None)
        current=data.get("state")
        lib=data.get("library")
        proof=data.get("fingerprint")
        exact=lib in lab_blocks.LIBRARIES and isinstance(proof,str) and FINGERPRINT.fullmatch(proof)
        if current=="indexed" and exact:
            if prior and (prior["library"]!=lib or prior["fingerprint"]!=proof):
                out[key]=(False,title+" · indexed file differs from the retry target")
                continue
            if prior and prior["stage"] not in ("indexed","verified"):
                indexed=lab_blocks.as_epoch(data.get("indexed_at"))
                if indexed is None or not math.ceil(prior["stamp"])<=indexed<=stamp+1:
                    out[key]=(False,title+" · Plex has an exact index entry, but its freshness could not be verified")
                    continue
            out[key]=(True,title+" · exact item is indexed in "+lib)
            if prior and not preview:
                try:mark(path,key,lib,proof,"verified")
                except (OSError,sqlite3.Error):pass
            continue
        if current!="not_indexed" or not exact:
            out[key]=(False,reason(title,data))
            continue
        if prior and lib==prior["library"] and proof==prior["fingerprint"]:
            stage=prior["stage"]
            note=("still not indexed after the targeted Plex scan request" if stage=="requested" else
                  "still not indexed; previous scan delivery was not confirmed" if stage in ("reserved","delivery_unknown") else
                  "still not indexed; the previous attempt was blocked or already used")
            out[key]=(False,title+" · "+note)
            continue
        if preview:
            out[key]=(False,title+" · would request one targeted partial scan")
            continue
        if attempted:
            out[key]=(None,title+" · exact Plex verification queued")
            continue
        try:
            result=claim(path,key,lib,proof,stamp,title,cooldown_seconds)
        except (OSError,sqlite3.Error):
            result="state_unavailable"
        if result!="reserved":
            detail=REASONS.get(result,"automatic scan already attempted for this file generation")
            out[key]=(False,title+" · "+detail)
            continue
        attempted=True
        reply=observe(lookup,key,lib,proof)
        matched=(reply.get("library")==lib and reply.get("fingerprint")==proof)
        queued=matched and reply["state"]=="requested" and reply["requested"]
        already=matched and reply["state"]=="indexed" and not reply["requested"]
        uncertain=(reply.get("state") in ("requested","delivery_unknown") or reply["requested"]) and not queued
        stage="requested" if queued else "indexed" if already else "delivery_unknown" if uncertain else "blocked"
        try:mark(path,key,lib,proof,stage)
        except (OSError,sqlite3.Error):pass
        if queued or uncertain:
            out[key]=(None,title+" · partial scan awaiting exact Plex verification")
        elif already:
            out[key]=(True,title+" · exact item was already indexed")
        else:
            out[key]=(False,reason(title,reply))
    return out
