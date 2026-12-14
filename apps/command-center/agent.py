#!/usr/bin/python3
"""Restricted SSH collector: JSON health snapshots and fixed administrative actions."""
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import time

SERVICES = ['plexmediaserver', 'qbittorrent', 'magnet-drop', 'homelab-tv', 'i3mation', 'sentinal', 'lapi', 'sentinal-agent', 'tailscaled', 'command-center', 'docker', 'pveproxy', 'pvedaemon', 'pvestatd', 'pve-cluster', 'homelab-backup', 'homelab-backup-agent']
RESTARTABLE = {'plexmediaserver', 'qbittorrent', 'magnet-drop', 'homelab-tv', 'i3mation', 'sentinal', 'lapi', 'sentinal-agent', 'tailscaled', 'command-center', 'docker', 'pveproxy', 'pvedaemon'}

def run(args, timeout=8):
    p = subprocess.run(args, capture_output=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError(p.stderr.decode(errors='replace').strip()[:200] or 'Command failed')
    return p.stdout.decode(errors='replace')

def read(path, default=''):
    try: return Path(path).read_text().strip()
    except OSError: return default

def filesystem(path):
    try:
        s = os.statvfs(path)
        return {'mount': path, 'total': s.f_blocks*s.f_frsize, 'free': s.f_bavail*s.f_frsize, 'used': (s.f_blocks-s.f_bfree)*s.f_frsize}
    except OSError: return None

def linux_drives():
    if not shutil.which('lsblk'): return []
    data = json.loads(run(['lsblk','--json','--bytes','--output','NAME,PATH,TYPE,SIZE,MODEL,SERIAL,TRAN,RM,FSTYPE,UUID,MOUNTPOINTS']))
    pools={}
    if shutil.which('lvs') and os.geteuid()==0:
        try:
            report=json.loads(run(['lvs','--reportformat','json','--units','b','--nosuffix','--options','vg_name,lv_name,lv_path,lv_size,lv_attr,data_percent']))
            for group in report.get('report',[]):
                for pool in group.get('lv',[]):
                    if pool.get('lv_attr','').startswith('t') and pool.get('data_percent','').strip():
                        size=int(float(pool['lv_size']));free=int(size*(100-float(pool['data_percent']))/100)
                        path=pool['lv_path'] or '/dev/mapper/'+pool['vg_name'].replace('-','--')+'-'+pool['lv_name'].replace('-','--')+'-tpool'
                        pools[os.path.realpath(path)]={'mount':'LVM thin pool: '+path,'total':size,'free':free,'used':size-free,'filesystem':'LVM thin pool','uuid':'lvm:'+path,'source':path}
        except Exception:pass
    drives = []
    for d in data.get('blockdevices', []):
        if d.get('type') != 'disk' or d.get('name','').startswith(('loop','ram','zram')): continue
        volumes = []; seen = set()
        def visit(node):
            pool=pools.get(os.path.realpath(node.get('path','')))
            if pool and pool['uuid'] not in seen:
                seen.add(pool['uuid']);volumes.append(pool)
            for mount in node.get('mountpoints') or []:
                if not mount or not mount.startswith('/') or mount.startswith(('/snap/', '/var/lib/docker/')): continue
                uid = node.get('uuid') or node.get('path')
                if uid in seen: continue
                fs = filesystem(mount)
                if fs:
                    seen.add(uid); fs.update(uuid=node.get('uuid'), filesystem=node.get('fstype'), source=node.get('path')); volumes.append(fs)
            for child in node.get('children', []): visit(child)
        visit(d)
        drives.append({'id':d.get('serial') or d['path'], 'name':d.get('model') or d['name'], 'path':d['path'], 'serial':d.get('serial'), 'transport':d.get('tran') or 'internal', 'external':d.get('tran')=='usb' or bool(d.get('rm')), 'size':int(d.get('size') or 0), 'free':sum(v['free'] for v in volumes) if volumes else None, 'volumes':volumes})
    return drives

def firewall_status(container=False):
    """Report local policy, never infer protection from a loader service unit."""
    if sys.platform=='darwin':
        try:
            text=run(['/usr/libexec/ApplicationFirewall/socketfilterfw','--getglobalstate'],timeout=3)
            match=re.search(r'State\s*=\s*(\d+)',text)
            if not match:raise ValueError('Unknown firewall response')
            return {'manager':'macOS application firewall','status':'active' if int(match[1]) else 'inactive','detail':text.strip()}
        except Exception:return {'manager':'macOS application firewall','status':'unknown','detail':'Firewall state could not be read.'}
    inspected=False
    if shutil.which('ufw'):
        try:
            text=run(['ufw','status'],timeout=3)
            if re.search(r'^Status:\s*active\b',text,re.M):return {'manager':'UFW','status':'active','detail':'UFW reports an active firewall policy.'}
            if re.search(r'^Status:\s*inactive\b',text,re.M):inspected=True
        except Exception:pass
    if shutil.which('nft'):
        try:
            objects=json.loads(run(['nft','--json','list','ruleset'],timeout=3)).get('nftables',[]);inspected=True
            tables={(x['chain'].get('family'),x['chain'].get('table')) for x in objects if 'chain' in x and x['chain'].get('type')=='filter' and x['chain'].get('hook')}
            rules=sum(1 for x in objects if 'rule' in x and (x['rule'].get('family'),x['rule'].get('table')) in tables)
            drop=any(x.get('chain',{}).get('policy')=='drop' for x in objects)
            if rules or drop:return {'manager':'nftables','status':'active','detail':str(rules)+' local filter-table rules loaded'+(' with a default-drop policy.' if drop else '.')}
        except Exception:pass
    for binary in ['iptables-save','ip6tables-save']:
        if not shutil.which(binary):continue
        try:
            text=run([binary],timeout=3);inspected=True
            part=re.search(r'(?ms)^\*filter\n(.*?)^COMMIT',text)
            if part and (re.search(r'(?m)^-A ',part[1]) or re.search(r'(?m)^:[^ ]+ DROP ',part[1])):
                return {'manager':'iptables','status':'active','detail':'Local packet-filter policy is loaded ('+binary+').'}
        except Exception:pass
    if inspected:
        return {'manager':'Local firewall','status':'unconfigured' if container else 'inactive','detail':'No local filtering policy detected.'+(' Host-level filtering is separate.' if container else '')}
    return {'manager':'Local firewall','status':'unknown','detail':'Local firewall policy could not be inspected.'}


def telegram_online(pid, path=Path('/var/lib/i3mation/telegram-online')):
    # Successful getUpdates polls renew this marker at least every 25 seconds.
    try:
        return bool(pid and path.read_text()==str(pid) and 0 <= time.time()-path.stat().st_mtime <= 90)
    except (OSError,ValueError):
        return False


def service_status():
    if not shutil.which('systemctl'): return []
    units = [s+'.service' for s in SERVICES]
    text = run(['systemctl','show',*units,'--property=Id,LoadState,ActiveState,SubState,MainPID'])
    result = []
    for block in text.strip().split('\n\n'):
        x = dict(line.split('=',1) for line in block.splitlines() if '=' in line)
        if x.get('LoadState') != 'loaded': continue
        name = x.get('Id','').removesuffix('.service')
        result.append({'id':name,'status':x.get('ActiveState'),'detail':x.get('SubState'),'pid':int(x.get('MainPID','0')),'restartable':name in RESTARTABLE and os.geteuid()==0})
        if name=='i3mation':
            result[-1]['telegram_online']=x.get('ActiveState')=='active' and telegram_online(result[-1]['pid'])
    return result


def sensor_slug(value):
    return re.sub(r'[^a-z0-9_-]+','-',value.lower()).strip('-_')[:32]


def sensor_value(path):
    try:
        value=int(read(path))/1000
        return value if -40<=value<150 else None
    except (ValueError, OverflowError):
        return None


def linux_thermal(thermal=Path('/sys/class/thermal'), hwmon=Path('/sys/class/hwmon'), *, named=True):
    """Preserve the legacy thermal-zone aggregate and separately carry stable labels."""
    zones=sorted(thermal.glob('thermal_zone*'))
    legacy=[v for p in zones if (v:=sensor_value(p/'temp')) is not None and 0<v<150]
    reported={}
    if not named:
        return max(legacy,default=None),reported

    def add(ident,label,source,value):
        if ident in reported:
            reported[ident]=None
        elif len(reported)<48:
            label=' '.join(''.join(c for c in label if c.isprintable()).split())[:72]
            reported[ident]=dict(label=label or ident,source=source,celsius=value)

    for p in zones:
        if not re.fullmatch(r'thermal_zone[0-9]+',p.name):continue
        sensor_type=sensor_slug(read(p/'type'))
        if sensor_type:
            add('thermal/'+sensor_type,read(p/'type').replace('_',' '),'thermal zone',sensor_value(p/'temp'))

    for p in sorted(hwmon.glob('hwmon*')):
        driver=sensor_slug(read(p/'name'))
        if not driver or not re.fullmatch(r'hwmon[0-9]+',p.name):continue
        try:
            location=p.resolve(strict=True).parent
        except (OSError,RuntimeError):
            continue
        if location.name=='hwmon':
            location=location.parent
        stable=str(location)
        if re.search(r'/virtual/thermal/thermal_zone[0-9]+$',stable):
            # Kernel virtual zone indices change across boots. The driver name
            # is stable when unique; collisions below are omitted, not guessed.
            stable='virtual-thermal/'+driver
        stable=re.sub(r'/nvme/nvme[0-9]+$','/nvme/controller',stable)
        chip_id=hashlib.sha256(stable.encode()).hexdigest()[:12]
        for channel in sorted(p.glob('temp*_input')):
            m=re.fullmatch(r'(temp[1-9][0-9]{0,2})_input',channel.name)
            if not m:continue
            label=read(p/(m[1]+'_label')) or m[1]
            add(f'hwmon/{driver}/{chip_id}/{m[1]}',f'{driver} · {label}','hwmon',sensor_value(channel))
    return max(legacy,default=None),{k:v for k,v in reported.items() if v is not None}


def linux_snapshot(children=True):
    mem = {k:int(v.split()[0])*1024 for line in read('/proc/meminfo').splitlines() for k,v in [line.split(':',1)]}
    # Send cumulative counters so the dashboard averages between polls rather
    # than repeatedly measuring the SSH login/startup burst.
    cpu_ticks=[int(n) for n in read('/proc/stat').splitlines()[0].split()[1:9]]
    container=bool(read('/run/systemd/container'))
    temperature,thermal_sensors=linux_thermal(named=not container)
    filesystems=[x for p in ['/', '@@path.library@@', '@@path.store@@', '@@path.index@@'] if Path(p).exists() and (x:=filesystem(p))]
    result={'hostname':platform.node(),'os':platform.platform(),'uptime':float(read('/proc/uptime').split()[0]),'boot_id':read('/proc/sys/kernel/random/boot_id'),'cpu':None,'cpu_ticks':cpu_ticks,'cores':os.cpu_count(),'memory_total':mem.get('MemTotal',0),'memory_used':mem.get('MemTotal',0)-mem.get('MemAvailable',mem.get('MemFree',0)),'temperature':temperature,'thermal_sensors':thermal_sensors,'load':list(os.getloadavg()),'drives':[] if container else linux_drives(),'filesystems':filesystems,'services':service_status(),'firewall':firewall_status(container),'container':container,'rebootable':os.geteuid()==0,'containers':[]}
    if children and shutil.which('pct'):
        for line in run(['pct','list']).splitlines()[1:]:
            fields=line.split()
            if len(fields)<3 or not fields[0].isdigit(): continue
            ctid=int(fields[0]); state=fields[1]; name=fields[-1]; child={'id':ctid,'name':name,'state':state}
            if state=='running':
                try:
                    child['snapshot']=json.loads(run(['pct','exec',str(ctid),'--','/usr/local/sbin/homelab-agent','snapshot'],timeout=10))
                except Exception: child['error']='Detailed monitoring is not installed or is temporarily unavailable.'
            result['containers'].append(child)
    return result

def mac_snapshot():
    total=int(run(['/usr/sbin/sysctl','-n','hw.memsize']).strip())
    vm=run(['/usr/bin/vm_stat']); page=int(re.search(r'page size of (\d+)',vm)[1]); values={m[1]:int(m[2])*page for line in vm.splitlines() if (m:=re.match(r'([^:]+):\s+(\d+)',line))}
    free=sum(values.get(k,0) for k in ['Pages free','Pages inactive','Pages speculative'])
    boot=int(re.search(r'sec = (\d+)',run(['/usr/sbin/sysctl','-n','kern.boottime']))[1])
    raw=subprocess.check_output(['/usr/sbin/diskutil','list','-plist','physical'],timeout=8); disks=plistlib.loads(raw).get('AllDisksAndPartitions',[])
    try: apfs=plistlib.loads(subprocess.check_output(['/usr/sbin/diskutil','apfs','list','-plist'],timeout=8)).get('Containers',[])
    except Exception: apfs=[]
    drives=[]
    for d in disks:
        ident=d.get('DeviceIdentifier'); info=plistlib.loads(subprocess.check_output(['/usr/sbin/diskutil','info','-plist',ident],timeout=8)); volumes=[]
        for c in apfs:
            if any(re.match(r'disk\d+',s.get('DeviceIdentifier','')) and re.match(r'disk\d+',s['DeviceIdentifier'])[0]==ident for s in c.get('PhysicalStores',[])):
                mounts=[v.get('MountPoint') for v in c.get('Volumes',[]) if v.get('MountPoint')]
                volumes.append({'mount':mounts[0] if mounts else c.get('ContainerReference','APFS'),'total':c.get('CapacityCeiling',0),'free':c.get('CapacityFree',0),'filesystem':'APFS','uuid':c.get('APFSContainerUUID')})
        if not volumes:
            for part in d.get('Partitions',[]):
                mount=part.get('MountPoint'); fs=filesystem(mount) if mount else None
                if fs: fs.update(filesystem=part.get('Content'),uuid=part.get('VolumeUUID'));volumes.append(fs)
        drives.append({'id':info.get('DiskUUID') or ident,'name':info.get('MediaName') or info.get('DeviceMediaName') or ident,'path':'/dev/'+ident,'size':d.get('Size',info.get('TotalSize',0)),'external':not info.get('Internal',True),'transport':info.get('BusProtocol','internal'),'free':sum(v['free'] for v in volumes) if volumes else None,'volumes':volumes})
    cpu=None
    try:
        text=run(['/usr/bin/top','-l','1','-n','0'],timeout=5)
        m=re.search(r'CPU usage:\s*([\d.]+)% user,\s*([\d.]+)% sys',text)
        if m:cpu=round(float(m[1])+float(m[2]),1)
    except Exception:pass
    return {'hostname':platform.node(),'os':'macOS '+platform.mac_ver()[0],'uptime':time.time()-boot,'boot_id':str(boot),'cpu':cpu,'cores':os.cpu_count(),'load':list(os.getloadavg()),'memory_total':total,'memory_used':max(0,total-free),'temperature':None,'drives':drives,'filesystems':[],'services':[],'firewall':firewall_status(),'container':False,'rebootable':False,'containers':[]}

def schedule(args):
    run(['systemd-run','--quiet','--collect','--on-active=3s','--unit=homelab-action-'+str(time.time_ns()),*args],timeout=8)
    return {'accepted':True}

def dispatch(command):
    if command=='snapshot': return mac_snapshot() if sys.platform=='darwin' else linux_snapshot()
    if sys.platform=='darwin' or os.geteuid()!=0: raise ValueError('Administrative actions are unavailable on this device.')
    if command=='reboot': return schedule(['/usr/bin/systemctl','reboot'])
    if command.startswith('restart:') and command[8:] in RESTARTABLE:
        unit=command[8:]
        if unit not in {s['id'] for s in service_status()}: raise ValueError('Service is not installed.')
        return schedule(['/usr/bin/systemctl','restart',unit])
    m=re.fullmatch(r'ct:(\d+):(snapshot|reboot|start|restart:[a-z0-9-]+)',command)
    if m and shutil.which('pct'):
        ctid,action=m.groups(); ids={line.split()[0] for line in run(['pct','list']).splitlines()[1:] if line.split()}
        if ctid not in ids: raise ValueError('Unknown container.')
        if action=='snapshot': return json.loads(run(['pct','exec',ctid,'--','/usr/local/sbin/homelab-agent','snapshot'],timeout=15))
        if action in ['reboot','start']: return schedule(['/usr/sbin/pct',action,ctid])
        if action.startswith('restart:') and action[8:] in RESTARTABLE:
            return json.loads(run(['pct','exec',ctid,'--','/usr/local/sbin/homelab-agent',action],timeout=12))
    raise ValueError('This command is not permitted.')

if __name__=='__main__':
    try:
        if len(sys.argv)!=2: raise ValueError('Exactly one command is required.')
        print(json.dumps(dispatch(sys.argv[1]),separators=(',',':')))
    except Exception as e:
        print(json.dumps({'error':str(e)[:200]}));sys.exit(1)
