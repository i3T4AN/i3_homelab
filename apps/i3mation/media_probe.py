"""Fixed CT@@container.media@@ read-only probes used solely by the restricted LAPI bridge."""
import json
import os
from pathlib import Path
import pwd
import re
import sqlite3
import subprocess
import sys
import time

CATALOG = Path("/var/lib/magnet-drop/magnet-catalog.sqlite3")
PLEX = Path("/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.db")
MEDIA = Path("@@path.library@@")
LIBRARIES = {"@@directory.collection@@":"@@library.collection@@","@@directory.films@@":"@@library.films@@","@@directory.extra_films@@":"@@library.extra_films@@","@@directory.series@@":"@@library.series@@","@@directory.extra_series@@":"@@library.extra_series@@"}
MAX_RESULTS = 60


def ro(path):
    return sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=2)


def plex_imports(now=None, catalog=CATALOG, plex=PLEX, media=MEDIA):
    now = time.time() if now is None else now
    with ro(catalog) as db:
        rows = db.execute("""SELECT hash,name,content_path FROM magnets
             WHERE completed_at BETWEEN ? AND ? AND content_path IS NOT NULL
             ORDER BY completed_at DESC LIMIT ?""", (now-7*86400,now-20*60,MAX_RESULTS)).fetchall()
    result = {}
    with ro(plex) as db:
        sections = dict(db.execute("SELECT name,id FROM library_sections"))
        if not sections:
            raise RuntimeError("Plex library metadata unavailable")
        for key,name,value in rows:
            if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})",key):
                continue
            # Preserve absence for known library files only. Unrelated
            # downloader rows and paths resolving outside the library are ignored.
            stored=Path(value)
            if not stored.is_relative_to(media):
                continue
            known=stored.relative_to(media).parts
            if len(known)<2 or known[0] not in LIBRARIES:
                continue
            title=" ".join((name or stored.name).split())[:92]
            try:
                path=stored.resolve()
                if not path.is_relative_to(media/known[0]):
                    continue
                if not path.exists():
                    result[key]=[False,title]
                    continue
                parts=path.relative_to(media).parts
            except (OSError,RuntimeError,TypeError,ValueError):
                result[key]=[False,title]
                continue
            section = sections.get(LIBRARIES[parts[0]])
            if section is None:
                result[key]=[False,title]
                continue
            joined = (section,str(path),str(path)+"/",str(path)+"/")
            present = db.execute("""SELECT 1 FROM media_parts p
                JOIN media_items i ON p.media_item_id=i.id
                JOIN metadata_items m ON i.metadata_item_id=m.id
                WHERE m.library_section_id=? AND (p.file=? OR substr(p.file,1,length(?))=?)
                LIMIT 1""",joined).fetchone() is not None
            result[key] = [present,title]
    return result


def command(*argv):
    try:
        p = subprocess.run(argv,check=False,capture_output=True,text=True,
                           stdin=subprocess.DEVNULL,timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return p.stdout if p.returncode==0 else ""


def guard_matches(text, uid, private):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    counter = r" counter packets \d+ bytes \d+"
    rules = [f'meta skuid {uid} oifname "lo" counter accept']
    if private:
        rules.append(f'meta skuid {uid} oifname "CloudflareWARP" counter accept')
    dest = "@@address.download_gateway@@" if private else "@@site.network@@"
    rules += [f"meta skuid {uid} ip daddr {dest} tcp sport @@port.qbit@@ ct state 0x2 counter accept",
              f"meta skuid {uid} counter reject with icmpx 3"]
    normalized = [re.sub(counter," counter",line).replace("ct state established","ct state 0x2")
                  .replace("reject with icmpx type admin-prohibited","reject with icmpx 3") for line in lines]
    return normalized == ["table inet qbit_warp {","chain output {",
                          "type filter hook output priority -10; policy accept;",*rules,"}","}"]


def warp():
    uid = pwd.getpwnam("torrent").pw_uid
    wan = command("/usr/bin/warp-cli","--accept-tos","status")
    addresses = json.loads(command("/usr/sbin/ip","-n","qbit-warp","-j","address","show","dev","CloudflareWARP") or "[]")
    connected = "Status update: Connected" in wan.splitlines() and any(
        a.get("scope")=="global" for i in addresses for a in i.get("addr_info",[]))
    host = command("/usr/sbin/nft","-nn","list","chain","inet","qbit_warp","output")
    isolated = command("/usr/sbin/ip","netns","exec","qbit-warp","/usr/sbin/nft","-nn","list","chain","inet","qbit_warp","output")
    guard = guard_matches(host,uid,False) and guard_matches(isolated,uid,True)
    pid = command("/usr/bin/systemctl","show","-p","MainPID","--value","qbittorrent.service").strip()
    if pid.isdigit() and int(pid)>0:
        guard = guard and os.stat(f"/proc/{pid}/ns/net").st_ino==os.stat("/run/netns/qbit-warp").st_ino
    return {"connected":connected,"guard":guard}


def main():
    probes = {"plex":plex_imports,"warp":warp}
    if len(sys.argv)!=2 or sys.argv[1] not in probes:
        raise SystemExit(2)
    print(json.dumps(probes[sys.argv[1]]()))


if __name__=="__main__":
    main()
